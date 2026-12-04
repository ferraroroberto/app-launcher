/* A lane's waiting plan as a card on its Board row, with Approve, Refine…
 * and Stop, so a plan gate is answered without opening the session.
 *
 * The server marks a Claude card waiting on the plan picker `decision:
 * "plan"` (src/board/sessions.py). The card then reads the picker off the
 * terminal through the Chat pane's own route (GET .../plan-picker) and answers
 * through its other one (POST .../plan-answer), which reads the screen again
 * at send time and types nothing when the tapped option no longer carries the
 * tapped label. Approve sends the picker's first "Yes"; Refine… and Stop both
 * go through its "Tell Claude what to change" field, Stop with a fixed note.
 *
 * The read is terminal-grade (passkey-gated), so it runs on its own only when
 * a token is at hand; otherwise the card offers Show plan, which unlocks.
 * A sent answer is confirmed, not assumed: the card says the lane took it
 * only once the picker has left the screen, and a send that the screen does
 * not confirm in time stays on the card as unconfirmed, with Retry.
 * Where a card stands is one declared type, board/plan-gate-state.js.
 */

import { AuthRequiredError, sessionRoute } from '../api.js';
import { el } from '../dom-utils.js';
import { icon } from '../_vendored/icons/icons.js';
import { openTextPreview } from '../lightbox.js';
import { agoFromSeconds, plural } from '../shared/format.js';
import { terminalJsonApi, terminalTokenAtHand } from '../webauthn.js';
import { renderBoard } from '../board.js';
import { PlanGateState, answerOptions, readState } from './plan-gate-state.js';
import { planSteps } from './plan-steps.js';
import { openPlanRefineSheet } from './plan-refine-sheet.js';

// Steps shown on the card before "+ n more steps".
const STEPS_SHOWN = 3;
// How stale a read may get while the card is drawn: the route is a hot poll
// on the server, so a read is cheap, and the Board poll draws the card anyway.
const READ_EVERY_MS = 10000;
// After a send, how often the screen is read for the picker leaving it, and
// for how long before the send counts as unconfirmed.
const CONFIRM_POLL_MS = 2000;
const CONFIRM_WAIT_MS = 20000;
// How long "Approved, lane building" stays on this device after the
// confirmation, once the Board no longer lists the lane as waiting.
const CONFIRMED_SHOW_MS = 8000;

const STOP_NOTE = 'Do not proceed with this plan. Stop here, change nothing, and wait for further instructions.';

const SENT_TEXT = {
  approve: 'Approved: waiting for the lane to pick it up…',
  refine: 'Sent back: waiting for the lane to pick it up…',
  stop: 'Stop sent: waiting for the lane to pick it up…',
};
const CONFIRMED_TEXT = {
  approve: 'Approved, lane building.',
  refine: 'Sent back, lane revising the plan.',
  stop: 'Stopped: the lane was told not to proceed.',
};

// session id -> { body, readAt, reading, phase, reason, answer, at, node, sig }
const gates = new Map();
// The labels the card needs when drawn from a timer.
const titles = new Map();

function gate(sid) {
  let g = gates.get(sid);
  if (!g) {
    g = { body: null, readAt: 0, reading: false, phase: null, reason: '', answer: '', at: 0, node: null, sig: '' };
    gates.set(sid, g);
  }
  return g;
}

// A send phase outranks what the last read said.
function current(card, g) {
  if (g.phase) return { state: g.phase, reason: g.reason };
  if (card.kind !== 'remote' && !g.body && !terminalTokenAtHand()) {
    return { state: PlanGateState.LOCKED, reason: 'Unlock with your passkey to read the plan from the terminal.' };
  }
  return readState(card, g.body);
}

async function readPicker(sid, unlock) {
  // Never raises the passkey prompt from a background read.
  if (!unlock && !terminalTokenAtHand()) return null;
  return terminalJsonApi(sessionRoute(sid, '/plan-picker'));
}

async function refresh(card, unlock) {
  const g = gate(card.session_id);
  if (g.reading || card.kind === 'remote') return;
  g.reading = true;
  try {
    const body = await readPicker(card.session_id, unlock);
    if (body) [g.body, g.readAt] = [body, Date.now()];
  } catch (exc) {
    // A failed read confirms nothing, so nothing is offered: the card says why.
    g.body = { showing: false, reason: exc instanceof AuthRequiredError ? 'signed_out' : 'read_failed' };
    g.readAt = Date.now();
  }
  g.reading = false;
  renderBoard();
}

function due(card, g) {
  return card.kind !== 'remote' && !g.phase && !g.reading && Date.now() - g.readAt >= READ_EVERY_MS;
}

// ------------------------------------------------------------- sending

