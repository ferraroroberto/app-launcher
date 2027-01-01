/* The Packages card on the Code tab and its Update sheet.
 *
 * The server owns every rule (src/package_sync/): which repos pin a package,
 * the latest release, the update bot's open PR, and each repo's move (preflight,
 * branch, pin, install, gate, merge) and offers a restart. This module
 * lists, asks and counts, and reads the list only on an open or a Refresh tap.
 * Anything the server could not establish shows as unknown, with the reason.
 * The card's body and the sheet are built on the card's first open. A run goes
 * on on the server with the sheet closed; the card's count follows it and a
 * toast brings the totals.
 */

import { apiFailToast, jsonApi, toast, writeClipboard } from '../api.js';
import { actionRow } from '../widgets/action-rows.js';
import { chip } from '../widgets/glance.js';
import { setAsyncState } from '../widgets/async-state.js';
import { confirmDialog } from '../widgets/confirm-dialog.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { startPoll } from '../_vendored/data/poll/poll.js';
import { hideToast } from '../_vendored/surfaces/toast/toast.js';
import { openRestartSheet } from '../_vendored/shell/page-foot/restart-sheet.js';
import { setSwitch } from '../_vendored/controls/switch/switch.js';
import { wireConfigSwitch } from '../settings/claude-options.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { safeUrl } from '../_vendored/data/safe-link/safe-link.js';
import { SEP, keyOf, movable, planSections, runSections, stepWords, tried } from './package-sync-sections.js';

const LIST_PATH = '/api/package-sync';
// A run's count moves once a repo's gate ends, minutes apart; a second keeps the step current.
const POLL_MS = 1000;
const OUTCOME = {
  merged: ['updated', 'accent'], open: ['not merged', 'attention'], failed: ['failed', 'danger'],
  skipped: ['skipped', 'attention'], unknown: ['unknown', 'attention'], current: ['up to date', 'neutral'],
  waiting: ['waiting', 'neutral'], running: ['running', 'accent'], out: ['not in this run', 'neutral'],
};
// The report's order: what needs a person first, then what needs nothing.
const RANK = ['failed', 'unknown', 'open', 'skipped', 'merged', 'current'];
const SETTLED = ['merged', 'current'];

const view = { repos: [], packages: [], prsReadAt: null, run: null, listed: false, planned: false, drawn: '',
  // Kept across the sheet's re-renders, by repo and package: open check lists and filed issues.
  openChecks: new Set(), filed: {} };
let card = null;
let sheet = null;
let follow = null;

function el(id) {
  return document.getElementById(id);
}

function behind(row) {
  return row.state === 'behind';
}

// The row's state in one phrase, from what is pinned and what is released.
function stateWords(row) {
  if (row.state === 'current') return 'up to date';
  if (row.state === 'stale') return 'local checkout behind origin';
  if (behind(row)) return 'behind: ' + row.pinned + ' to ' + row.latest;
  return 'version unknown';
}

// What the last run did to this row, while that still describes it; else null. A merged move
// holds while the row sits on its target (or, mid-run, on the start the listing was read at),
// any other while its start and target are still the row's.
function lastResult(row) {
  const results = (view.run && view.run.results) || [];
  const x = results.find(function (r) { return r.id === row.id && r.package === row.package; });
  if (!x || x.outcome === 'current') return null;
  if (x.outcome === 'merged') {
    return ((row.state === 'current' || row.state === 'stale') && row.pinned === x.to) || (running() && row.pinned === x.from) ? x : null;
  }
  return row.pinned === x.from && (!x.to || x.to === row.latest) ? x : null;
}

function outcomeWord(x) {
  return x.gate_failed ? 'gate failed' : (OUTCOME[x.outcome] || OUTCOME.unknown)[0];
}

// Both versions, held on one line, or the one version where nothing moves.
function versions(from, to) {
  return to && to !== from ? from + '\u00a0\u2192\u00a0' + to : from;
}

// Every line of the sheet names a move the same way: repo, package, versions.
function moveName(name, pkg, from, to) {
  return [name, pkg, versions(from, to)].join(SEP);
}

