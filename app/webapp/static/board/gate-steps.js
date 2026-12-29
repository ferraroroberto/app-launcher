/* The steps a Board answer card takes against a live terminal, shared by the
 * plan card (board/plan-gate.js) and the permission card
 * (board/permission-gate.js): read the screen, send an answer, then wait for
 * what was answered to leave the screen before saying it landed.
 *
 * A card keeps its own per-session record `g` ({ body, readAt, reading,
 * phase, reason, at }); these steps move it through the declared states
 * (board/plan-gate-state.js) and redraw the Board after each move.
 */

import { AuthRequiredError } from '../api.js';
import { renderBoard } from './board.js';
import { PlanGateState } from './plan-gate-state.js';
import { el } from '../widgets/dom-utils.js';
import { icon } from '../_vendored/shell/icons/icons.js';

// After a send, how often the screen is read for the answered thing leaving
// it, and for how long before the send counts as unconfirmed.
const CONFIRM_POLL_MS = 2000;
const CONFIRM_WAIT_MS = 20000;
// How long the confirmation stays on this device once the Board drops the card.
const CONFIRMED_SHOW_MS = 8000;

// One read of the screen into `g`. A failed read confirms nothing, so the
// card shows why instead of offering anything.
export async function readGate(g, read) {
  g.reading = true;
  try {
    const body = await read();
    if (body) [g.body, g.readAt] = [body, Date.now()];
  } catch (exc) {
    g.body = { showing: false, reason: exc instanceof AuthRequiredError ? 'signed_out' : 'read_failed' };
    g.readAt = Date.now();
  }
  g.reading = false;
  renderBoard();
}

// `opts`: { gates, sid, g, label (for the console), post (the send), read
// (a quiet screen read), left (body -> the answered thing is gone),
// sentText, confirmedText, stillUpText }. Nothing is assumed sent: a refused
// or broken send stays on the card as FAILED with its reason.
export async function sendGate(opts) {
  const g = opts.g;
  Object.assign(g, { phase: PlanGateState.SENDING, reason: '', at: Date.now() });
  renderBoard();
  try {
    await opts.post();
  } catch (exc) {
    console.info('ℹ️', opts.label, opts.sid.slice(0, 8), 'refused:', exc && exc.message);
    Object.assign(g, {
      phase: PlanGateState.FAILED,
      reason: (exc && exc.message && !(exc instanceof AuthRequiredError)) ? exc.message : 'Answer not sent.',
    });
    renderBoard();
    return;
  }
  Object.assign(g, { phase: PlanGateState.SENT, reason: opts.sentText, at: Date.now() });
  renderBoard();
  window.setTimeout(function () { awaitPickup(opts); }, CONFIRM_POLL_MS);
}

async function awaitPickup(opts) {
  const g = opts.g;
  const sid = opts.sid;
  if (opts.gates.get(sid) !== g || g.phase !== PlanGateState.SENT) return;
  let body = null;
  try {
    body = await opts.read();
  } catch (exc) {
    body = null;
  }
  if (opts.gates.get(sid) !== g || g.phase !== PlanGateState.SENT) return;
  if (opts.left(body)) {
    Object.assign(g, { phase: PlanGateState.CONFIRMED, reason: opts.confirmedText, at: Date.now() });
    console.info('ℹ️', opts.label, sid.slice(0, 8), 'confirmed: it left the screen');
    renderBoard();
    window.setTimeout(function () {
      if (opts.gates.get(sid) === g) opts.gates.delete(sid);
      renderBoard();
    }, CONFIRMED_SHOW_MS);
    return;
  }
  if (Date.now() - g.at >= CONFIRM_WAIT_MS) {
    Object.assign(g, {
      phase: PlanGateState.UNCONFIRMED,
      reason: body && body.showing ? opts.stillUpText : 'Not confirmed: the terminal could not be read to check.',
    });
    console.info('ℹ️', opts.label, sid.slice(0, 8), 'unconfirmed after', CONFIRM_WAIT_MS, 'ms');
    renderBoard();
    return;
  }
  window.setTimeout(function () { awaitPickup(opts); }, CONFIRM_POLL_MS);
}

// A card's per-session records: the map, and the record for one session,
// made on first use.
export function gateStore() {
  const gates = new Map();
  function gate(sid) {
    let g = gates.get(sid);
    if (!g) {
      g = { body: null, readAt: 0, reading: false, phase: null, reason: '', at: 0, node: null, sig: '' };
      gates.set(sid, g);
    }
    return g;
  }
  return { gates: gates, gate: gate };
}

// A card verb that answers nothing (open, retry): an unpainted icon button in
// the card's head, named by `name` (design.md action-row).
// `opts`: { glyph, name, cls, track, onClick }.
export function gateIconButton(opts) {
  const b = el('button', 'icon-button board-gate-verb ' + opts.cls);
  b.type = 'button';
  b.dataset.track = opts.track;
  b.innerHTML = icon(opts.glyph);
  b.title = opts.name;
  b.setAttribute('aria-label', opts.name);
  b.addEventListener('click', function () { opts.onClick(b); });
  return b;
}
