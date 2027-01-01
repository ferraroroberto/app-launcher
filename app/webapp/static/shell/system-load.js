/* The page header's CPU reading: "is the box loaded?" at a glance
 * on every tab, and "by what?" one tap away.
 *
 * Every pane's home-head carries a .cpu-reading button left of the theme
 * toggle. The number is the usage, the local-llm-hub's whole-machine figure,
 * which the Sessions card's CPU section draws from this same reading
 * (sessions/cpu-section.js); its colour is the computer's health: muted
 * at rest, attention or danger when the CPU has averaged high for minutes
 * (the server's rule, src/system_load.py) or the local-llm-hub's verdict on
 * the machine is "watch" or "act" (cpu-level.js takes the worse of the two).
 * A short spike never colours it. With no reading from the hub the number is
 * "–", never "0%" and never the server's own sample, which supplies only the
 * level, the memory and the process rows.
 *
 * One small poll for the whole page, never one per tab: the server answers
 * from cached readings, and the poll skips while the
 * page is hidden. Coming back to the foreground reads once at once. While
 * a sampler is still taking its first sample, a few short retries follow.
 *
 * The verdict is read on the same poll. One that could not be read is "Not
 * confirmed" in the sheet, never "OK", and colours nothing; the hub does the
 * alerting. The same verdict feeds the port and commit rows in this sheet (machine-health.js) and
 * the alerts, each with its Clear (health/pc-alerts.js); a cleared one is out
 * of the verdict until it happens again.
 *
 * The sheet also shows the PC's private IP with a Copy action, from the
 * /api/status payload the page already holds and re-read each time the sheet
 * opens; an address that could not be read is "Unknown" and Copy is disabled.
 */

import { SYSTEM_LOAD_WARMING_MAX_RETRIES, SYSTEM_LOAD_WARMING_RETRY_MS, state } from '../state.js';
import { jsonApi, logPollFailure, toast, apiFailToast } from '../api.js';
import { confirmDialog } from '../widgets/confirm-dialog.js';
import { el, sheetRow } from '../widgets/dom-utils.js';
import { pctText } from '../shared/format.js';
import { readStatus } from '../shared/voice-gate.js';
import { appendMachineRows } from './machine-health.js';
import { renderCpu } from '../sessions/cpu-section.js';
import { copyText } from '../apps/apps-listeners.js';
import { launcherAnswered, launcherFailed, wireLauncherLight } from '../health/launcher-light.js';
import { HEALTH_TONES, headerLevel } from './cpu-level.js';
import { alertsBlock } from '../health/pc-alerts.js';

// A webapp that hangs never fails a read by itself, and the poll waits for each
// one to settle. Under the poll's 10 s, so a hang shows within one interval.
const LOAD_TIMEOUT_MS = 8000;

// The last payload; null when the fetch itself failed. Before the first
// answer it reads as the server's own "still taking the first sample".
let reading = { level: 'unknown', reason: 'warming' };
// The hub's verdict: undefined before the first answer, null when the launcher
// could not be asked.
let health;
let clearsAnswered = 0;
let retryTimer = null;
let warmingRetries = 0;

// The server's own sample: the level, memory and process rows.
function sampleKnown(r) {
  return !!(r && r.level !== 'unknown');
}

// The machine's CPU percent, from the hub; null when there is no reading.
function machinePercent(r) {
  return r && r.cpu && r.cpu.state === 'ok' ? r.cpu.percent : null;
}

// Why a reading is unknown, in words: each condition its own message.
function unknownText(r) {
  const reason = r ? r.reason : 'fetch';
  if (reason === 'warming') return 'Reading the CPU…';
  if (reason === 'stale') return 'Last reading is too old';
  if (reason === 'error') return "Couldn't read the CPU";
  return "Couldn't reach the launcher";
}

function gb(bytes) {
  return (bytes / 1024 ** 3).toFixed(1).replace(/\.0$/, '');
}

function coresText(n) {
  const v = Math.round(n * 10) / 10;
  return v + (v === 1 ? ' core' : ' cores');
}

// What the CPU's own level adds to the label: how long the average has held.
const CPU_WORDS = { attention: ', high for 2 minutes', danger: ', very high for 5 minutes' };

