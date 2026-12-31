/* Context ring in the session overlay's bar.
 *
 * How full the open session's context window is, as a ring whose border
 * fills with the percentage, with the number beside it, just before the
 * Terminal ⇄ Chat toggle. A tap toasts the same in words. The value is the
 * one the agent itself reports, read off the session's terminal (GET
 * /api/claude-code/sessions/{sid}/context): the fleet statusline's `NN%c`
 * for Claude Code, the prompt divider's `ctx NN%` for Antigravity.
 *
 * Every Claude and Antigravity session has the ring, always: a missing one
 * says nothing.
 * An unknown value is an empty muted ring labelled "–" (never 0%), with the
 * reason in its title; a figure that can't be re-read right now stays, marked
 * stale. A detached session has no screen to read, and the answer says so.
 *
 * The same read carries the session's CPU and memory (`load`), which the
 * toast adds after the context figure; a desktop shows that toast on hover.
 * The CPU reading also shows as a plain percentage after the ring, on every
 * session: the element a Sessions row draws (lane-load.js).
 *
 * Polled on its own route, never the transcript, so a window sitting on
 * Terminal still fetches no chat: once on open and on every mode
 * switch (session-overlay.js calls syncContextRing), then every
 * CONTEXT_POLL_MS while the overlay is open and the page is visible.
 */

import { els, state } from '../state.js';
import { isDesktopClient, jsonApi, sessionRoute, toast } from '../api.js';
import { loadToastText, renderHeaderShare } from './lane-load.js';
import { contextTier } from '../shared/format.js';
import { bindLongPressHint } from '../widgets/long-press-hint.js';
import { startPoll } from '../_vendored/data/poll/poll.js';

const CONTEXT_POLL_MS = 10000;
// Matches the <circle r="9"> in index.html. The dash length is computed
// rather than set through pathLength, which older iOS WebKit ignores for
// stroke-dasharray.
const RING_RADIUS = 9;
const RING_LENGTH = 2 * Math.PI * RING_RADIUS;

// Why there is no figure, by the server's reason (plus the states only this
// side knows).
const UNKNOWN_WHY = {
  not_reported: 'not reported yet (new session or just compacted)',
  not_showing: 'no statusline on screen',
  no_indicator: 'agy does not report context use in this session (started before the launcher turned its indicator on)',
  detached: 'a detached session has no screen to read',
  no_screen: 'the terminal screen can’t be read',
  session_not_found: 'the session is no longer running',
  session_host_unreachable: 'the session host isn’t answering',
  loading: 'not read yet',
  failed: 'the launcher didn’t answer',
};

// The session being read, and the poll that reads it. The id also
// keeps a number read for one session from showing over another.
let ringSid = null;
let poll = null;

// The open session as the list knows it (kind / agent), falling back to the
// object the overlay was opened with — the same resolution as the ⋮ menu.
function viewSession() {
  const v = state.sessionView;
  if (!v) return null;
  const sid = v.session.session_id;
  return (state.sessions || []).find(function (x) { return x.session_id === sid; }) || v.session;
}

// The agents that paint a context percentage the server can read.
const RING_AGENTS = ['claude', 'antigravity'];

function ringAllowed(s) {
  return !!s && RING_AGENTS.includes(String(s.agent || 'claude').toLowerCase());
}

function render(percent, stale, reason, load) {
  const btn = els.contextRing;
  if (!btn) return;
  const known = typeof percent === 'number' && isFinite(percent);
  const filled = known ? Math.max(0, Math.min(100, percent)) : 0;
  const dash = (RING_LENGTH * filled / 100).toFixed(2);
  btn.querySelector('.context-ring-fill')
    .setAttribute('stroke-dasharray', dash + ' ' + RING_LENGTH.toFixed(2));
  const tier = known ? contextTier(percent) : 'unknown';
  btn.dataset.tier = ['warn', 'danger', 'unknown'].includes(tier) ? tier : 'normal';
  if (known) btn.dataset.percent = String(percent);
  else delete btn.dataset.percent;
  btn.dataset.stale = String(known && !!stale);
  btn.querySelector('.context-ring-label').textContent = known ? percent + '%' : '–';
  const label = known
    ? 'Context window ' + percent + '% used' + (stale ? ' (last reported)' : '')
    : 'Context window unknown: ' + (UNKNOWN_WHY[reason] || UNKNOWN_WHY.not_showing);
  btn.dataset.hint = label + ', ' + loadToastText(load);
  if (isDesktopClient()) btn.removeAttribute('title');
  else btn.title = btn.dataset.hint;
  btn.setAttribute('aria-label', load ? btn.dataset.hint : label);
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
  if (body) {
    render(body.percent, body.stale, body.reason, body.load);
    renderHeaderShare(els.laneHeaderShare, viewSession(), body.load);
  } else {
    // A failed request says nothing about the window: keep the figure shown.
    const shown = els.contextRing.dataset.percent;
    render(shown == null ? null : Number(shown), true, 'failed');
  }
  // A session that is gone won't come back: stop asking until it is reopened.
  if (body && body.reason === 'session_not_found') dropPoll();
}

// Called whenever the answer to "which session, if any?" may have changed:
// open, mode switch, close. Every session is read for its CPU figure; only the
// ring agents show the ring.
export function syncContextRing() {
  const s = viewSession();
  const sid = s ? s.session_id : null;
  if (sid !== ringSid) {
    dropPoll();
    ringSid = sid;
    if (els.contextRing) els.contextRing.hidden = !ringAllowed(s);
    // The row's own reading until the first answer lands.
    renderHeaderShare(els.laneHeaderShare, s, s && s.load);
    if (sid) {
      render(null, false, s.kind === 'remote' ? 'detached' : 'loading', s.load);
      poll = startPoll(function () { return readContext(sid); }, CONTEXT_POLL_MS);
    }
  }
  if (poll) poll.kick();
}

export function wireContextRing() {
  if (!els.contextRing) return;
  bindLongPressHint(els.contextRing);
  const show = function () { toast(els.contextRing.dataset.hint); };
  els.contextRing.addEventListener('click', show);
  els.contextRing.addEventListener('mouseenter', function () {
    if (isDesktopClient()) show();
  });
}
