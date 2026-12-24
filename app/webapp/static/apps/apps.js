/* Apps tab: the Running card, the registry list, launching — plus the
 * shared orchestration both tab surfaces drive (renderApps, launchApp,
 * fetchApps).
 *
 * renderApps also feeds the Coding tab's project list (the `claude-code`
 * rows); those tiles, their git-status annotation and the agent-visibility
 * toggles live in apps-coding.js, the rename/scan dialogs in
 * apps-dialogs.js, and the Other ports sheet in apps-listeners.js — all
 * split out, following the shape jobs.js and board.js already
 * set.
 */

import { els, state } from '../state.js';
import { apiFailToast, jsonApi, toast, logPollFailure } from '../api.js';
import { renderHomeHead } from '../shell/home-head.js';
import { fmtAgo } from '../sessions/sessions.js';
import { applyLaunchSizePayload } from '../shared/launch-size.js';
import { presetContextFor, presetEffortFor } from '../shared/launch-presets.js';
import { handleLaunchResponse } from '../terminal/terminal.js';
import { SensitiveOutcome, runSensitiveAction } from '../shared/sensitive-action.js';
import { switchEl } from '../_vendored/controls/switch/switch.js';
import {
  codingLaunch, renderAgentVisibility, renderCodingList, renderFavoriteAgent,
  wireCoding, wireFavoriteAgent,
} from './apps-coding.js';
import { openRename, wireRenameDialog, wireScanDialog } from './apps-dialogs.js';
import { ACTION_ROW_MENU, actionRow } from '../widgets/action-rows.js';
import { listFilter } from '../widgets/list-filter.js';
import { nameLabel } from '../shared/format.js';
import { revealInCard } from '../widgets/dom-utils.js';
import {
  copyText, copyUrl, fetchListeners, noUrlHint, renderOtherPortsRow, wireListeners,
} from './apps-listeners.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { avatar, chip } from '../widgets/glance.js';
import { confirmDialog } from '../widgets/confirm-dialog.js';
import { behindGate } from './git-sync.js';
import { failedFetchState, setAsyncState } from '../widgets/async-state.js';
import { WIDE_LAYOUT_QUERY, isWideLayout } from '../shell/layout.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { fetchAppsPerf, renderPerfCard } from './apps-perf.js';

// The Apps and Trays rows' kebab menu, on the vendored row-menu.
const appMenu = createRowMenu({ className: 'project-menu', placement: ACTION_ROW_MENU });
// The Apps list's name filter, re-applied after every render.
const appsFilter = listFilter({
  input: els.appsFilterInput,
  list: els.appsList,
  empty: els.appsFilterEmpty,
  storageKey: 'app-launcher.filter.apps',
});

// The kind avatar: one Lucide glyph per bat kind, the shared
// avatar's alive badge on top.
const KIND_GLYPH = { streamlit: 'gauge', webapp: 'globe', tunnel: 'cloud', tray: 'package', mini: 'package' };

function kindAvatar(kind, badge) {
  return avatar(KIND_GLYPH[kind] || 'layout-grid', badge, 'app-avatar');
}

// The kind in words, for the kebab's header line: the row itself
// says it only through the avatar.
const KIND_LABEL = {
  streamlit: 'Streamlit app', webapp: 'Web app', tunnel: 'Tunnel', tray: 'Tray', mini: 'Mini app',
};

function kindLabel(kind) {
  return KIND_LABEL[kind] || nameLabel(kind);
}

// The registry apps the Apps card lists (not coding projects, trays or mini apps).
function launchableApps() {
  return state.apps.filter(function (a) {
    return a.kind !== 'claude-code' && a.kind !== 'tray' && a.kind !== 'mini';
  });
}

// The registry ids with a launcher-spawned instance up (the running-apps
// poll, gated to this tab like the rows it badges).
function runningIds() {
  return new Set(state.runningApps.map(function (r) { return r.app_id; }));
}

