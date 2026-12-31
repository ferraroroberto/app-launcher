/* A session's share of the machine: its CPU figure and the processes behind it.
 *
 * The reading (`load` on a sessions row and on GET .../context) is the server's:
 * the hub's lane figures, smoothed, with `hot` already decided. A session with
 * no `load` is unknown, never 0%.
 *
 * A Sessions row and the session view's header show the share as the same plain
 * percentage; a tap on it opens the lane's processes (GET .../load), read while
 * the sheet is open.
 */

import { els, state } from '../state.js';
import { jsonApi, sessionRoute } from '../api.js';
import { setAsyncState } from '../widgets/async-state.js';
import { actionRow } from '../widgets/action-rows.js';
import { sessionTitle } from '../shared/session-title.js';
import { startPoll } from '../_vendored/data/poll/poll.js';

const SHEET_POLL_MS = 5000;

function memoryText(mb) {
  if (typeof mb !== 'number') return 'RAM unknown';
  return (mb >= 1024 ? (mb / 1024).toFixed(1) + ' GB' : Math.round(mb) + ' MB') + ' RAM';
}

// "25% of machine · 4 of 16 cores · 3.2 GB RAM", or that it is unknown.
export function loadText(load) {
  if (!load) return 'CPU and memory unknown';
  return load.percent + '% of machine · ' + load.cores_used + ' of ' + load.cores +
    ' cores · ' + memoryText(load.memory_mb);
}

// The same words for a toast: a line may break between figures, never inside one.
export function loadToastText(load) {
  const text = load ? 'CPU ' + loadText(load) : loadText(null);
  return text.split(' · ').map(function (part) { return part.replace(/ /g, '\u00a0'); }).join(', ');
}

// A lane's plain figure. A known one is a button that opens the lane's
// processes; an unknown one is a dash, never a 0%, and on a row a tap on it is
// a tap on the row.
export function laneShare(s, openSession) {
  const el = document.createElement(s.load ? 'button' : 'span');
  el.className = 'lane-share';
  if (!s.load) {
    el.textContent = '\u2013';
    el.title = loadText(null);
    el.setAttribute('role', 'img');
    el.setAttribute('aria-label', 'CPU unknown');
    el.addEventListener('click', function () { openSession(s); });
    return el;
  }
  el.type = 'button';
  el.dataset.track = 'sessions.lane-ring';
  el.textContent = s.load.percent + '%';
  el.title = loadText(s.load);
  el.setAttribute('aria-label', 'CPU ' + loadText(s.load) + '. Show processes');
  el.addEventListener('click', function () { openLaneProcesses(s); });
  return el;
}

// The session view header's figure: the row's own element, rebuilt only when
// the reading changes so a poll never takes focus off it. A dash has nothing to
// open there, since the session is already on screen.
export function renderHeaderShare(el, session, load) {
  if (!el) return;
  el.hidden = !session;
  const key = session ? session.session_id + ' ' + loadText(load) : '';
  if (el.dataset.reading === key) return;
  el.dataset.reading = key;
  if (!session) {
    el.replaceChildren();
    return;
  }
  el.replaceChildren(laneShare(Object.assign({}, session, { load: load }), function () {}));
}

// ------------------------------------------------------- the processes sheet

let view = null;   // { session, poll } while the sheet is open

function share(percent) {
  if (typeof percent !== 'number') return 'CPU unknown';
  return 'CPU ' + (percent > 0 && percent < 1 ? '<1' : Math.round(percent)) + '%';
}

function processRow(p) {
  return actionRow({
    className: 'lane-process',
    title: p.entry ? p.name + ' · ' + p.entry : p.name,
    meta: share(p.cpu_percent) + ' · ' + memoryText(p.memory_mb) + ' · pid ' + p.pid,
    inert: true,
  }).li;
}

function render(data) {
  els.laneSummary.textContent = loadText(data.load);
  if (data.state !== 'ok') {
    els.laneRows.replaceChildren();
    els.laneMore.hidden = true;
    setAsyncState(els.laneState, 'error', { message: 'The processes can’t be read right now.' });
    return;
  }
  const rows = data.processes.map(processRow);
  els.laneRows.replaceChildren.apply(els.laneRows, rows);
  const hidden = data.total - rows.length;
  els.laneMore.hidden = hidden <= 0;
  els.laneMore.textContent = hidden > 0 ? 'And ' + hidden + ' quieter processes' : '';
  if (rows.length) setAsyncState(els.laneState, 'ready');
  else setAsyncState(els.laneState, 'empty', { message: 'No processes in this lane', glyph: 'gauge' });
}

async function read(target) {
  let data = null;
  try {
    data = await jsonApi(sessionRoute(target.session.session_id, '/load'));
  } catch (_) {
    data = null;
  }
  if (view !== target) return;
  render(data || { state: 'unknown', load: null });
}

export function openLaneProcesses(s) {
  if (!els.laneSheet || els.laneSheet.open) return;
  const target = view = { session: s, poll: null };
  els.laneName.textContent = sessionTitle(s);
  els.laneOpen.textContent = onScreen(s) ? 'Done' : 'Open session';
  els.laneSummary.textContent = loadText(s.load);
  els.laneRows.replaceChildren();
  els.laneMore.hidden = true;
  setAsyncState(els.laneState, 'loading', { message: 'Reading processes…', glyph: 'hourglass' });
  els.laneSheet.showModal();
  target.poll = startPoll(function () { return read(target); }, SHEET_POLL_MS);
  target.poll.kick();
}

// Whether the session view is already showing this session.
function onScreen(session) {
  return !!state.sessionView && state.sessionView.session.session_id === session.session_id;
}

// `openSession` is passed in: sessions.js imports this module.
export function wireLaneLoad(openSession) {
  if (!els.laneSheet) return;
  els.laneClose.addEventListener('click', function () { els.laneSheet.close(); });
  els.laneOpen.addEventListener('click', function () {
    const session = view && view.session;
    els.laneSheet.close();
    if (session && !onScreen(session)) openSession(session);
  });
  els.laneSheet.addEventListener('close', function () {
    if (view && view.poll) view.poll.stop();
    view = null;
  });
}