function running() {
  return !!(view.run && view.run.started_at && !view.run.finished_at);
}

function revertButton(row) {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'icon-button action-row-verb';
  btn.dataset.track = 'package-sync.revert';
  btn.innerHTML = icon('rotate-ccw');
  btn.title = 'Revert ' + row.name + ' to ' + row.revert_to;
  btn.setAttribute('aria-label', 'Revert to ' + row.revert_to);
  btn.disabled = running();
  btn.addEventListener('click', function () { revert(row); });
  return btn;
}

function release(live) {
  return live.installed || 'unknown';
}

// Where a runtime row's app stands against the base's pin; nothing to say once it is live.
function liveWords(row) {
  const live = row.live;
  if (!live || live.state === 'live') return '';
  const serves = live.served ? ', app serves ' + live.served : '';
  const tried = live.attempt ? '. Go live: ' + live.attempt.reason : '';
  // A row that is behind carries both versions on its chip; an unknown one has no such chip.
  const read = live.state === 'behind' ? '' : ' (pinned ' + live.pin + ', installed ' + release(live) + ')';
  return (live.state === 'behind' ? 'not live' : 'live state unknown') + ': ' + live.why + read + serves + tried;
}

function liveChip(row) {
  const live = row.live;
  if (!live || live.state === 'live') return null;
  if (live.state === 'unknown') return chip('live unknown', 'attention');
  return chip('installed ' + release(live) + ', pinned ' + live.pin, 'attention');
}

// One chip: how the last run ended where it still says something, else where the row stands.
// None for a row that is up to date: its meta line says so.
function stateChip(row, x) {
  if (x && x.outcome === 'merged') return chip('updated', 'accent');
  if (x && x.gate_failed) return chip('gate failed', 'danger');
  return row.state === 'current' ? liveChip(row) : chip(stateWords(row), 'attention');
}

// The update bot's open pull request; nothing to say when there is none.
function prWords(pr) {
  if (pr.state === 'open') return 'automatic pull request to ' + pr.to + ' open';
  if (pr.state === 'none') return '';
  return 'pull request unknown: ' + pr.why;
}

function prLink(pr) {
  const a = document.createElement('a');
  a.className = 'icon-button action-row-verb';
  a.dataset.track = 'package-sync.pr';
  a.href = safeUrl(pr.url);
  a.target = '_blank';
  a.rel = 'noopener noreferrer';
  a.innerHTML = icon('external-link');
  a.title = 'Open pull request #' + pr.number;
  a.setAttribute('aria-label', a.title);
  return a;
}

// Moves this row's one package in this one repo; every other pin stays as it is.
function updateButton(row) {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'icon-button action-row-verb';
  btn.dataset.track = 'package-sync.update-one';
  btn.innerHTML = icon('arrow-up');
  btn.title = 'Update ' + row.package + ' in ' + row.name + ' to ' + row.latest;
  btn.setAttribute('aria-label', btn.title);
  btn.addEventListener('click', function () { updateOne(row); });
  return btn;
}

// The row's verbs: the bot's PR link, the revert and the update, whichever apply.
function verbs(row, x) {
  const list = [];
  if (row.pr.state === 'open' && row.pr.url) list.push(prLink(row.pr));
  if (row.revert_to) list.push(revertButton(row));
  // A merged move is done, even while the listing still reads the old pin.
  if (movable(row) && !(x && x.outcome === 'merged')) list.push(updateButton(row));
  if (list.length < 2) return list[0] || null;
  const span = document.createElement('span');
  span.className = 'package-sync-verbs';
  span.append(...list);
  return span;
}