// ----------------------------------------------------------- apps list
export function renderApps() {
  const codingApps = state.apps.filter(function (a) { return a.kind === 'claude-code'; });
  renderCodingList(els.claudeList, codingApps);
  els.claudeEmpty.hidden = codingApps.length !== 0;
  renderBatLists();
}

// The Apps and Trays cards. Re-run when the registry lands and when the set
// of running apps changes, so a launch gains its badge on the next poll.
function renderBatLists() {
  const trayApps = state.apps.filter(function (a) { return a.kind === 'tray'; });
  const miniApps = state.apps.filter(function (a) { return a.kind === 'mini'; });
  const otherApps = launchableApps();
  const running = runningIds();

  renderList(els.registeredTraysList, trayApps, running);
  renderList(els.miniAppsList, miniApps, running);
  renderList(els.appsList, otherApps, running);
  // One endRender for every list: they share the menu, and a call between
  // them would close a menu open on a later one.
  appMenu.endRender();
  appsFilter.apply();

  // The true-empty blocks only after a good read: before one, an empty list
  // is appsState's loading or error, not an empty registry.
  els.registeredTraysEmpty.hidden = trayApps.length !== 0 || !appsReadAt;
  els.appsEmpty.hidden = otherApps.length !== 0 || !appsReadAt;
  // The empty state offers the scan itself; the row would say it twice.
  els.appsScanRow.hidden = otherApps.length === 0;
  const autostart = trayApps.filter(function (a) { return a.autostart; }).length;
  els.traysSummaryMeta.hidden = trayApps.length === 0;
  els.traysSummaryMeta.textContent = trayApps.length + ' · ' + autostart + ' autostart';
  // The fold shows while a folder is configured, and while rows from an
  // earlier one remain so they can still be launched and removed.
  const miniShown = miniApps.length !== 0 || (state.miniAppsEnabled && !!appsReadAt);
  els.miniAppsCard.hidden = !miniShown;
  els.miniAppsEmpty.hidden = miniApps.length !== 0 || !appsReadAt;
  const miniAutostart = miniApps.filter(function (a) { return a.autostart; }).length;
  els.miniAppsSummaryMeta.hidden = miniApps.length === 0;
  els.miniAppsSummaryMeta.textContent = miniApps.length + ' · ' + miniAutostart + ' autostart';
  renderPerfCard(state.apps, retryPerf);
  renderIdleLine();
  renderHomeHead();
}

function retryPerf() {
  fetchAppsPerf(renderBatLists, true).catch(function () {});
}

// Flip a tray's or mini app's autostart flag via
// the same PATCH /api/apps/{id} the rename dialog uses. Re-fetches
// /api/apps on success so the switch reflects the authoritative persisted
// state, not an optimistic local flip.
async function toggleAutostart(a, next) {
  try {
    await jsonApi('/api/apps/' + encodeURIComponent(a.id), {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ autostart: next }),
    });
    await fetchApps();
  } catch (exc) {
    apiFailToast('Could not update autostart', exc);
  }
}

// A registered app's alive badge: red for a tunnel whose probe says
// down (it should be up), green while it is up or a launch from here is
// running, none otherwise.
function appBadge(a, running) {
  if (a.kind === 'tunnel' && a.health === 'down') return 'down';
  if (running.has(a.id) || (a.kind === 'tunnel' && a.health === 'up')) return 'alive';
  return '';
}

// A tray or mini row's context line: "running" while a launch from here is
// up, and "starts at log on" when its autostart switch is on. Ones the
// tray process starts at log on are not in the running list, so a row not
// seen running says nothing about it rather than "not running".
function autostartMeta(a) {
  return a.autostart ? 'starts at log on' : '';
}

