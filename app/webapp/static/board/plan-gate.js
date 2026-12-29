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
 * a token is at hand; otherwise the card's open button unlocks first.
 * A sent answer is confirmed, not assumed: the card says the lane took it
 * only once the picker has left the screen, and a send that the screen does
 * not confirm in time stays on the card as unconfirmed, with Retry.
 * Where a card stands is one declared type, board/plan-gate-state.js.
 */

import { sessionRoute } from '../api.js';
import { el } from '../widgets/dom-utils.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { openTextPreview } from '../widgets/lightbox.js';
import { agoFromSeconds, plural } from '../shared/format.js';
import { terminalJsonApi, terminalTokenAtHand } from '../shell/webauthn.js';
import { renderBoard } from './board.js';
import { PlanGateState, answerOptions, readState } from './plan-gate-state.js';
import { gateIconButton, gateStore, readGate, sendGate } from './gate-steps.js';
import { planSteps } from './plan-steps.js';
import { openPlanRefineSheet } from './plan-refine-sheet.js';

// Steps shown on the card before "+ n more steps".
const STEPS_SHOWN = 3;
// How stale a read may get while the card is drawn: the route is a hot poll
// on the server, so a read is cheap, and the Board poll draws the card anyway.
const READ_EVERY_MS = 10000;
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

// session id -> { body, readAt, reading, phase, reason, at, node, sig }
const { gates, gate } = gateStore();
// The labels the card needs when drawn from a timer.
const titles = new Map();

// A send phase outranks what the last read said.
function current(card, g) {
  if (g.phase) return { state: g.phase, reason: g.reason };
  if (card.kind !== 'remote' && !g.body && !terminalTokenAtHand()) {
    return { state: PlanGateState.LOCKED, reason: 'Locked: open it above with your passkey to read the plan.' };
  }
  return readState(card, g.body);
}

async function readPicker(sid, unlock) {
  // Never raises the passkey prompt from a background read.
  if (!unlock && !terminalTokenAtHand()) return null;
  return terminalJsonApi(sessionRoute(sid, '/plan-picker'));
}

function refresh(card, unlock) {
  const g = gate(card.session_id);
  if (g.reading || card.kind === 'remote') return;
  readGate(g, function () { return readPicker(card.session_id, unlock); });
}

function due(card, g) {
  return card.kind !== 'remote' && !g.phase && !g.reading && Date.now() - g.readAt >= READ_EVERY_MS;
}

// ------------------------------------------------------------- sending

function send(card, option, feedback, answer) {
  const sid = card.session_id;
  sendGate({
    gates: gates, sid: sid, g: gate(sid), label: 'plan card ' + answer,
    post: function () {
      return terminalJsonApi(sessionRoute(sid, '/plan-answer'), {
        method: 'POST', body: { option: option.n, label: option.label, feedback: feedback },
      });
    },
    read: function () { return readPicker(sid, false); },
    // The picker gone from the screen is the lane taking the answer.
    left: function (body) { return !!body && !body.showing && body.reason === 'not_showing' && !body.stale; },
    sentText: SENT_TEXT[answer],
    confirmedText: CONFIRMED_TEXT[answer],
    stillUpText: 'Not confirmed: the plan is still waiting on the terminal.',
  });
}

function retry(card) {
  const g = gate(card.session_id);
  Object.assign(g, { phase: null, reason: '', body: null, readAt: 0 });
  refresh(card, true);
}

// ------------------------------------------------------------- drawing

// `opts`: { track, onClick, enabled, decision }. `decision` marks a button that
// answers the gate, which keeps its label on a row (design.md action-row).
function gateButton(cls, text, opts) {
  const b = el('button', cls, text);
  b.type = 'button';
  b.dataset.track = opts.track;
  if (opts.decision) b.dataset.rowAction = 'decision';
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
  if (steps.length > STEPS_SHOWN) {
    nodes.push(el('span', 'board-plan-gate-more', '+ ' + plural(steps.length - STEPS_SHOWN, 'more step', 'more steps')));
  }
  return nodes;
}

// The head's verbs: open the whole plan (unlocking it first while there is no
// token at hand), and Retry after a send that was refused or not confirmed.
function headVerbs(card, g, now) {
  const verbs = [];
  const body = g.body;
  if (body && body.plan) {
    verbs.push(gateIconButton({
      glyph: 'external-link', name: 'Open the whole plan', cls: 'board-plan-gate-read', track: 'board.plan-gate-read',
      onClick: function (btn) {
        readInFull(body.plan, body.plan_source, btn);
      },
    }));
  } else if (now.state === PlanGateState.LOCKED) {
    verbs.push(gateIconButton({
      glyph: 'external-link', name: 'Open the plan, unlocking with your passkey',
      cls: 'board-plan-gate-unlock', track: 'board.plan-gate-unlock',
      onClick: function () {
        refresh(card, true);
      },
    }));
  }
  if (now.state === PlanGateState.UNCONFIRMED || now.state === PlanGateState.FAILED) {
    verbs.push(gateIconButton({
      glyph: 'refresh-cw', name: 'Retry', cls: 'board-plan-gate-retry', track: 'board.plan-gate-retry',
      onClick: function () {
        retry(card);
      },
    }));
  }
  return verbs;
}

function build(card, g, now) {
  const root = el('div', 'board-plan-gate');
  root.dataset.surface = 'board.plan-gate';
  root.dataset.delivery = now.state;
  const head = headEl(card);
  headVerbs(card, g, now).forEach(function (b) { head.appendChild(b); });
  root.appendChild(head);
  stepsEls(g.body).forEach(function (n) { root.appendChild(n); });
  const ready = now.state === PlanGateState.READY;
  const opts = answerOptions(g.body);
  const actions = el('div', 'board-plan-gate-actions');
  actions.setAttribute('role', 'group');
  actions.setAttribute('aria-label', 'Answer the plan');
  actions.appendChild(gateButton('button-tint board-plan-gate-approve', 'Approve', {
    track: 'board.plan-gate-approve', enabled: ready && !!opts.approve, decision: true,
    onClick: function () {
      send(card, opts.approve, null, 'approve');
    },
  }));
  actions.appendChild(gateButton('button-ghost board-plan-gate-refine', 'Refine…', {
    track: 'board.plan-gate-refine', enabled: ready && !!opts.feedback, decision: true,
    onClick: function () {
      openPlanRefineSheet(titles.get(card.session_id) || 'this lane', card.session_id, function (text) {
        send(card, opts.feedback, text, 'refine');
      });
    },
  }));
  actions.appendChild(gateButton('button-ghost board-plan-gate-stop', 'Stop', {
    track: 'board.plan-gate-stop', enabled: ready && !!opts.feedback, decision: true,
    onClick: function () {
      send(card, opts.feedback, STOP_NOTE, 'stop');
    },
  }));
  root.appendChild(actions);
  const status = el('p', 'board-plan-gate-status', statusText(now, opts));
  status.setAttribute('role', 'status');
  root.appendChild(status);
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
