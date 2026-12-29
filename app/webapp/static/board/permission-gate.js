/* A permission prompt on one of the owner's own sessions as a card on its
 * Board row, with Allow once, Deny and Open session, so the prompt is
 * answered without opening the session.
 *
 * The server marks a Claude card stopped on a permission prompt `decision:
 * "permission"` (src/board/sessions.py), only for a session the owner started
 * or a channel session (src/board/owner_sessions.py): never the chief or its
 * lanes. A channel session's card is tagged as one, so it never passes for a
 * coding session. The card reads the prompt off the terminal (GET .../permission-prompt)
 * and shows its command exactly as the screen does, never reworded. Allow
 * once and Deny go through POST .../permission-answer, which reads the screen
 * again at send time and types nothing unless the same prompt is up and the
 * tapped option still carries its label. There is no "always allow".
 *
 * A sent answer is confirmed, not assumed: the card says so only once that
 * prompt has left the screen. A refused, broken or unconfirmed answer stays on
 * the card with its reason and Retry. A prompt the launcher can't read shows
 * as needing you, with Open session only. The card's states are the plan
 * card's declared type (board/plan-gate-state.js).
 */

import { sessionRoute } from '../api.js';
import { el } from '../widgets/dom-utils.js';
import { state } from '../state.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { agoFromSeconds } from '../shared/format.js';
import { terminalJsonApi, terminalTokenAtHand } from '../shell/webauthn.js';
import { renderBoard } from './board.js';
import { isChannelSession } from '../shared/session-kinds.js';
import { PlanGateState, readPermissionState } from './plan-gate-state.js';
import { gateStore, readGate, sendGate } from './gate-steps.js';

// How stale a read may get while the card is drawn (a hot poll on the server).
const READ_EVERY_MS = 10000;

const SENT_TEXT = {
  allow: 'Allowed once: waiting for the session to carry on…',
  deny: 'Denied: waiting for the session to take it…',
};
const CONFIRMED_TEXT = {
  allow: 'Allowed once: the prompt has left the screen.',
  deny: 'Denied: the prompt has left the screen.',
};

// session id -> { body, readAt, reading, phase, reason, at, node, sig }
const { gates, gate } = gateStore();

function current(card, g) {
  if (g.phase) return { state: g.phase, reason: g.reason };
  if (card.kind !== 'remote' && !g.body && !terminalTokenAtHand()) {
    return { state: PlanGateState.LOCKED, reason: 'Unlock with your passkey to read the prompt from the terminal.' };
  }
  return readPermissionState(card, g.body);
}

async function readPrompt(sid, unlock) {
  // Never raises the passkey prompt from a background read.
  if (!unlock && !terminalTokenAtHand()) return null;
  return terminalJsonApi(sessionRoute(sid, '/permission-prompt'));
}

function refresh(card, unlock) {
  const g = gate(card.session_id);
  if (g.reading || card.kind === 'remote') return;
  readGate(g, function () { return readPrompt(card.session_id, unlock); });
}

function due(card, g) {
  return card.kind !== 'remote' && !g.phase && !g.reading && Date.now() - g.readAt >= READ_EVERY_MS;
}

// ------------------------------------------------------------- sending

// The prompt that was answered gone from the screen (none up, or another
// one in its place) is the session taking the answer.
function promptLeft(body, sent) {
  if (!body || body.stale) return false;
  if (!body.showing) return body.reason === 'not_showing';
  return body.title !== sent.title || body.text !== sent.text;
}

function send(card, answer) {
  const sid = card.session_id;
  const g = gate(sid);
  const option = g.body && g.body[answer];
  if (!option) return;
  const sent = { title: g.body.title, text: g.body.text };
  sendGate({
    gates: gates, sid: sid, g: g, label: 'permission card ' + answer,
    post: function () {
      return terminalJsonApi(sessionRoute(sid, '/permission-answer'), {
        method: 'POST',
        body: { answer: answer, option: option.n, label: option.label, title: sent.title, text: sent.text },
      });
    },
    read: function () { return readPrompt(sid, false); },
    left: function (body) { return promptLeft(body, sent); },
    sentText: SENT_TEXT[answer],
    confirmedText: CONFIRMED_TEXT[answer],
    stillUpText: 'Not confirmed: the prompt is still waiting on the terminal.',
  });
}

function retry(card) {
  const g = gate(card.session_id);
  Object.assign(g, { phase: null, reason: '', body: null, readAt: 0 });
  refresh(card, true);
}

function openSession(card) {
  state.boardExpanded = card.session_id;
  renderBoard();
}

// ------------------------------------------------------------- drawing

// `opts`: { track, onClick, enabled, decision }. `decision` marks a button that
// answers the gate, which keeps its label on a row (design.md action-row).
function permissionButton(cls, text, opts) {
  const b = el('button', cls, text);
  b.type = 'button';
  b.dataset.track = opts.track;
  if (opts.decision) b.dataset.rowAction = 'decision';
  b.disabled = !opts.enabled;
  b.addEventListener('click', opts.onClick);
  return b;
}