// Apps and Trays rows on the vendored action-row. Tapping the row
// launches the bat hidden, with no console window (🚫👁): the
// phone-first case, the PC unattended. Launch visible (watch a
// Streamlit boot, read a traceback) and every other action ride the kebab,
// whose header line names the kind; the bat path is its Copy path item
// An app row leads with its kind avatar and is one line: the
// avatar already says the kind. A tunnel keeps "Tunnel" as its
// context line, since it is not the app's own web row, plus a danger "down"
// chip when it is down (Up is normal, so it gets none). A tray row keeps
// its autostart switch as the row's one leading toggle — it is state read
// at a glance, unlabelled because the panel is called Trays; screen readers
// still get "Autostart <name> at boot".
function renderList(host, items, running) {
  host.innerHTML = '';
  items.forEach(function (a) {
    // Trays and mini apps lead with their autostart switch, not a kind avatar.
    const tray = a.kind === 'tray' || a.kind === 'mini';
    const tunnel = a.kind === 'tunnel';
    const down = tunnel && a.health === 'down';
    const path = a.bat_path || a.project_dir || '';
    const row = actionRow({
      id: a.id,
      className: 'app-row',
      title: a.name,
      userTitle: true,
      meta: tray ? autostartMeta(a) : (tunnel ? kindLabel(a.kind) : ''),
      tail: tray && running.has(a.id) ? 'running' : '',
      chips: down ? [chip('down', 'danger', 'app-down-chip')] : [],
      avatar: tray ? null : kindAvatar(a.kind, appBadge(a, running)),
      label: 'Launch ' + a.name + ' hidden, with no window',
      onMain: function () { launchApp(a, undefined, true); },
      trailing: a.refreshable ? refreshVerb(a) : null,
      kebabClass: 'app-menu-anchor',
      kebabLabel: a.name + ' actions',
    });
    if (tray) {
      row.li.insertBefore(switchEl(!!a.autostart, {
        label: 'Autostart ' + a.name + ' at boot',
        onToggle: function (next, btn) {
          btn.disabled = true;
          toggleAutostart(a, next).finally(function () {
            btn.disabled = false;
          });
        },
      }), row.main);
    }
    appMenu.attach(a.id, row.kebab, [
      {
        // The same bat in a console window you can watch (⚡); the
        // row tap is the hidden launch.
        dataset: { item: 'app-visible-btn' }, glyph: 'eye',
        label: 'Launch visible', ariaLabel: 'Launch ' + a.name + ' in a visible window',
        onTap: function () { launchApp(a, undefined, false); },
      },
      {
        // A tunnel's URL is tapped, never read: a cloudflared URL with a
        // `?token=…` on it wrapped to three lines on the phone.
        dataset: { item: 'app-tunnel-link' }, glyph: 'link',
        label: 'Open link',
        ariaLabel: a.tunnel_url ? 'Open ' + a.name + ' tunnel' : a.name + ' tunnel not running',
        hidden: !tunnel,
        disabled: !a.tunnel_url,
        hint: 'Tunnel not running',
        onTap: function () { window.open(a.tunnel_url, '_blank', 'noopener'); },
      },
      {
        dataset: { item: 'app-copy-url-btn' }, glyph: 'copy',
        label: 'Copy URL', ariaLabel: 'Copy ' + a.name + ' tunnel URL',
        hidden: !tunnel,
        disabled: !a.tunnel_url,
        hint: 'Tunnel not running',
        onTap: function () { copyUrl(a.tunnel_url); },
      },
      {
        // Always offered: there is no Edit mode
        // anywhere.
        dataset: { item: 'app-rename-btn' }, glyph: 'pencil',
        label: 'Rename', ariaLabel: 'Rename ' + a.name,
        onTap: function () { openRename(a); },
      },
      {
        dataset: { item: 'app-copy-path-btn' }, glyph: 'clipboard',
        label: 'Copy path', ariaLabel: 'Copy the path of ' + a.name,
        hidden: !path,
        onTap: function () { copyText(path, 'Path'); },
      },
      {
        dataset: { item: 'app-remove-btn' }, glyph: 'trash-2', danger: true,
        label: 'Remove', ariaLabel: 'Remove ' + a.name,
        onTap: function () { removeApp(a); },
      },
    ], { header: kindLabel(a.kind) }).dataset.surface = 'apps.app-menu';
    host.appendChild(row.li);
  });
}

