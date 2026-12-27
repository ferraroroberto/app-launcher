/* Apps tab "Other ports": what is bound on this machine right now,
 * with helper services collapsed under their parent app's row
 * and a per-port Stop process in each row's ⋮ menu. On the phone the
 * list lives in a sheet opened from the Running card's last row, which
 * carries the count of listeners the launcher did not start (the Port
 * listeners card merged into Running); on the wide layout the same list
 * sits inline under Running (apps.js moves it).
 *
 * The probe is Apps-only: it reads nothing while another tab is up
 * or the page is hidden, and runs once when the tab opens.
 *
 * Split out of apps.js. It owns its own fetch and expand
 * state, and imports nothing from apps.js (apps.js imports copyUrl and the
 * row's repaint from here).
 */

import { els, state } from '../state.js';
import { apiFailToast, jsonApi, toast, logPollFailure, writeClipboard } from '../api.js';
import { ACTION_ROW_MENU, actionRow } from '../widgets/action-rows.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { confirmDialog } from '../widgets/confirm-dialog.js';
import { setAsyncState, staleMessage } from '../widgets/async-state.js';

const listenerMenu = createRowMenu({ className: 'project-menu', placement: ACTION_ROW_MENU });

const NO_ADDRESS_HINT =
  'No address for this PC was found. Set tailnet_host in config/config.json to enable Open';
const THIS_PC_ONLY_HINT = 'This PC only: the app does not listen on the network';

// Why a row with a bound port has no URL.
export function noUrlHint(item) {
  if (item.role === 'session-host') return 'The session host serves no page: the app talks to it from this PC';
  return item.this_pc_only ? THIS_PC_ONLY_HINT : NO_ADDRESS_HINT;
}

// Parent rows with dependent children keep them collapsed behind a tap
// Module-level so the expand state survives the poll's re-renders.
const expandedListenerPorts = new Set();

// The one copy every Apps-tab menu uses: `what` names the thing copied
// ("Link", "Path") in the toast; `opts.host` is the toast host of a sheet that
// carries its own (a modal dialog hides the page's toast). `opts.noun` is the
// form the failure line uses (default `what` lowercased), and `opts.byHand` is
// the sentence that ends it when the text is on screen to copy. `opts.done`
// replaces the "<what> copied" line.
export async function copyText(text, what, opts) {
  try {
    await writeClipboard(text, opts);
  } catch (cause) {
    console.warn('copy failed', what, cause);
    const noun = (opts && opts.noun) || what.toLowerCase();
    if (opts && opts.byHand) {
      toast('Could not copy the ' + noun + '. ' + opts.byHand, 'error', opts);
      return;
    }
    apiFailToast('Could not copy the ' + noun, cause, opts);
    return;
  }
  toast((opts && opts.done) || what + ' copied', 'good', opts);
}

// The one Copy URL every Apps-tab menu uses (Running, Apps, Other ports).
export function copyUrl(url) {
  return copyText(url, 'Link');
}

// When the probe last read well, and whether the last one failed: before a
// good read a failure is "Could not check" with Retry, never an endless
// "Checking…"; after one, a stale line over the last list.
let listenersReadAt = 0;
let listenersFailed = false;

function retryListeners() {
  fetchListeners().catch(function () {});
}

export async function fetchListeners() {
  // Apps-tab-only, like fetchRunningApps: nothing else reads
  // state.listeners, so a probe for another tab or a hidden page is waste.
  if (state.tab !== 'apps' || document.hidden) return;
  try {
    const body = await jsonApi('/api/ports/probe');
    // The server scans in the background: `unknown` (no list at all, never an
    // empty one) means the scan has not landed or ran past its budget.
    if (body.state === 'unknown') {
      showListenersUnavailable(body);
      return;
    }
    state.listeners = body.listeners || [];
    listenersReadAt = Date.now();
    listenersFailed = false;
    setAsyncState(els.listenersState, 'ready');
    renderListeners();
  } catch (exc) {
    // Best-effort poll — don't spam toasts.
    logPollFailure('listeners fetch failed', exc);
    showListenersUnavailable(null);
  }
}