function rowItem(row, note) {
  const x = lastResult(row);
  const state = stateChip(row, x);
  const chips = state ? [state] : [];
  if (row.state !== 'current' && row.live && row.live.state === 'behind') chips.push(liveChip(row));
  if (row.pr.state === 'open') chips.push(chip('PR #' + row.pr.number, 'accent'));
  // A merged row's chip says it all, a failed gate's chip names itself; any other outcome
  // carries its word with its reason.
  const why = !x || x.outcome === 'merged' ? '' : x.gate_failed ? x.reason : outcomeWord(x) + ': ' + x.reason;
  const said = x && x.next_step ? why + '. Next: ' + x.next_step : why;
  const li = actionRow({
    id: row.id + ':' + row.package,
    title: row.name,
    userTitle: true,
    // A no-break space before each dot, so a wrapped line never starts with one.
    // "up to date" is said only of a row whose app is known to run that release too.
    meta: [said, state || liveWords(row) ? '' : stateWords(row), row.pinned, row.package, liveWords(row),
      row.local_pinned ? 'this checkout still pins ' + row.local_pinned : '', row.state === 'current' ? '' : prWords(row.pr),
      row.settings_error, note].filter(Boolean).join(SEP),
    chips: chips,
    inert: true,
    trailing: verbs(row, x),
  }).li;
  if (x && x.fix_prompt) {
    li.append(...handOff(x));
  }
  return li;
}

// One line per package source: its latest release, why it could not be read, or that nothing here uses it.
// An icon and no chips set it apart from the repo rows.
function sourceLine(pkg) {
  const p = document.createElement('p');
  p.className = 'group-footer package-sync-source';
  p.innerHTML = icon('package');
  const text = document.createElement('span');
  text.textContent = pkg.name + ': ' + (pkg.repos === 0 ? 'no project here uses it'
    : pkg.error || 'latest ' + pkg.latest);
  p.append(text);
  return p;
}

// What a run's count is counting, short for the card's heading.
function progressWords(s) {
  return s.total ? 'Updating ' + s.step + ' of ' + s.total + ' moves' : 'Updating…';
}

// The card's count: how far a run is, else how many repos are behind.
function renderMeta() {
  const meta = el('packageSyncMeta');
  const go = el('packageSyncGo');
  const count = view.repos.filter(behind).length;
  const moves = view.repos.filter(movable).length;
  meta.textContent = running() ? progressWords(runSections(view.repos, view.run)) : count ? String(count) : '';
  meta.hidden = !meta.textContent;
  if (go) {
    go.disabled = !view.listed;
    go.textContent = running() ? 'Updating…' : moves ? 'Update ' + moves : 'Update';
  }
}

// A section's heading says how many rows it holds; an empty section without `keep` is left out.
function section(head, list, title, unit, lines, keep) {
  head.textContent = title + SEP + countWords(lines.length, unit);
  head.hidden = !lines.length && !keep;
  list.replaceChildren(...lines);
  list.hidden = !lines.length;
}

// The card's rows, split as the run (or, with none running, the last result and the next plan) has them.
function cardSections() {
  const s = running() ? runSections(view.repos, view.run) : null;
  const planned = s && new Set([...s.moves, ...s.waiting, ...(s.current ? [s.current] : [])].map(keyOf));
  const outside = s && new Set(s.out.filter(function (e) { return e.outcome === 'out'; })
    .map(function (e) { return keyOf(e.row); }));
  const lists = { moves: [], out: [] };
  view.repos.forEach(function (row) {
    const x = lastResult(row);
    const inUpdate = planned ? planned.has(keyOf(row)) : x ? tried(x) : movable(row);
    const note = outside && outside.has(keyOf(row)) && !x ? 'not part of this run' : '';
    lists[inUpdate ? 'moves' : 'out'].push(rowItem(row, note));
  });
  return lists;
}

function renderList() {
  el('packageSyncSourcesHead').hidden = !view.packages.length;
  el('packageSyncSources').replaceChildren(...view.packages.map(sourceLine));
  const lists = cardSections();
  section(el('packageSyncInHead'), el('packageSyncList'), 'In this update', 'package move', lists.moves,
    !!view.repos.length);
  section(el('packageSyncOutHead'), el('packageSyncOut'), 'Not in this update', 'repo row', lists.out);
  view.drawn = drawnKey();
  const footer = el('packageSyncFooter');
  footer.hidden = !view.listed;
  footer.textContent = view.prsReadAt
    ? 'Pull requests as GitHub was read at ' +
      new Date(view.prsReadAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) + '.'
    : 'Pull requests are not read yet; Refresh in a minute.';
}