// The row's one trailing verb: Refresh. Separate from the row tap (launch),
// so a restart is never a mistaken launch.
function refreshVerb(a) {
  const btn = document.createElement('button');
  btn.dataset.track = 'apps.refresh';
  btn.dataset.item = 'app-refresh-btn';
  btn.type = 'button';
  btn.className = 'icon-button action-row-verb app-refresh-btn';
  btn.innerHTML = icon('refresh-cw');
  btn.title = 'Refresh ' + a.name;
  btn.setAttribute('aria-label', 'Refresh ' + a.name + ': stop it and start it again hidden');
  btn.addEventListener('click', function () { refreshApp(a); });
  return btn;
}

// A tray restarts through its own tray.bat, which waits for the new build, so
// it gets longer than the stop-and-spawn of a bat app before "not confirmed".
const REFRESH_TIMEOUT_MS = 40000;
const REFRESH_TRAY_TIMEOUT_MS = 130000;

async function refreshApp(a) {
  const verdict = await runSensitiveAction({
    key: 'app-refresh:' + a.id,
    pending: 'Refreshing ' + a.name + '…',
    icon: 'refresh-cw',
    timeoutMs: a.kind === 'tray' ? REFRESH_TRAY_TIMEOUT_MS : REFRESH_TIMEOUT_MS,
    run: function () {
      return jsonApi('/api/apps/' + encodeURIComponent(a.id) + '/refresh', { method: 'POST' });
    },
    done: function () { return 'Refreshed ' + a.name; },
    failPrefix: 'Refresh failed',
    unconfirmed: 'Refresh of ' + a.name + ' not confirmed — check Running before trying again.',
  });
  // Success or not, the Running panel may have changed: stops landed before a failure.
  if (verdict.outcome !== SensitiveOutcome.DROPPED) fetchRunningApps().catch(function () {});
}

// A launch preset in force for the payload's model adds its effort and context tier.
function addPresetEffort(payload) {
  const effort = payload.model ? presetEffortFor('coding', payload.model) : '';
  if (effort) payload.effort = effort;
  const context = payload.model ? presetContextFor('coding', payload.model) : '';
  if (context) payload.context = context;
}

// The launch toast's tag: the agent's label for any non-default agent,
// resolved against the registry so a new agent needs no change here, then the
// effort the launch ran at.
function launchTag(a, reply) {
  let tag = '';
  if (a.kind === 'claude-code' && reply.agent && reply.agent !== 'claude') {
    const known = state.agents.find(function (ag) { return ag.id === reply.agent; });
    tag = ' (' + (known ? known.label : reply.agent) + ')';
  }
  return tag + (reply.effort ? ' (' + reply.effort + ')' : '');
}