function renderReadings() {
  const percent = machinePercent(reading);
  const known = percent !== null;
  const h = healthView();
  // A number whose sample is still warming is shown, uncoloured.
  const level = headerLevel(known && sampleKnown(reading) ? reading.level : 'unknown', h.verdict);
  const text = known ? pctText(percent) : '–';
  const verdict = HEALTH_TONES[h.verdict] ? HEALTH_WORDS[h.verdict].toLowerCase() : '';
  let label = known ? 'CPU ' + text + (CPU_WORDS[reading.level] || '') : 'CPU load unknown';
  if (verdict) label += '. PC health: ' + verdict + (h.reason ? ', ' + h.reason : '');
  label += known && !verdict ? '. Show the busiest processes' : '. Show details';
  document.querySelectorAll('.cpu-reading').forEach(function (btn) {
    btn.textContent = text;
    btn.dataset.level = level;
    btn.title = verdict ? 'CPU load. PC health: ' + verdict : 'CPU load';
    btn.setAttribute('aria-label', label);
  });
}

// What the hub's health verdict reads as here. Anything the launcher could not
// read (no answer yet is `pending`) is its own state and never reads "ok".
const HEALTH_WORDS = { ok: 'OK', watch: 'Watch', act: 'Needs action', unknown: 'Not confirmed' };
function healthView() {
  if (health === undefined) return { verdict: 'pending' };
  if (!health || !HEALTH_WORDS[health.verdict]) return { verdict: 'unknown', why: 'launcher' };
  return health;
}

function unknownHealthText(h) {
  if (h.why === 'disabled') return 'The hub is not set up in Settings';
  if (h.why === 'address') return h.reason || "The hub's address couldn't be read";
  if (h.why === 'unreachable') return "Couldn't reach the hub";
  if (h.why === 'unreadable') return "The hub's answer wasn't a verdict";
  if (h.why === 'hub') return h.reason || "The hub couldn't confirm the machine's health";
  return "Couldn't reach the launcher";
}

// The hub's verdict first: a coloured header reading points here. A cleared
// condition still over its limit is said in words, so it never reads "OK".
function healthWord(h) {
  if (h.verdict === 'pending') return 'Reading…';
  return h.verdict === 'ok' && (h.still_over || []).length ? 'Cleared' : HEALTH_WORDS[h.verdict];
}

function appendVerdictRows(body, h) {
  const row = sheetRow('Health', healthWord(h), 'health');
  if (HEALTH_TONES[h.verdict]) row.lastChild.dataset.tone = HEALTH_TONES[h.verdict];
  body.appendChild(row);
  if (h.owner && h.verdict !== 'unknown') body.appendChild(sheetRow('Owner', h.owner, 'owner'));
}

// Under the verdict and its alerts. The hub's one line stands in for the alerts
// when the answer lists none.
function appendHealthNotes(body, h, alerts) {
  const notes = h.verdict === 'unknown' ? [unknownHealthText(h)]
    : alerts ? [] : [h.reason, h.fix ? 'Suggested: ' + h.fix : null];
  const over = h.still_over || [];
  if (over.length) notes.push('Cleared, still over the limit: ' + over.join('; '));
  notes.filter(Boolean).forEach(function (text) {
    body.appendChild(el('p', 'cpu-sheet-note', text));
  });
  if (h.auto_restarted) body.appendChild(autoRestartNote(h.auto_restarted));
  // Only an allowlisted process gets the button; the server decides which.
  if (h.restart_id && h.verdict !== 'unknown') {
    const btn = el('button', 'button-tint cpu-sheet-restart', 'Restart');
    btn.type = 'button';
    btn.addEventListener('click', function () { restartOwner(h); });
    body.appendChild(btn);
  }
}

// "Restarted automatically at 02:14": the night restart's own line. A process
// that did not come back says so instead of reading as a clean restart.
function autoRestartNote(a) {
  const base = 'Restarted automatically at ' + a.at + ' · ' + a.owner;
  return el('p', 'cpu-sheet-note', a.outcome === 'not confirmed' ? base + ', but it did not come back' : base);
}

// What a restart reports. `relaunch` is null for a target its host relaunches;
// for one this app starts again it is its own state, and "not confirmed" is a warning.
function restartToast(r) {
  const stopped = 'Stopped ' + r.stopped.join(', ') + '.';
  if (r.relaunch === 'not confirmed') return [stopped + " It did not come back; start it from the Start menu.", 'error'];
  if (r.relaunch) return [stopped + ' Running again.', 'good'];
  return [stopped, 'good'];
}