// What moves a row between sections during a run; the card is redrawn only when it changes.
function drawnKey() {
  return running() ? view.run.results.length + '|' + view.run.current : '';
}

async function load(refresh) {
  const state = el('packageSyncState');
  if (!view.listed) setAsyncState(state, 'loading', { message: 'Reading the pinned packages…' });
  try {
    const body = await jsonApi(LIST_PATH + (refresh ? '?refresh=1' : ''), { headers: { 'X-Board-View': '1' } });
    view.repos = body.repos || [];
    view.packages = body.packages || [];
    view.prsReadAt = body.prs_read_at;
    // The list's copy of the run never replaces a newer one this page already follows.
    // Start stamps are ISO 8601, so they sort as text.
    if (!view.run || !view.run.started_at || String(body.run.started_at) >= view.run.started_at) view.run = body.run;
    view.listed = true;
    setSwitch(el('packageGoLiveToggle'), body.go_live !== false);
    if (!view.repos.length) setAsyncState(state, 'empty', {
      message: 'No repo in the projects folder pins a package.', action: 'Check again', onAction: refresh,
    });
    else setAsyncState(state, 'ready');
    renderList();
    renderMeta();
    if (running()) followRun();
    return null;
  } catch (exc) {
    if (view.listed) setAsyncState(state, 'stale', { message: 'Last read failed · showing the previous one' });
    else setAsyncState(state, 'error', { message: 'Could not read the pinned packages.', retry: load });
    return exc;
  }
}

// What a Refresh found; a version that could not be read is never counted as up to date.
function refreshedWords() {
  if (!view.repos.length) return 'no project pins a package';
  const late = view.repos.filter(behind).length;
  const stale = view.repos.filter(function (row) { return row.state === 'stale'; }).length;
  const unknown = view.repos.filter(function (row) { return row.state === 'unknown'; }).length;
  const dark = view.repos.filter(function (row) { return row.live && row.live.state !== 'live'; }).length;
  return [dark ? dark + ' not confirmed live' : '', late ? late + ' behind' : '', stale ? stale + ' local behind origin' : '', unknown ? unknown + ' unknown' : ''].filter(Boolean).join(', ') || 'all up to date';
}

// A tap's read: reading every source takes seconds, so a toast says it is running and then how it ended.
async function refresh() {
  const btn = el('packageSyncRefresh');
  btn.disabled = true;
  toast('Refreshing state…', '', { ms: 0 });
  const exc = await load(true);
  btn.disabled = false;
  // A sign-in failure toasts nothing, so the running toast is cleared first.
  hideToast();
  if (exc) apiFailToast('Refresh failed', exc);
  else toast('Refreshed: ' + refreshedWords(), 'ok');
}

// ------------------------------------------------------------------ sheet

const SHEET = '<div class="detail-card"><div class="detail-header">' +
  '<h2 id="packageSyncTitle" tabindex="-1" autofocus>' + icon('package') + ' <span id="packageSyncName"></span></h2>' +
  '<button data-track="package-sync.close" type="button" class="icon-button detail-close" aria-label="Close">' + icon('x') + '</button></div>' +
  '<p id="packageSyncIntro" class="dialog-section-hint" role="status" aria-live="polite"></p>' +
  '<div id="packageSyncSteps" class="package-sync-scroll">' +
  '<h3 id="packageSyncSheetSourcesHead" class="overline">Package sources</h3><div id="packageSyncSheetSources"></div>' +
  '<h3 id="packageSyncSheetInHead" class="overline"></h3>' +
  '<ul id="packageSyncSummary" class="git-sync-body git-sync-summary" aria-label="Totals by result" hidden></ul>' +
  '<ul id="packageSyncSheetIn" class="git-sync-body package-sync-steps" aria-labelledby="packageSyncSheetInHead"></ul>' +
  '<h3 id="packageSyncSheetOutHead" class="overline"></h3>' +
  '<ul id="packageSyncSheetOut" class="git-sync-body package-sync-steps" aria-labelledby="packageSyncSheetOutHead"></ul></div>' +
  '<div class="detail-actions"><button data-track="package-sync.confirm" type="button" id="packageSyncConfirm" class="button-primary detail-save-btn">Update</button></div></div>';