// Coding-tab launch mode is the Detached switch in the Projects card's
// launch toolbar (launch-toolbar.js): on → 'remote' (detached
// console window, listed + killable here but no phone terminal); off →
// full-control PTY streamed to the phone. The Resume switch
// reopens the agent's own
// session picker; it is orthogonal to Detached — Detached +
// Resume opens the picker in the detached console, Resume alone streams it
// to the phone over a PTY. `agentId` (claude | codex | antigravity |
// copilot) is set by the Coding tile's per-agent button; undefined for
// Apps-tab bat launches.
//
// `stealth` is the Apps/Trays 🚫👁 button: the bat runs with
// no console window on screen. Bat kinds only — a coding session has no
// console window of its own to hide.
export async function launchApp(a, agentId, stealth) {
  const coding = a.kind === 'claude-code' && codingLaunch;
  const resume = !!(coding && codingLaunch.isResume());
  // Detached → 'remote', independent of Resume. The two combine: a
  // Detached+Resume launch renders the agent's picker in the console.
  const mode = (coding && codingLaunch.isDetached()) ? 'remote' : null;
  // A repo behind its remote is pulled first (or, when it cannot be, launched
  // only on an explicit "Launch anyway"); the server refuses it otherwise.
  const gate = a.kind === 'claude-code' ? await behindGate(a) : {};
  if (!gate) return;
  try {
    const opts = { method: 'POST' };
    const payload = Object.assign({}, gate);
    if (mode) payload.mode = mode;
    if (resume) payload.resume = true;
    if (a.kind === 'claude-code') {
      payload.agent = agentId || 'claude';
      const choice = document.getElementById('codingModelCombo');
      const selectedModel = choice && choice.dataset.value;
      // An agent that takes a per-launch model gets the pick as it is, even
      // one naming another agent: the server refuses that with a message,
      // where swapping in this agent's default would run a model nobody chose.
      const catalog = (state.config && state.config.model_catalog) || {};
      if (selectedModel && (selectedModel.startsWith(payload.agent + ':') || catalog[payload.agent])) {
        payload.model = selectedModel;
      } else if (payload.agent === 'claude' && state.config && state.config.claude) {
        payload.model = 'claude:' + state.config.claude.model;
      } else if (payload.agent === 'codex' && state.config && state.config.codex) {
        payload.model = 'codex:' + state.config.codex.model;
      }
      addPresetEffort(payload);
    }
    else if (stealth) payload.stealth = true;
    // Streamed (pty) coding launches need a starting PTY size. Detached
    // (remote) launches have no PTY, so skip it.
    if (a.kind === 'claude-code' && !mode) {
      // A desktop browser gets a dedicated PC Edge --app window, not an
      // in-page terminal; a phone carries its real terminal
      // size so the PTY's first frame is the right width for a ratatui
      // TUI — see applyLaunchSizePayload.
      applyLaunchSizePayload(payload);
    }
    if (Object.keys(payload).length) {
      opts.headers = { 'Content-Type': 'application/json' };
      opts.body = JSON.stringify(payload);
    }
    const verdict = await runSensitiveAction({
      key: 'app-launch:' + a.id,
      pending: (resume ? 'Resuming ' : 'Launching ') + a.name + '…',
      icon: resume ? 'rotate-ccw' : (stealth ? 'eye-off' : 'rocket'),
      run: function () {
        return jsonApi('/api/apps/' + encodeURIComponent(a.id) + '/launch', opts);
      },
      done: function (reply) {
        // A stealth launch leaves nothing on screen to confirm it worked, so
        // the toast is the only feedback — say the mode out loud.
        return (resume ? 'Resumed ' : 'Launched ') + a.name + launchTag(a, reply) +
          (mode === 'remote' ? ' (detached)' : '') +
          (stealth ? ' (stealth)' : '');
      },
      failPrefix: 'Launch failed',
      unconfirmed: 'Launch of ' + a.name + ' not confirmed — check the session list before trying again.',
    });
    if (verdict.outcome !== SensitiveOutcome.DONE) return;
    const body = verdict.result;
    if (a.kind === 'claude-code' && body.session) {
      // Full-control sessions drop straight into the terminal; detached
      // ones only appear in the running-sessions list. A desktop browser
      // gets its terminal in a dedicated PC Edge window instead of in-page,
      // so it stays on the launcher SPA.
      handleLaunchResponse(body.session);
    } else if (a.kind !== 'claude-code') {
      // Non-claude-code: a bat was spawned and is now tracked. Port
      // discovery is racy (Streamlit takes 1-3 s to bind) so poll the
      // running-apps list a few times after the launch.
      fetchRunningApps().catch(function () {});
      setTimeout(function () { fetchRunningApps().catch(function () {}); }, 1500);
      setTimeout(function () { fetchRunningApps().catch(function () {}); }, 4000);
      if (a.kind === 'tunnel') {
        // The tunnel URL takes a few seconds to appear — schedule a refresh.
        setTimeout(fetchApps, 5000);
      }
    }
  } catch (exc) {
    apiFailToast('Launch failed', exc);
  }
}

