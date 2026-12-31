/* A session's share of the machine: its CPU figure and the processes behind it.
 *
 * The reading (`load` on a sessions row and on GET .../context) is the server's:
 * the hub's lane figures, smoothed, with `hot` already decided. A session with
 * no `load` is unknown, never 0%.
 *
 * A Sessions row shows the share as a plain percentage; a tap on it opens the
 * lane's processes (GET .../load), read while the sheet is open. The session
 * view's header draws it as a ring: its arc is the share of all the machine's
 * cores, and a hot lane's arc is also thicker.
 */

import { els } from '../state.js';
import { jsonApi, sessionRoute } from '../api.js';
import { setAsyncState } from '../widgets/async-state.js';
import { actionRow } from '../widgets/action-rows.js';
import { sessionTitle } from '../shared/session-title.js';
import { startPoll } from '../_vendored/data/poll/poll.js';

const SHEET_POLL_MS = 5000;
const RADIUS = 10.5;
const LENGTH = 2 * Math.PI * RADIUS;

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

// Draw `load` into an element holding the ring's markup.
function paintRing(el, load) {
  const percent = Math.max(0, Math.min(100, load.percent));
  el.dataset.hot = String(!!load.hot);
  el.dataset.percent = String(percent);
  el.querySelector('.lane-ring-fill').setAttribute(
    'stroke-dasharray', (LENGTH * percent / 100).toFixed(2) + ' ' + LENGTH.toFixed(2));
  el.querySelector('.lane-ring-number').textContent = String(percent);
}

function ringMarkup() {
  const circle = function (cls) {
    return '<circle class="' + cls + '" cx="12" cy="12" r="' + RADIUS + '" ' +
      'transform="rotate(-90 12 12)"></circle>';
  };
  return '<span class="lane-ring-dial" aria-hidden="true"><svg viewBox="0 0 24 24" focusable="false">' +
    circle('lane-ring-track') + circle('lane-ring-fill') +
    '</svg><span class="lane-ring-number"></span></span>';
}

// A Sessions row's plain figure. A known one is a button that opens the lane's
// processes; an unknown one is a dash, never a 0%, and a tap on it is a tap on
// the row.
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

// The chat / terminal header's ring: shown when there is a reading.
export function renderHeaderRing(el, load) {
  if (!el) return;
  el.hidden = !load;
  if (!load) return;
  if (!el.firstElementChild) el.innerHTML = ringMarkup();
  paintRing(el, load);
  el.setAttribute('aria-label', 'CPU ' + loadText(load));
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
  els.laneSummary.textContent = loadText(s.load);
  els.laneRows.replaceChildren();
  els.laneMore.hidden = true;
  setAsyncState(els.laneState, 'loading', { message: 'Reading processes…', glyph: 'hourglass' });
  els.laneSheet.showModal();
  target.poll = startPoll(function () { return read(target); }, SHEET_POLL_MS);
  target.poll.kick();
}

// `openSession` is passed in: sessions.js imports this module.
export function wireLaneLoad(openSession) {
  if (!els.laneSheet) return;
  els.laneClose.addEventListener('click', function () { els.laneSheet.close(); });
  els.laneOpen.addEventListener('click', function () {
    const session = view && view.session;
    els.laneSheet.close();
    if (session) openSession(session);
  });
  els.laneSheet.addEventListener('close', function () {
    if (view && view.poll) view.poll.stop();
    view = null;
  });
}