function buildSheet() {
  const d = document.createElement('dialog');
  d.className = 'detail-dialog';
  d.id = 'packageSyncSheet';
  d.dataset.trackView = 'sheet.package-sync';
  // The id the app's UX surface map lists, stamped here because the sheet is built in code.
  d.dataset.surface = 'code.package-sync-run';
  d.setAttribute('aria-labelledby', 'packageSyncTitle');
  // security-exempt: SHEET is constant markup plus the app's own icon(), no outside value
  d.innerHTML = SHEET;
  document.body.appendChild(d);
  d.querySelector('.detail-close').addEventListener('click', function () { d.close(); });
  d.querySelector('#packageSyncConfirm').addEventListener('click', function () {
    if (view.planned) start();
    else if (running()) return;
    else if (skipped().length) begin('/api/package-sync/retry-skipped');
    else d.close();
  });
  d.addEventListener('close', function () { view.planned = false; });
  return d;
}

function stepLine(name, key, why, word) {
  const li = document.createElement('li');
  li.dataset.step = key;
  const label = document.createElement('span');
  label.className = 'git-sync-name';
  label.textContent = name;
  const c = OUTCOME[key] || OUTCOME.unknown;
  li.append(label, chip(word || c[0], c[1]), reasonLine(why));
  return li;
}

function reasonLine(text) {
  const span = document.createElement('span');
  span.className = 'git-sync-reasons';
  span.textContent = text || '';
  return span;
}

// This app restarts through its own sheet (the app, or the app and the session
// host); another repo's tray restarts after one confirm. Cancel is "not now".
async function restartApp(x, btn) {
  if (x.restart === 'self') {
    if (!(await openRestartSheet())) toast('Restart it from the version line at the foot of the page', 'warn');
    return;
  }
  const ok = await confirmDialog({
    title: 'Restart ' + x.name + '?',
    message: 'Installs its requirements, then runs its own tray.bat --restart. Cancel leaves it running as it is.',
    action: 'Restart app',
    tone: 'primary',
  });
  if (!ok) return;
  btn.disabled = true;
  try {
    await terminalJsonApi('/api/package-sync/restart/' + encodeURIComponent(x.id) + '?package=' + encodeURIComponent(x.package),
      { method: 'POST', body: {} });
  } catch (exc) {
    apiFailToast(x.name + ' was not restarted', exc);
    btn.disabled = false;
    return;
  }
  btn.textContent = 'Restarted';
  toast(x.name + ' restarted', 'ok');
}

// The gate's failing lines, folded; a failure whose lines could not be read says so.
function failingChecks(x, key) {
  if (!(x.checks || []).length) {
    const p = document.createElement('p');
    p.className = 'git-sync-reasons package-sync-checks';
    p.textContent = 'failure detail unknown';
    return p;
  }
  const d = document.createElement('details');
  d.className = 'git-sync-reasons package-sync-checks';
  d.open = view.openChecks.has(key);
  d.addEventListener('toggle', function () { view.openChecks[d.open ? 'add' : 'delete'](key); });
  const summary = document.createElement('summary');
  summary.dataset.track = 'package-sync.fix-checks';
  summary.textContent = 'Failing checks';
  const pre = document.createElement('pre');
  pre.textContent = x.checks.join('\n');
  d.append(summary, pre);
  return d;
}

async function copyFix(x, btn) {
  try {
    await writeClipboard(x.fix_prompt, { host: btn });
  } catch (exc) {
    apiFailToast('Not copied', exc);
    return;
  }
  toast('Fix prompt copied', 'ok');
}

async function sendFix(x, key, btn) {
  btn.disabled = true;
  let filed;
  try {
    filed = await terminalJsonApi('/api/package-sync/fix/' + encodeURIComponent(x.id) + '?package=' +
      encodeURIComponent(x.package), { method: 'POST', body: {} });
  } catch (exc) {
    apiFailToast(x.name + ': not sent to the chief', exc);
    btn.disabled = false;
    return;
  }
  const ref = filed.repo + '#' + filed.number;
  const what = (filed.existed ? 'Already filed as ' : 'Filed ') + ref;
  if (filed.chief !== 'sent') {
    toast(what + ', but the chief was not told', 'warn');
    btn.disabled = false;
    return;
  }
  view.filed[key] = ref;
  btn.textContent = 'Sent ' + ref;
  renderList(); // the card's row offers the same hand-off
  toast(what + ' and sent to the chief', 'ok');
}

