/* The session view header's rings: the Sessions row's own pair
 * (session-rings.js), kept in step with the open session.
 *
 * The context figure is the one the agent itself reports, read off the
 * session's terminal (GET /api/claude-code/sessions/{sid}/context): the fleet
 * statusline's `NN%c` for Claude Code, the prompt divider's `ctx NN%` for
 * Antigravity. A figure that can't be re-read right now stays, marked stale.
 * Where the screen gives none, the row's own figure (`context_percent`) stands.
 * The same read carries the session's CPU and memory (`load`); what the session
 * is doing comes from its row, which the open view re-reads.
 *
 * Polled on its own route, never the transcript, so a window sitting on
 * Terminal still fetches no chat: once on open and on every mode
 * switch (session-overlay.js calls syncContextRing), then every
 * CONTEXT_POLL_MS while the overlay is open and the page is visible.
 */

import { els, state } from '../state.js';
import { jsonApi, sessionRoute } from '../api.js';
import { sessionMarkState } from '../widgets/glance.js';
import { isChiefSession } from '../shared/session-kinds.js';
import { sessionRings } from './session-rings.js';
import { startPoll } from '../_vendored/data/poll/poll.js';

const CONTEXT_POLL_MS = 10000;

// The session being read, and the poll that reads it. The id also
// keeps a number read for one session from showing over another.
let ringSid = null;
let poll = null;
// The last answer for that session; null until one lands.
let answer = null;

// The view's own session, which its poll keeps current, over the list's row,
// which pauses under the view.
function viewSession() {
  const v = state.sessionView;
  if (!v) return null;
  const sid = v.session.session_id;
  const row = (state.sessions || []).find(function (x) { return x.session_id === sid; });
  return Object.assign({}, row, v.session);
}

function readingOf(s) {
  const reading = {
    status: sessionMarkState(s.board_status, isChiefSession(s)),
    load: s.load || null, percent: s.context_percent, stale: false, reason: null,
  };
  if (!answer) return reading;
  reading.load = answer.load || null;
  reading.reason = answer.reason;
  // A statusline that shows no figure is the newest word: the row's is older.
  if (typeof answer.percent === 'number' || answer.reason === 'not_reported') {
    reading.percent = answer.percent;
    reading.stale = !!answer.stale;
  }
  return reading;
}

// Redrawn only when the reading changes, so a poll never drops a tooltip.
export function renderHeaderRings() {
  const host = els.sessionRings;
  if (!host) return;
  const s = viewSession();
  host.hidden = !s;
  const reading = s && readingOf(s);
  const key = s ? s.session_id + JSON.stringify(reading) : '';
  if (host.dataset.reading === key) return;
  host.dataset.reading = key;
  if (s) host.replaceChildren(sessionRings(reading));
  else host.replaceChildren();
}

function dropPoll() {
  if (poll) poll.stop();
  poll = null;
}

async function readContext(sid) {
  let body = null;
  try {
    body = await jsonApi(sessionRoute(sid, '/context'));
  } catch (_) {
    body = null;
  }
  if (sid !== ringSid) return;   // the overlay moved on meanwhile
  // A failed request says nothing about the window: keep the figures shown.
  answer = body || Object.assign({ percent: null, load: null }, answer, { stale: true, reason: 'failed' });
  renderHeaderRings();
  // A session that is gone won't come back: stop asking until it is reopened.
  if (body && body.reason === 'session_not_found') dropPoll();
}

// Called whenever the answer to "which session, if any?" may have changed:
// open, mode switch, close.
export function syncContextRing() {
  const s = viewSession();
  const sid = s ? s.session_id : null;
  if (sid !== ringSid) {
    dropPoll();
    ringSid = sid;
    answer = null;
    if (sid) poll = startPoll(function () { return readContext(sid); }, CONTEXT_POLL_MS);
  }
  renderHeaderRings();
  if (poll) poll.kick();
}