// The first scan after the tab opens, or the rescan after a stop, lands a
// moment later: ask once more instead of reporting a failure.
const WARMING_RECHECK_MS = 2000;
let warmingRecheck = 0;

function showListenersUnavailable(body) {
  const transient = body && (body.reason === 'warming' || body.reason === 'refreshing');
  if (transient) {
    listenersFailed = false;
    // Nothing read yet: say so. A list already on screen stays as it is.
    if (!listenersReadAt) {
      setAsyncState(els.listenersState, 'loading', { message: 'Checking the ports…' });
    }
    renderOtherPortsRow();
    clearTimeout(warmingRecheck);
    warmingRecheck = setTimeout(retryListeners, WARMING_RECHECK_MS);
    return;
  }
  listenersFailed = true;
  if (listenersReadAt) {
    setAsyncState(els.listenersState, 'stale', { message: staleMessage(listenersReadAt) });
  } else {
    const why = body && body.detail ? ' (' + body.detail + ')' : '';
    setAsyncState(els.listenersState, 'error', {
      message: 'Could not check the ports' + why + '.', retry: retryListeners,
    });
  }
  renderOtherPortsRow();
}

// Group helper services (parent_port set, parent present) under their
// parent app's row so one app reads as one top-level entry.
function groupListeners(items) {
  const byPort = {};
  items.forEach(function (l) { byPort[l.port] = l; });
  const childrenOf = {};
  const topLevel = [];
  items.forEach(function (l) {
    if (l.parent_port != null && byPort[l.parent_port]) {
      (childrenOf[l.parent_port] = childrenOf[l.parent_port] || []).push(l);
    } else {
      topLevel.push(l);
    }
  });
  return { topLevel: topLevel, childrenOf: childrenOf };
}

// The Running card's last row: how many top-level listeners (an app with
// its helpers counts once) are on a port no app launched from here holds.
// The running list comes from the same tab's poll, so both are current
// together; before the first probe the row says it is still checking, or
// that it could not (a tap opens the sheet, which probes again).
export function renderOtherPortsRow() {
  if (!els.otherPortsMeta) return;
  if (state.listeners == null) {
    els.otherPortsMeta.textContent = listenersFailed ? 'Could not check' : 'Checking…';
    return;
  }
  const ours = new Set();
  state.runningApps.forEach(function (r) { if (r.port) ours.add(r.port); });
  const n = groupListeners(state.listeners).topLevel
    .filter(function (l) { return !ours.has(l.port); }).length;
  els.otherPortsMeta.textContent = n
    ? n + (n === 1 ? ' listener' : ' listeners') + ' not started here'
    : (state.runningApps.length ? 'None besides these' : 'None found');
}

function renderListeners() {
  renderOtherPortsRow();
  const items = state.listeners || [];
  const host = els.listenersList;
  const rows = document.createDocumentFragment();
  els.listenersEmpty.hidden = items.length !== 0;

  const groups = groupListeners(items);
  groups.topLevel.forEach(function (l) {
    const kids = groups.childrenOf[l.port] || [];
    rows.appendChild(buildListenerRow(l, false, kids.length > 0));
    if (expandedListenerPorts.has(l.port)) {
      kids.forEach(function (c) {
        rows.appendChild(buildListenerRow(c, true, false));
      });
    }
  });
  host.replaceChildren(rows);
  listenerMenu.endRender();
}

async function killListener(l, label) {
  const ok = await confirmDialog({
    title: 'Stop ' + label + '?',
    message: 'This ends pid ' + l.pid + ' on :' + l.port + '.',
    action: 'Stop process',
  });
  if (!ok) return;
  try {
    const r = await jsonApi('/api/ports/' + l.port + '/kill', { method: 'POST' });
    toast('Killed ' + (r.killed || []).length + ' pid(s) on :' + l.port + '.', 'good');
    fetchListeners();
  } catch (exc) {
    apiFailToast('Kill failed', exc);
  }
}