async function send(card, option, feedback, answer) {
  const sid = card.session_id;
  const g = gate(sid);
  Object.assign(g, { phase: PlanGateState.SENDING, reason: '', answer: answer, at: Date.now() });
  renderBoard();
  try {
    await terminalJsonApi(sessionRoute(sid, '/plan-answer'), {
      method: 'POST', body: { option: option.n, label: option.label, feedback: feedback },
    });
  } catch (exc) {
    // Nothing is assumed sent: the reason stays on the card until Retry.
    console.info('ℹ️ plan card', sid.slice(0, 8), 'answer refused:', exc && exc.message);
    Object.assign(g, {
      phase: PlanGateState.FAILED,
      reason: (exc && exc.message && !(exc instanceof AuthRequiredError)) ? exc.message : 'Answer not sent.',
    });
    renderBoard();
    return;
  }
  Object.assign(g, { phase: PlanGateState.SENT, reason: SENT_TEXT[answer], at: Date.now() });
  renderBoard();
  window.setTimeout(function () { awaitPickup(sid, g); }, CONFIRM_POLL_MS);
}

// The picker gone from the screen is the lane taking the answer.
async function awaitPickup(sid, g) {
  if (gates.get(sid) !== g || g.phase !== PlanGateState.SENT) return;
  let body = null;
  try {
    body = await readPicker(sid, false);
  } catch (exc) {
    body = null;
  }
  if (gates.get(sid) !== g || g.phase !== PlanGateState.SENT) return;
  if (body && !body.showing && body.reason === 'not_showing' && !body.stale) {
    Object.assign(g, { phase: PlanGateState.CONFIRMED, reason: CONFIRMED_TEXT[g.answer], at: Date.now() });
    console.info('ℹ️ plan card', sid.slice(0, 8), g.answer, 'confirmed: picker left the screen');
    renderBoard();
    window.setTimeout(function () {
      if (gates.get(sid) === g) gates.delete(sid);
      renderBoard();
    }, CONFIRMED_SHOW_MS);
    return;
  }
  if (Date.now() - g.at >= CONFIRM_WAIT_MS) {
    Object.assign(g, {
      phase: PlanGateState.UNCONFIRMED,
      reason: body && body.showing
        ? 'Not confirmed: the plan is still waiting on the terminal.'
        : 'Not confirmed: the terminal could not be read to check.',
    });
    console.info('ℹ️ plan card', sid.slice(0, 8), g.answer, 'unconfirmed after', CONFIRM_WAIT_MS, 'ms');
    renderBoard();
    return;
  }
  window.setTimeout(function () { awaitPickup(sid, g); }, CONFIRM_POLL_MS);
}

function retry(card) {
  const g = gate(card.session_id);
  Object.assign(g, { phase: null, reason: '', body: null, readAt: 0 });
  refresh(card, true);
}

// ------------------------------------------------------------- drawing

// `opts`: { track, onClick, enabled }.
function gateButton(cls, text, opts) {
  const b = el('button', cls, text);
  b.type = 'button';
  b.dataset.track = opts.track;
  b.disabled = !opts.enabled;
  b.addEventListener('click', opts.onClick);
  return b;
}

function readInFull(plan, source, btn) {
  const text = source === 'file' ? plan : '```text\n' + plan + '\n```';
  openTextPreview('plan.md', text, 'markdown', btn);
}

function headEl(card) {
  const head = el('div', 'board-plan-gate-head');
  head.innerHTML = icon('file-text');
  head.appendChild(el('strong', 'board-plan-gate-title', 'Plan ready'));
  const bits = [card.model || '', agoFromSeconds(card.age_seconds)].filter(Boolean);
  if (bits.length) head.appendChild(el('span', 'board-plan-gate-meta', bits.join(' · ')));
  return head;
}

function stepsEls(body) {
  const nodes = [];
  const plan = body && body.plan;
  if (!plan) return nodes;
  const steps = planSteps(plan);
  if (steps.length) {
    const list = el('ol', 'board-plan-gate-steps');
    steps.slice(0, STEPS_SHOWN).forEach(function (s) { list.appendChild(el('li', '', s)); });
    nodes.push(list);
  }
  const foot = el('div', 'board-plan-gate-foot');
  if (steps.length > STEPS_SHOWN) {
    foot.appendChild(el('span', 'board-plan-gate-more', '+ ' + plural(steps.length - STEPS_SHOWN, 'more step', 'more steps')));
  }
  const read = gateButton('button-ghost board-plan-gate-read', 'Read in full', {
    track: 'board.plan-gate-read', enabled: true,
    onClick: function () {
      readInFull(plan, body.plan_source, read);
    },
  });
  foot.appendChild(read);
  nodes.push(foot);
  return nodes;
}