async function removeApp(a) {
  const ok = await confirmDialog({
    title: 'Remove ' + a.name + '?',
    message: 'It leaves the registry. Its files stay where they are.',
    action: 'Remove',
  });
  if (!ok) return;
  try {
    await jsonApi('/api/apps/' + encodeURIComponent(a.id), { method: 'DELETE' });
    toast('Removed ' + a.name, 'good');
    await fetchApps();
  } catch (exc) {
    apiFailToast('Remove failed', exc);
  }
}

// When the registry last read well: a failure before it is the
// Apps card's error with Retry, one after it a stale line over the last list.
let appsReadAt = 0;

function retryApps() {
  fetchApps().catch(function () {});
}

export async function fetchApps() {
  if (!appsReadAt) {
    setAsyncState(els.appsState, 'loading', { message: 'Reading apps…' });
    setAsyncState(els.traysState, 'loading', { message: 'Reading trays…' });
  }
  let body;
  try {
    body = await jsonApi('/api/apps');
  } catch (exc) {
    // The Trays card reads the same registry, so it fails with it.
    failedFetchState(els.appsState, !!appsReadAt, appsReadAt, 'the apps', retryApps);
    failedFetchState(els.traysState, !!appsReadAt, appsReadAt, 'the trays', retryApps);
    throw exc;
  }
  appsReadAt = Date.now();
  setAsyncState(els.appsState, 'ready');
  setAsyncState(els.traysState, 'ready');
  state.apps = body.apps || [];
  state.miniAppsEnabled = !!body.mini_apps_enabled;
  renderApps();
  // Self-throttled: the ledger moves once per /perf-review run, not per poll.
  fetchAppsPerf(renderBatLists).catch(function () {});
}

// Coding-agent detection — which CLIs are installed. Drives the
// enabled/disabled state of the Coding tab's per-tile launch buttons.
// Best-effort: on failure state.agents keeps its conservative fallback.
export async function fetchAgents() {
  try {
    const body = await jsonApi('/api/agents');
    if (Array.isArray(body.agents) && body.agents.length) {
      state.agents = body.agents;
    }
    // Rides on the same payload — the VS Code button isn't an agent,
    // but it's detected the same way. Guarded on the type so an older server
    // that omits the field leaves the conservative fallback in place rather
    // than coercing `undefined` to a hard `false`.
    if (typeof body.vscode_available === 'boolean') {
      state.vscodeAvailable = body.vscode_available;
    }
  } catch (exc) {
    logPollFailure('agents fetch failed', exc);
  }
  // The visibility list and the favourite-agent picker are both keyed off
  // the registry, so they render once the agents are known (boot order:
  // fetchConfig → fetchAgents). Rendering from the conservative fallback on
  // a failed fetch is fine — same ids, same labels.
  renderAgentVisibility();
  renderFavoriteAgent();
}

// -------------------------------------------------- the Running card
// Apps spawned from the launcher (bats), as action-rows: tapping the
// row opens the app over Tailscale; Copy URL and the destructive Stop (last,
// confirmed) are in its ⋮ menu rather than a visible button. A
// row leads with its kind avatar wearing the alive badge, its context line
// is "up 2h · :8501", and the pid is the menu's header line.
const runningMenu = createRowMenu({ className: 'project-menu', placement: ACTION_ROW_MENU });
// The running app ids the Apps list was last badged from: it re-renders
// only when that set changes, not on every poll.
let badgedRunning = '';
// When the running list last read well: its empty state and the
// footnote wait for one, and a failure before it is the error with Retry.
let runningReadAt = 0;

// The wide layout's line in place of the empty-state block: CSS
// shows it only at that query, and only while nothing runs.
function renderIdleLine() {
  if (!els.appsIdleLine) return;
  const n = launchableApps().length;
  els.appsIdleLine.hidden = !runningReadAt || state.runningApps.length !== 0;
  els.appsIdleLine.textContent = 'Nothing running · ' + n + (n === 1 ? ' app' : ' apps') + ' to start';
}