// One listener as an action-row. A parent whose helper services
// are folded under it toggles them on tap; any other row opens the
// app, like a running app's Open. The destructive Stop process lives in the
// ⋮ menu, last and confirmed — nine stacked red Kill buttons were the
// loudest thing in the app.
function buildListenerRow(l, isChild, hasChildren) {
  const label = (isChild ? (l.service || l.name) : (l.app || l.name)) || ('port ' + l.port);
  const expanded = expandedListenerPorts.has(l.port);
  const noUrl = noUrlHint(l);
  const row = actionRow({
    id: l.port,
    className: 'listener-row' + (isChild ? ' child' : ''),
    title: label,
    meta: (l.name || '?') + ' · pid ' + l.pid,
    tail: l.this_pc_only ? 'this PC only' : '',
    label: hasChildren
      ? (expanded ? 'Hide' : 'Show') + ' the helper services of ' + label
      : 'Open ' + label,
    disabled: !hasChildren && !l.url,
    hint: noUrl,
    onMain: hasChildren
      ? function () {
        if (expandedListenerPorts.has(l.port)) expandedListenerPorts.delete(l.port);
        else expandedListenerPorts.add(l.port);
        renderListeners();
      }
      : function () { window.open(l.url, '_blank', 'noopener,noreferrer'); },
    kebabClass: 'listener-menu-anchor',
    kebabLabel: label + ' actions',
  });
  // The port is the scannable datum: it leads the context line as a chip.
  const port = document.createElement('span');
  port.className = 'listener-port';
  port.textContent = ':' + l.port;
  row.meta.insertBefore(port, row.meta.firstChild);

  if (l.this_pc_only && !hasChildren) row.main.title = noUrl;

  if (hasChildren) {
    // Collapsed by default; the chevron rotates open like the
    // panel-level disclosure idiom.
    row.li.classList.add('expandable');
    row.li.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    const chev = document.createElement('span');
    chev.className = 'listener-chevron';
    chev.setAttribute('aria-hidden', 'true');
    chev.textContent = '›';
    row.li.insertBefore(chev, row.kebab);
  }

  listenerMenu.attach('port:' + l.port, row.kebab, [
    {
      dataset: { item: 'listener-open-btn' }, glyph: 'globe',
      label: 'Open',
      ariaLabel: l.url ? 'Open ' + l.url : noUrl,
      disabled: !l.url,
      hint: noUrl,
      onTap: function () { window.open(l.url, '_blank', 'noopener,noreferrer'); },
    },
    {
      dataset: { item: 'listener-copy-btn' }, glyph: 'copy',
      label: 'Copy URL', ariaLabel: 'Copy ' + label + ' URL',
      disabled: !l.url,
      hint: noUrl,
      onTap: function () { copyUrl(l.url); },
    },
    {
      // `power` reads as "shut this down"; `octagon-x` is this app's
      // *failure* mark (a killed job run).
      dataset: { item: 'listener-kill' }, glyph: 'power', danger: true,
      label: 'Stop process', ariaLabel: 'Stop ' + label + ' (pid ' + l.pid + ')',
      onTap: function () { killListener(l, label); },
    },
  ]).dataset.surface = 'apps.listener-menu';
  return row.li;
}

// The Running card's Other ports row opens the sheet, which re-probes on
// open so the list is never a poll old; Check again is its one action.
export function wireListeners() {
  els.otherPortsRow.addEventListener('click', function () {
    els.otherPortsSheet.showModal();
    fetchListeners().catch(function () {});
  });
  els.otherPortsSheetClose.addEventListener('click', function () {
    els.otherPortsSheet.close();
  });
  els.listenersCheckAgain.addEventListener('click', function () {
    fetchListeners().catch(function () {});
  });
}