function build(card, g, now) {
  const root = el('div', 'board-plan-gate');
  root.dataset.surface = 'board.plan-gate';
  root.dataset.state = now.state;
  root.appendChild(headEl(card));
  stepsEls(g.body).forEach(function (n) { root.appendChild(n); });
  const ready = now.state === PlanGateState.READY;
  const opts = answerOptions(g.body);
  const actions = el('div', 'board-plan-gate-actions');
  actions.setAttribute('role', 'group');
  actions.setAttribute('aria-label', 'Answer the plan');
  actions.appendChild(gateButton('button-primary board-plan-gate-approve', 'Approve', {
    track: 'board.plan-gate-approve', enabled: ready && !!opts.approve,
    onClick: function () {
      send(card, opts.approve, null, 'approve');
    },
  }));
  actions.appendChild(gateButton('button-surface board-plan-gate-refine', 'Refine…', {
    track: 'board.plan-gate-refine', enabled: ready && !!opts.feedback,
    onClick: function () {
      openPlanRefineSheet(titles.get(card.session_id) || 'this lane', function (text) {
        send(card, opts.feedback, text, 'refine');
      });
    },
  }));
  actions.appendChild(gateButton('button-surface board-plan-gate-stop', 'Stop', {
    track: 'board.plan-gate-stop', enabled: ready && !!opts.feedback,
    onClick: function () {
      send(card, opts.feedback, STOP_NOTE, 'stop');
    },
  }));
  root.appendChild(actions);
  const status = el('p', 'board-plan-gate-status', statusText(now, opts));
  status.setAttribute('role', 'status');
  root.appendChild(status);
  if (now.state === PlanGateState.LOCKED) {
    root.appendChild(gateButton('button-tint board-plan-gate-unlock', 'Show plan', {
      track: 'board.plan-gate-unlock', enabled: true,
      onClick: function () {
        refresh(card, true);
      },
    }));
  }
  if (now.state === PlanGateState.UNCONFIRMED || now.state === PlanGateState.FAILED) {
    root.appendChild(gateButton('button-tint board-plan-gate-retry', 'Retry', {
      track: 'board.plan-gate-retry', enabled: true,
      onClick: function () {
        retry(card);
      },
    }));
  }
  return root;
}

function statusText(now, opts) {
  if (now.state === PlanGateState.READING) return 'Reading the plan from the terminal…';
  if (now.state === PlanGateState.SENDING) return 'Sending…';
  if (now.state === PlanGateState.READY) {
    if (!opts.approve || !opts.feedback) return 'The terminal shows no matching option: answer it there.';
    return 'Approve answers “' + opts.approve.label + '”.';
  }
  return now.reason;
}

// --------------------------------------------------------------- render

// Whether a Board card carries a plan card now: waiting on the plan picker,
// or an answer this device sent that is still in flight or just confirmed.
function wanted(card) {
  if (!card.session_id) return false;
  const g = gates.get(card.session_id);
  return card.decision === 'plan' || !!(g && g.phase && g.phase !== PlanGateState.FAILED);
}

// The plan card for a session row, or null. Rebuilt only when what it shows
// changes, so the Board's poll does not replace a button under a finger.
export function planGateEl(card, title) {
  if (!wanted(card)) return null;
  titles.set(card.session_id, title);
  const g = gate(card.session_id);
  if (due(card, g)) refresh(card, false);
  const now = current(card, g);
  const sig = JSON.stringify([now, g.body, card.model, agoFromSeconds(card.age_seconds), card.kind]);
  if (g.node && g.sig === sig) return g.node;
  g.node = build(card, g, now);
  g.sig = sig;
  return g.node;
}

// Puts `plan` (or none) on its own line under a session row, ahead of an open
// drawer, and hands the row back.
export function placePlanGate(li, plan) {
  li.querySelectorAll(':scope > .board-plan-gate').forEach(function (old) {
    if (old !== plan) old.remove();
  });
  if (!plan) return li;
  const drawer = li.querySelector(':scope > .board-drawer');
  if (drawer ? plan.nextSibling !== drawer : li.lastChild !== plan) li.insertBefore(plan, drawer);
  return li;
}

// Called by every renderBoard() with the cards it drew: a session gone from
// the Board drops its card's state, unless an answer is still in flight.
export function prunePlanGates(cards) {
  const live = new Set(cards.map(function (c) { return c.session_id; }).filter(Boolean));
  Array.from(gates.keys()).forEach(function (sid) {
    const g = gates.get(sid);
    if (!live.has(sid) && !(g.phase === PlanGateState.SENDING || g.phase === PlanGateState.SENT)) {
      gates.delete(sid);
      titles.delete(sid);
    }
  });
}