async function restartOwner(h) {
  const ok = await confirmDialog({
    title: 'Restart ' + h.owner + '?',
    message: 'This stops it on the PC and starts it again. The hub re-checks within ten minutes.',
    action: 'Restart',
  });
  if (!ok) return;
  const host = document.getElementById('cpuSheetToast');
  try {
    const r = await jsonApi('/api/system/restart/' + encodeURIComponent(h.restart_id), { method: 'POST' });
    const [text, tone] = restartToast(r);
    toast(text, tone, { host });
  } catch (exc) {
    apiFailToast('Restart failed', exc, { host });
  }
  await fetchHealth();
}

function currentIp() {
  return (state.status && state.status.private_ip) || null;
}

// The PC's private IP and a Copy that puts exactly that string on the clipboard.
// One node for the sheet's life, updated in place: a poll rebuilds the other
// rows, and a button replaced between press and release never gets its click.
let ipRow = null;

function ipRowUpdated() {
  if (!ipRow) {
    ipRow = sheetRow('IP', 'Unknown', 'ip');
    const btn = el('button', 'button-ghost', 'Copy');
    btn.type = 'button';
    btn.dataset.track = 'cpu.copy-ip';
    btn.addEventListener('click', function () {
      const ip = currentIp();
      if (!ip) return;
      copyText(ip, 'IP address', {
        host: document.getElementById('cpuSheetToast'),
        noun: 'IP address',
        byHand: 'Select it and copy by hand.',
      });
    });
    ipRow.appendChild(btn);
  }
  const ip = currentIp();
  // An address is the system's word, so it is drawn as code (COMP-11).
  ipRow.querySelector('.usage-sheet-value')
    .replaceChildren(ip ? el('code', null, ip) : 'Unknown');
  ipRow.querySelector('button').disabled = !ip;
  return ipRow;
}

// Re-read the address when the sheet opens, so a changed one shows without a
// reload; a failed read keeps the last value.
async function refreshIp() {
  try {
    await readStatus();
  } catch (exc) {
    logPollFailure('private ip refresh failed', exc);
    return;
  }
  const dialog = sheet();
  if (dialog && dialog.open) renderSheet();
}

function renderSheet() {
  const body = document.getElementById('cpuSheetBody');
  if (!body) return;
  // The address row sits above the port and holder rows: it is read at a
  // glance, and those lists push everything under them past the phone's fold.
  // Everything else is rebuilt around the IP node and the alerts, whose
  // buttons must stay attached.
  const h = healthView();
  const ip = ipRowUpdated();
  const alerts = alertsBlock(h, takeHealth);
  Array.from(body.children).forEach(function (child) {
    if (child !== ip && child !== alerts) child.remove();
  });
  const head = document.createDocumentFragment();
  appendVerdictRows(head, h);
  const notes = document.createDocumentFragment();
  appendHealthNotes(notes, h, alerts);
  const rest = document.createDocumentFragment();
  if (h.verdict !== 'unknown') appendMachineRows(rest, h);
  appendReadingRows(rest);
  if (ip.parentNode !== body) body.appendChild(ip);
  if (alerts && alerts.parentNode !== body) body.insertBefore(alerts, ip);
  body.insertBefore(head, alerts || ip);
  body.insertBefore(notes, ip);
  body.appendChild(rest);
}

// The sheet's CPU row: the hub's percent, or why there is none.
function cpuRowText(r) {
  const percent = machinePercent(r);
  if (percent !== null) return r.cores ? pctText(percent) + ' of ' + r.cores + ' cores' : pctText(percent);
  return r && r.cpu ? 'No reading from local-llm-hub' : unknownText(r);
}