function fixActions(x, key) {
  const row = document.createElement('span');
  row.className = 'package-sync-fix';
  row.innerHTML = '<button type="button" class="button-surface" data-track="package-sync.fix-copy">Copy fix prompt</button>' +
    '<button type="button" class="button-surface" data-track="package-sync.fix-send">Send to chief</button>';
  const copy = row.firstElementChild;
  const send = row.lastElementChild;
  if (view.filed[key]) send.textContent = 'Sent ' + view.filed[key];
  send.disabled = !!view.filed[key];
  copy.addEventListener('click', function () { copyFix(x, copy); });
  send.addEventListener('click', function () { sendFix(x, key, send); });
  return row;
}

// What a kept branch offers: its failing checks when its gate or install said no, and the prompt.
// The result's own run is part of the key, so a later run's failure is its own.
function handOff(x) {
  const key = [x.run, x.id, x.package].join(':');
  return x.outcome === 'failed' ? [failingChecks(x, key), fixActions(x, key)] : [fixActions(x, key)];
}

function resultLine(x) {
  const li = stepLine(moveName(x.name, x.package, x.from, x.to), x.outcome, x.reason, x.gate_failed ? 'gate failed' : '');
  if (x.next_step) li.append(reasonLine('Next: ' + x.next_step));
  if (x.fix_prompt) li.append(...handOff(x));
  if (x.restart === 'self' || x.restart === 'tray') {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'button-surface';
    btn.dataset.track = 'package-sync.restart';
    btn.textContent = 'Restart…';
    btn.addEventListener('click', function () { restartApp(x, btn); });
    li.append(btn);
  }
  return li;
}

function skipped() {
  return ((view.run && view.run.results) || []).filter(function (r) { return r.outcome === 'skipped'; });
}

function byNeed(results) {
  return results.slice().sort(function (a, b) { return RANK.indexOf(a.outcome) - RANK.indexOf(b.outcome); });
}

// The totals per outcome, one line per repo and package; an outcome that needs nothing is folded.
function renderSummary(results) {
  const list = el('packageSyncSummary');
  list.replaceChildren(...RANK.map(function (k) {
    const rows = results.filter(function (r) { return r.outcome === k; });
    if (!rows.length) return null;
    const word = OUTCOME[k][0];
    const li = stepLine(word.charAt(0).toUpperCase() + word.slice(1) + ' (' + rows.length + ')', k, '');
    const lines = rows.map(function (r) {
      return reasonLine(r.name + ' (' + r.package + ' ' + versions(r.from, r.to) + ')');
    });
    li.lastElementChild.remove();
    if (SETTLED.includes(k)) li.append(foldedLines(lines));
    else li.append(...lines);
    return li;
  }).filter(Boolean));
  list.hidden = !results.length;
}

function foldedLines(lines) {
  const d = document.createElement('details');
  d.className = 'git-sync-reasons package-sync-checks';
  const summary = document.createElement('summary');
  summary.dataset.track = 'package-sync.summary-lines';
  summary.textContent = 'Show them';
  d.append(summary, ...lines);
  return d;
}

function countWords(n, one) {
  return n + ' ' + one + (n === 1 ? '' : 's');
}

// A row that is not in the update: a result that changed nothing keeps its own line.
function outLine(entry) {
  if (entry.result) return resultLine(entry.result);
  const item = entry.item || { name: entry.row.name, package: entry.row.package, from: entry.row.pinned };
  return stepLine(moveName(item.name, item.package, item.from, null), entry.outcome, entry.why);
}

// A move not settled yet: the versions it goes between.
function pendingLine(name, pkg, from, to) {
  return stepLine(moveName(name, pkg, from, to), 'waiting', '');
}