function headEl(card, title) {
  const head = el('div', 'board-plan-gate-head');
  head.innerHTML = icon('lock');
  head.appendChild(el('strong', 'board-plan-gate-title', title + ' permission'));
  head.appendChild(el('span', 'board-permission-gate-tag', isChannelSession(card) ? 'Channel session' : 'Your session'));
  const age = agoFromSeconds(card.age_seconds);
  if (age) head.appendChild(el('span', 'board-plan-gate-meta', age));
  return head;
}

// The prompt as the terminal asks it: its title, its body word for word in
// a monospace block, and its question.
function promptEls(body) {
  if (!body || !body.showing) return [];
  const nodes = [el('p', 'board-permission-gate-kind', body.title ? body.title + ' · wants to run:' : 'wants to run:')];
  if (body.text) nodes.push(el('pre', 'board-permission-gate-text', body.text));
  if (body.question) nodes.push(el('p', 'board-permission-gate-question', body.question));
  return nodes;
}

function statusText(now) {
  if (now.state === PlanGateState.READING) return 'Reading the prompt from the terminal…';
  if (now.state === PlanGateState.SENDING) return 'Sending…';
  if (now.state === PlanGateState.READY) return 'Allow once answers “Yes”; nothing is allowed for later.';
  return now.reason;
}

function build(card, title, g, now) {
  const root = el('div', 'board-plan-gate board-permission-gate');
  root.dataset.surface = 'board.permission-gate';
  root.dataset.delivery = now.state;
  root.appendChild(headEl(card, title));
  promptEls(g.body).forEach(function (n) { root.appendChild(n); });
  const ready = now.state === PlanGateState.READY;
  const readable = !!(g.body && g.body.recognised);
  const actions = el('div', 'board-plan-gate-actions');
  actions.setAttribute('role', 'group');
  actions.setAttribute('aria-label', 'Answer the permission prompt');
  if (readable || card.kind === 'remote' || !g.body || !g.body.showing) {
    actions.appendChild(permissionButton('button-tint board-permission-gate-allow', 'Allow once', {
      track: 'board.permission-gate-allow', enabled: ready, decision: true,
      onClick: function () {
        send(card, 'allow');
      },
    }));
    actions.appendChild(permissionButton('button-ghost board-permission-gate-deny', 'Deny', {
      track: 'board.permission-gate-deny', enabled: ready, decision: true,
      onClick: function () {
        send(card, 'deny');
      },
    }));
  }
  actions.appendChild(permissionButton('button-ghost board-permission-gate-open', 'Open session', {
    track: 'board.permission-gate-open', enabled: true,
    onClick: function () {
      openSession(card);
    },
  }));
  root.appendChild(actions);
  const status = el('p', 'board-plan-gate-status', statusText(now));
  status.setAttribute('role', 'status');
  root.appendChild(status);
  if (now.state === PlanGateState.LOCKED) {
    root.appendChild(permissionButton('button-tint board-permission-gate-unlock', 'Show prompt', {
      track: 'board.permission-gate-unlock', enabled: true,
      onClick: function () {
        refresh(card, true);
      },
    }));
  }
  if (now.state === PlanGateState.UNCONFIRMED || now.state === PlanGateState.FAILED) {
    root.appendChild(permissionButton('button-tint board-permission-gate-retry', 'Retry', {
      track: 'board.permission-gate-retry', enabled: true,
      onClick: function () {
        retry(card);
      },
    }));
  }
  return root;
}

// --------------------------------------------------------------- render

// Whether a Board card carries a permission card now: stopped on a prompt,
// or an answer this device sent that is still in flight, refused or just
// confirmed. A refused answer stays until Retry or the prompt goes.
function wanted(card) {
  if (!card.session_id) return false;
  const g = gates.get(card.session_id);
  return card.decision === 'permission' || !!(g && g.phase);
}

// The permission card for a session row, or null. Rebuilt only when what it
// shows changes, so the Board's poll does not replace a button under a finger.
// Placed under the row by board/plan-gate.js's placePlanGate.
export function permissionGateEl(card, title) {
  if (!wanted(card)) return null;
  const g = gate(card.session_id);
  if (card.decision !== 'permission' &&
      (g.phase === PlanGateState.FAILED || g.phase === PlanGateState.UNCONFIRMED)) {
    // The prompt left the screen: a refusal or doubt about it no longer applies.
    gates.delete(card.session_id);
    return null;
  }
  if (due(card, g)) refresh(card, false);
  const now = current(card, g);
  const sig = JSON.stringify([now, g.body, title, agoFromSeconds(card.age_seconds), card.kind]);
  if (g.node && g.sig === sig) return g.node;
  g.node = build(card, title, g, now);
  g.sig = sig;
  return g.node;
}

// Called by every renderBoard() with the cards it drew: a session gone from
// the Board drops its card's state, unless an answer is still in flight.
export function prunePermissionGates(cards) {
  const live = new Set(cards.map(function (c) { return c.session_id; }).filter(Boolean));
  Array.from(gates.keys()).forEach(function (sid) {
    const g = gates.get(sid);
    if (!live.has(sid) && !(g.phase === PlanGateState.SENDING || g.phase === PlanGateState.SENT)) {
      gates.delete(sid);
    }
  });
}