function appendReadingRows(body) {
  const r = reading;
  const cpuRow = sheetRow('CPU', cpuRowText(r), 'cpu');
  if (machinePercent(r) !== null && sampleKnown(r) && r.level !== 'normal') cpuRow.lastChild.dataset.tone = r.level;
  body.appendChild(cpuRow);
  if (!sampleKnown(r)) {
    // No answer at all, or still the first one: the CPU row has said it.
    if (r && r.cpu) body.appendChild(sheetRow('Processes', unknownText(r), 'top-none'));
    return;
  }
  const mem = r.memory;
  body.appendChild(sheetRow(
    'Memory',
    mem && mem.total_bytes
      ? gb(mem.used_bytes) + ' of ' + gb(mem.total_bytes) + ' GB (' + pctText(mem.percent) + ')'
      : 'Unknown',
    'memory'
  ));
  body.appendChild(el('p', 'cpu-sheet-caption', 'Busiest processes, last few seconds'));
  if (!r.top || !r.top.length) {
    body.appendChild(sheetRow('Processes', 'None busy', 'top-none'));
    return;
  }
  r.top.forEach(function (p, i) {
    body.appendChild(sheetRow(groupLabel(p), coresText(p.cores), 'top-' + i));
  });
  // What the rows above do not explain, so they add up to the CPU line.
  // Hidden when it rounds to nothing.
  if (typeof r.other_cores === 'number' && Math.round(r.other_cores * 10) > 0) {
    body.appendChild(sheetRow('Everything else', coresText(r.other_cores), 'other'));
  }
}

// "python ×16 · fleet-config-wt-1440": a count only for a real group (never
// "×1"), and the repo or worktree folder when the server resolved one.
function groupLabel(p) {
  return p.name + (p.count > 1 ? ' ×' + p.count : '') + (p.owner ? ' · ' + p.owner : '');
}

function sheet() {
  return document.getElementById('cpuSheet');
}

function render() {
  renderReadings();
  const dialog = sheet();
  if (dialog && dialog.open) renderSheet();
}

async function fetchHealth() {
  const clearsBefore = clearsAnswered;
  let answer = null;
  try {
    answer = await jsonApi('/api/system/health');
  } catch (exc) {
    logPollFailure('pc health poll failed', exc);
  }
  // A clear answered meanwhile: this verdict was read before it.
  if (clearsAnswered !== clearsBefore) return;
  health = answer;
  render();
}

// The answer to a Clear is the verdict that is left.
function takeHealth(answer) {
  clearsAnswered += 1;
  health = answer;
  render();
}

export async function fetchSystemLoad() {
  if (document.hidden) return;
  // Its own request: the verdict changes every few minutes, and a slow hub
  // must never hold up the CPU reading.
  fetchHealth().catch(function () {});
  try {
    reading = await jsonApi('/api/system/load', { signal: AbortSignal.timeout(LOAD_TIMEOUT_MS) });
  } catch (exc) {
    reading = null;
    render();
    // An old figure would pass for the machine's load now.
    renderCpu(null);
    launcherFailed(exc);
    logPollFailure('system load poll failed', exc);
    return;
  }
  render();
  renderCpu(reading && reading.cpu);
  const launcher = reading && reading.launcher;
  launcherAnswered(launcher);
  // The first answers land ~2 s after the first read wakes their samplers: a
  // short retry instead of a "–" for a whole poll, a bounded number of times.
  if (!reading || (reading.reason !== 'warming' && !(launcher && launcher.why === 'warming'))) {
    warmingRetries = 0;
  } else if (!retryTimer && warmingRetries < SYSTEM_LOAD_WARMING_MAX_RETRIES) {
    warmingRetries += 1;
    retryTimer = setTimeout(function () {
      retryTimer = null;
      fetchSystemLoad().catch(function () {});
    }, SYSTEM_LOAD_WARMING_RETRY_MS);
  }
}

function openSheet() {
  const dialog = sheet();
  if (!dialog) return;
  renderSheet();
  if (!dialog.open) dialog.showModal();
  refreshIp().catch(function () {});
}

function closeSheet() {
  const dialog = sheet();
  if (dialog && dialog.open) dialog.close();
}

// The poll itself is armed by main.js after the boot fetch, like every
// other poll, and it owns the read on return to the foreground; this wires the taps.
export function wireSystemLoad() {
  renderReadings();
  wireLauncherLight();
  document.querySelectorAll('.cpu-reading').forEach(function (btn) {
    btn.addEventListener('click', openSheet);
  });
  const close = document.getElementById('cpuSheetClose');
  const done = document.getElementById('cpuSheetDone');
  if (close) close.addEventListener('click', closeSheet);
  if (done) done.addEventListener('click', closeSheet);
}