// The release a waiting move goes to; unnamed where the listing has none.
function targetOf(item) {
  const row = view.repos.find(function (r) { return keyOf(r) === keyOf(item); });
  return item.to || (row && row.latest);
}

const COUNTED = 'A move is one package in one repo, so a repo pinning both counts twice.';

function renderSheet() {
  if (!sheet) return;
  const intro = el('packageSyncIntro');
  const btn = el('packageSyncConfirm');
  const r = view.run;
  let moveLines;
  let outLines;
  el('packageSyncName').textContent = 'Update';
  if (view.planned) {
    const s = planSections(view.repos);
    intro.textContent = countWords(s.moves.length, 'package move') + ' to make. ' + COUNTED +
      ' Each is updated on a side branch and tested, one at a time. A pass goes into main; a failure changes nothing on main.';
    moveLines = s.moves.map(function (row) { return pendingLine(row.name, row.package, row.pinned, row.latest); });
    outLines = s.out.map(outLine);
    el('packageSyncSummary').hidden = true;
  } else {
    const s = runSections(view.repos, r);
    outLines = s.out.map(outLine);
    if (running()) {
      intro.textContent = (s.total ? 'Updating ' + s.step + ' of ' + s.total + ' package moves. ' + COUNTED
        : 'Checking the pins; no package move to make.') + ' You can close this sheet; the run goes on.';
      moveLines = s.moves.map(resultLine);
      if (s.current) moveLines.push(stepLine(r.current, 'running', stepWords(r)));
      moveLines.push(...s.waiting.map(function (w) { return pendingLine(w.name, w.package, w.from, targetOf(w)); }));
      el('packageSyncSummary').hidden = true;
    } else {
      moveLines = byNeed(s.moves).map(resultLine);
      intro.textContent = r && r.error ? 'Stopped early: ' + r.error : 'Done: ' +
        countWords(s.moves.length, 'package move') + ' in ' +
        countWords(new Set(s.moves.map(function (x) { return x.id; })).size, 'repo') + '. ' + COUNTED;
      renderSummary(s.moves);
    }
  }
  el('packageSyncSheetSourcesHead').hidden = !view.packages.length;
  el('packageSyncSheetSources').replaceChildren(...view.packages.map(sourceLine));
  section(el('packageSyncSheetInHead'), el('packageSyncSheetIn'), 'In this update', 'package move', moveLines, true);
  section(el('packageSyncSheetOutHead'), el('packageSyncSheetOut'), 'Not in this update', 'repo row', outLines);
  const again = !view.planned && !running() && skipped().length;
  if (view.planned) btn.dataset.track = 'package-sync.confirm';
  else if (again) btn.dataset.track = 'package-sync.retry-skipped';
  else btn.dataset.track = 'package-sync.done';
  btn.textContent = view.planned ? 'Update' : running() ? 'Updating…' : again ? 'Retry skipped (' + again + ')' : 'Close';
  btn.disabled = running() && !view.planned;
}

function openSheet() {
  if (!sheet) sheet = buildSheet();
  renderSheet();
  if (!sheet.open) sheet.showModal();
}

function finished() {
  const results = (view.run && view.run.results) || [];
  if (sheet && sheet.open) return;
  const by = {};
  results.forEach(function (r) { const w = outcomeWord(r); by[w] = (by[w] || 0) + 1; });
  const bad = results.some(function (r) { return (r.outcome !== 'merged' && r.outcome !== 'current') ||
    (r.prs || []).some(function (pr) { return pr.state === 'unknown'; }); });
  toast('Update: ' + Object.keys(by).sort().map(function (k) { return k + ' ' + by[k]; }).join(' · '),
    bad ? 'warn' : 'ok', { action: { label: 'Report', onClick: openSheet } });
}

async function tick() {
  const was = running();
  view.run = await jsonApi('/api/package-sync-progress');
  renderMeta();
  if (running() && drawnKey() !== view.drawn) renderList();
  renderSheet();
  if (was && !running()) {
    follow.stop();
    follow = null;
    finished();
    load(true);
  }
}

function followRun() {
  if (follow) return;
  follow = startPoll(tick, POLL_MS, { activeWhile: running });
  renderSheet();
}