// A running row's common actions as visible buttons: CSS shows them
// at the wide layout only, where hiding them behind the kebab is a phone
// compromise; the kebab keeps them for the phone. Open is the row tap, so it
// has no button: with the kebab that is three controls beside the row's main
// button, the most the design review allows a row. Both are the vendored plain verb (icon-button action-row-verb, no fill
// or border at rest); Stop takes the quiet danger hover.
function runningVerb(className, glyph, label, onTap, disabled, hint, opts) {
  const btn = document.createElement('button');
  btn.dataset.track = opts.track;
  btn.type = 'button';
  btn.className = className;
  btn.innerHTML = icon(glyph);
  btn.title = disabled ? hint : label;
  btn.setAttribute('aria-label', label);
  btn.disabled = !!disabled;
  btn.addEventListener('click', onTap);
  return btn;
}

function runningActions(r, noUrl) {
  const box = document.createElement('span');
  box.className = 'running-app-actions icon-button-group';
  box.append(
    runningVerb('icon-button action-row-verb running-app-copy-inline', 'copy', 'Copy ' + r.name + ' URL',
      function () { copyUrl(r.url); }, !r.url, noUrl, { track: 'apps.running-copy' }),
    runningVerb('icon-button action-row-verb danger running-app-stop-inline',
      'square', 'Stop ' + r.name,
      function () { stopAppInstance(r); }, false, '', { track: 'apps.running-stop' }),
  );
  return box;
}

export function renderRunningApps() {
  const host = els.runningAppsList;
  host.innerHTML = '';
  const none = state.runningApps.length === 0;
  els.runningAppsEmpty.hidden = !none || !runningReadAt;
  // The note is on from first paint and leaves only once a read finds rows:
  // it is the one line the empty answer adds under the block that stood in
  // for it, so the card keeps its height when the answer lands.
  els.runningAppsNote.hidden = !!runningReadAt && !none;
  renderIdleLine();
  renderOtherPortsRow();
  const ids = Array.from(runningIds()).sort().join('\n');
  if (ids !== badgedRunning) {
    badgedRunning = ids;
    renderBatLists();
  } else {
    renderHomeHead();
  }

  state.runningApps.forEach(function (r) {
    const ago = fmtAgo(r.started_at);
    const noUrl = r.port
      ? noUrlHint(r)
      : 'Waiting for the app to bind a port…';
    const row = actionRow({
      className: 'running-app',
      title: r.name,
      userTitle: true,
      meta: r.port ? ':' + r.port : 'binding…',
      tail: [r.this_pc_only ? 'this PC only' : '', ago ? 'up ' + ago : ''],
      avatar: kindAvatar(r.kind, 'alive'),
      label: r.url ? 'Open ' + r.url : 'Open ' + r.name,
      disabled: !r.url,
      hint: noUrl,
      onMain: function () { window.open(r.url, '_blank', 'noopener,noreferrer'); },
      trailing: runningActions(r, noUrl),
      kebabClass: 'running-app-menu-anchor',
      kebabLabel: r.name + ' actions',
    });
    row.li.dataset.pid = r.pid;
    row.main.classList.add('action-open');
    if (r.this_pc_only) row.main.title = noUrl;
    runningMenu.attach(r.app_id + ':' + r.pid, row.kebab, [
      {
        dataset: { item: 'running-app-copy-btn' }, glyph: 'copy',
        label: 'Copy URL', ariaLabel: 'Copy ' + r.name + ' URL',
        disabled: !r.url,
        hint: noUrl,
        onTap: function () { copyUrl(r.url); },
      },
      {
        dataset: { item: 'action-stop-close' }, glyph: 'square', danger: true,
        label: 'Stop', ariaLabel: 'Stop ' + r.name,
        onTap: function () { stopAppInstance(r); },
      },
    ], { header: 'pid ' + r.pid }).dataset.surface = 'apps.running-menu';
    host.appendChild(row.li);
  });
  runningMenu.endRender();
}

