/* The Code tab's Gates card: each gate starting, running or queued on this PC, from
 * GET /api/gates. Read-only. "No gate running" is a live read's answer only:
 * a read that failed, or gate files that could not be read, say so instead.
 */

import { jsonApi } from '../api.js';
import { singleFlight } from '../_vendored/data/poll/poll.js';
import { fmtDuration } from '../shared/format.js';
import { actionRow } from '../widgets/action-rows.js';
import { failedFetchState, setAsyncState } from '../widgets/async-state.js';

const byId = function (id) { return document.getElementById(id); };
let readAt = 0;

export const fetchGates = singleFlight(async function () {
  try {
    const body = await jsonApi('/api/gates');
    readAt = Date.now();
    render(body);
  } catch (exc) {
    console.warn('gates fetch failed', exc);
    byId('gatesEmpty').hidden = true;
    byId('gatesTitle').textContent = 'Gates';
    failedFetchState(byId('gatesState'), readAt > 0, readAt, 'the gates', retry);
  }
});

function retry() {
  setAsyncState(byId('gatesState'), 'loading', { message: 'Reading gates…' });
  fetchGates.fresh();
}

function render(body) {
  const gates = body.gates || [];
  const unknown = body.state !== 'ok';
  const rows = document.createDocumentFragment();
  gates.forEach(function (g) { rows.appendChild(gateRow(g)); });
  byId('gatesList').replaceChildren(rows);
  // A count that may be missing gates is not a count.
  byId('gatesTitle').textContent = unknown || !gates.length ? 'Gates' : 'Gates · ' + gates.length;
  byId('gatesEmpty').hidden = unknown || gates.length > 0;
  if (unknown) {
    setAsyncState(byId('gatesState'), 'error', {
      message: gates.length ? 'Some gate files could not be read; there may be more gates.'
        : 'Gate state unknown: its files could not be read.',
    });
  } else {
    setAsyncState(byId('gatesState'), 'ready');
  }
}

function gateRow(g) {
  return actionRow({
    className: 'gate-item',
    title: g.repo + (g.issue != null ? ' #' + g.issue : ''),
    userTitle: true,
    meta: gateMeta(g),
    inert: true,
  }).li;
}

const STATUS_WORDS = {
  running: 'running',
  starting: 'starting · checks before the queue',
  waiting: 'waiting for a slot',
  unknown: 'state unknown',
};

function gateMeta(g) {
  const where = g.where === 'unknown' ? 'where: unknown'
    : g.where === 'local' ? 'local' : 'on ' + g.where;
  const parts = [
    STATUS_WORDS[g.status] || STATUS_WORDS.unknown,
    duration(g.elapsed_seconds),
    where,
    g.stage ? stageWords(g.stage) : progress(g),
  ];
  // A gate is the normal case; any other label says which run this is.
  if (g.label !== 'gate') parts.unshift(g.label);
  return parts.join(' · ');
}

// The stage the gate itself published; 'unknown' is one it published unreadably.
function stageWords(stage) {
  if (stage === 'unknown') return 'stage unknown';
  return stage.name + ' · ' + stage.index + ' of ' + stage.total;
}

// The estimate is elapsed over the repo's typical run, never a reading from inside the gate.
function progress(g) {
  if (g.history === 'none') return 'no history';
  if (g.history !== 'known') return 'history unknown';
  const typical = g.typical_seconds;
  if (g.run_seconds == null) return 'usually ' + duration(typical);
  if (g.run_seconds >= typical) return 'over the usual ' + duration(typical);
  return '≈ ' + Math.floor(100 * g.run_seconds / typical) + '%, ' +
    duration(typical - g.run_seconds) + ' left';
}

function duration(seconds) {
  return fmtDuration(seconds, { granular: true });
}