async function begin(path, body) {
  try {
    view.run = await terminalJsonApi(path, { method: 'POST', body: body || {} });
  } catch (exc) {
    apiFailToast('Update did not start', exc);
    return false;
  }
  view.planned = false;
  renderMeta();
  renderList();
  followRun();
  return true;
}

function start() {
  begin('/api/package-sync/run');
}

// A tap during a run is refused out loud, never queued.
async function updateOne(row) {
  if (running()) {
    toast('An update is already running; wait for it to finish', 'warn');
    return;
  }
  const ok = await confirmDialog({
    title: 'Update ' + row.name + '?',
    message: 'Moves only ' + row.package + ', from ' + row.pinned + ' to ' + row.latest + '. It is tested on a side ' +
      'branch first, and only a pass goes into main.',
    action: 'Update',
    tone: 'primary',
  });
  if (!ok) return;
  if (await begin('/api/package-sync/run', { pairs: [{ id: row.id, package: row.package }] })) openSheet();
}

async function revert(row) {
  const ok = await confirmDialog({
    title: 'Revert ' + row.name + '?',
    message: 'Moves ' + row.package + ' from ' + row.pinned + ' back to ' + row.revert_to + '. It is tested on a side ' +
      'branch first, and only a pass goes into main.',
    action: 'Revert',
    tone: 'primary',
  });
  if (!ok) return;
  await begin('/api/package-sync/revert/' + encodeURIComponent(row.id) + '?package=' + encodeURIComponent(row.package));
  openSheet();
}

// The card's Update button: the running sheet, the plan, or one line on why there is nothing to run.
function onTap() {
  if (running()) {
    openSheet();
    return;
  }
  if (!view.repos.length) {
    toast('No repo in the projects folder pins a package', '');
    return;
  }
  view.planned = true;
  openSheet();
}

export function wirePackageSync(host) {
  card = host;
  el('packageSyncBody').innerHTML = '<div class="card-toolbar">' +
    '<button id="packageSyncGo" data-track="package-sync.update" type="button" class="button-surface" disabled>Update</button>' +
    '<button id="packageSyncRefresh" data-track="package-sync.refresh" type="button" class="button-surface git-refresh-btn" ' +
    'title="Check for new versions" aria-label="Refresh: check for new versions">' + icon('refresh-cw') + ' Refresh</button></div>' +
    '<div class="row-control-group" data-row-surface="settings"><label class="settings-row">' +
    '<span class="settings-row-label">Go live automatically</span>' +
    '<button data-track="package-sync.go-live" type="button" id="packageGoLiveToggle" class="toggle" role="switch" ' +
    'aria-checked="true" aria-label="Go live automatically" aria-describedby="packageGoLiveHelp">' +
    '<span class="knob"></span><span class="toggle-label">ON</span></button></label></div>' +
    '<p id="packageGoLiveHelp" class="field-help">A merged runtime bump is pulled, installed and restarted on ' +
    'this computer, once the checkout is clean and no session in it is mid-turn.</p>' +
    '<div id="packageSyncState" class="empty-state" role="status" aria-live="polite" hidden></div>' +
    '<h3 id="packageSyncSourcesHead" class="overline" hidden>Package sources</h3><div id="packageSyncSources"></div>' +
    '<h3 id="packageSyncInHead" class="overline" hidden></h3>' +
    '<ul id="packageSyncList" class="card-list action-rows" aria-labelledby="packageSyncInHead"></ul>' +
    '<h3 id="packageSyncOutHead" class="overline" hidden></h3>' +
    '<ul id="packageSyncOut" class="card-list action-rows" aria-labelledby="packageSyncOutHead"></ul>' +
    '<p id="packageSyncFooter" class="group-footer" hidden></p>';
  el('packageSyncGo').addEventListener('click', onTap);
  el('packageSyncRefresh').addEventListener('click', refresh);
  wireConfigSwitch(el('packageGoLiveToggle'), 'package_go_live', { label: 'Go live automatically' });
  card.addEventListener('toggle', function () { if (card.open) load(false); });
  if (card.open) load(false);
}