async function stopAppInstance(r) {
  const ok = await confirmDialog({
    title: 'Stop ' + r.name + '?',
    message: 'This ends pid ' + r.pid + ' and everything it started.',
    action: 'Stop',
  });
  if (!ok) return;
  try {
    await jsonApi(
      '/api/apps/' + encodeURIComponent(r.app_id) +
        '/instances/' + r.pid + '/stop',
      { method: 'POST' }
    );
    toast('Stopped ' + r.name + '.', 'good', { icon: 'octagon-x' });
    // Optimistic removal — the next poll confirms it's gone.
    state.runningApps = state.runningApps.filter(function (x) {
      return !(x.app_id === r.app_id && x.pid === r.pid);
    });
    renderRunningApps();
  } catch (exc) {
    apiFailToast('Stop failed', exc);
  }
}

function retryRunning() {
  fetchRunningApps().catch(function () {});
}

export async function fetchRunningApps() {
  // Apps-tab-only poll: pause while another tab is showing so the
  // background interval doesn't hit the API for an invisible panel.
  if (state.tab !== 'apps') return;
  if (!runningReadAt) {
    setAsyncState(els.runningAppsState, 'loading', { message: 'Reading running apps…', reserveAction: true });
  }
  try {
    const body = await jsonApi('/api/apps/running');
    state.runningApps = body.running || [];
  } catch (exc) {
    // Best-effort poll — don't spam toasts; the card says it instead.
    logPollFailure('running apps fetch failed', exc);
    failedFetchState(els.runningAppsState, !!runningReadAt, runningReadAt,
      'the running apps', retryRunning);
    return;
  }
  runningReadAt = Date.now();
  setAsyncState(els.runningAppsState, 'ready');
  renderRunningApps();
}

// The wide layout: two columns right of the rail. The left is the
// page itself (header, Apps, Trays); the "what is up now" column moves after
// Trays, so the keyboard reaches the list before the pane, and CSS docks it
// on the right. Other ports' list moves out of its sheet into the inline
// card there, so the rows and their confirmed stop are the same code. Below
// the query everything goes back where the phone has it.
function wireWideApps() {
  const col = els.appsNowCol;
  const pane = col && col.parentNode;
  const listCard = pane && pane.querySelector('.apps-list-card');
  const body = els.listenersBody;
  if (!col || !listCard || !body || !els.otherPortsCardBody) return;
  const sheetHome = body.parentNode;
  const sheetNext = body.nextSibling;
  function place() {
    if (isWideLayout()) {
      if (els.otherPortsSheet.open) els.otherPortsSheet.close();
      pane.appendChild(col);
      els.otherPortsCardBody.appendChild(body);
    } else {
      pane.insertBefore(col, listCard);
      sheetHome.insertBefore(body, sheetNext);
    }
  }
  place();
  try {
    window.matchMedia(WIDE_LAYOUT_QUERY).addEventListener('change', place);
  } catch (_) { /* no matchMedia: the phone placement stands */ }
}

export function wireApps() {
  // Refresh the running-apps panel and the port probe the moment the Apps
  // tab is opened — both polls pause while the tab is hidden.
  els.tabApps.addEventListener('click', function () {
    fetchRunningApps().catch(function () {});
    fetchListeners().catch(function () {});
    retryPerf();
  });
  wireWideApps();
  // Nothing running: an app starts from the Apps list below.
  const runningEmptyAction = document.getElementById('runningAppsEmptyAction');
  if (runningEmptyAction) {
    runningEmptyAction.addEventListener('click', function () {
      revealInCard(document.querySelector('details.apps-list-card'));
    });
  }
  // Nothing running points at Other ports, the row right under the empty
  // state, which is where a restart's orphans show.
  wireListeners();
  wireCoding();
  wireFavoriteAgent();
  wireRenameDialog();
  wireScanDialog();
}
