/* Where a Board plan card stands (board/plan-gate.js), as one declared type;
 * a permission card (board/permission-gate.js) moves through the same states.
 *
 * READING: no read of the terminal yet. LOCKED: the read needs a passkey
 * unlock first. BLOCKED: the card can't answer (detached, unreadable screen,
 * no picker on it, the terminal mid-answer, no matching option), with the
 * reason. READY: the screen shows the picker and a tap may send. SENDING: the
 * answer is on its way. SENT: the keys went in and the card waits for the lane
 * to pick it up. CONFIRMED: the picker left the screen, so the lane took it.
 * UNCONFIRMED: the picker is still up past the wait, so the send is not
 * shown to have landed. FAILED: the send was refused or broke, with why.
 *
 * readState() is the one rule turning a plan-picker read into a state; the
 * send states are set by the card as the answer goes. Pure, so
 * tests/js/board/plan_gate_state.test.mjs pins it under plain Node.
 */

export const PlanGateState = Object.freeze({
  READING: 'reading',
  LOCKED: 'locked',
  BLOCKED: 'blocked',
  READY: 'ready',
  SENDING: 'sending',
  SENT: 'sent',
  CONFIRMED: 'confirmed',
  UNCONFIRMED: 'unconfirmed',
  FAILED: 'failed',
});

// The plan-picker route's reasons, worded for the card.
const REASONS = {
  detached: 'Detached session: answer the plan in the PC console.',
  no_screen: 'The terminal screen can’t be read, so nothing can be sent from here.',
  session_not_found: 'This session is no longer running.',
  session_host_unreachable: 'The session host is unreachable: try again in a moment.',
  unsupported_agent: 'Only a Claude session’s plan can be answered here.',
  not_showing: 'The plan picker isn’t on the terminal screen, so nothing can be sent from here.',
  // The card's own, for a read that did not answer.
  signed_out: 'Signed out: sign in to read the plan.',
  read_failed: 'The plan could not be read from the terminal: it is read again shortly.',
};

// `card`: the Board card. `body`: the plan-picker answer, or null with no
// read yet. Returns { state, reason }.
export function readState(card, body) {
  if (card.kind === 'remote') return { state: PlanGateState.BLOCKED, reason: REASONS.detached };
  if (!body) return { state: PlanGateState.READING, reason: '' };
  if (!body.showing) {
    return {
      state: PlanGateState.BLOCKED,
      reason: REASONS[body.reason] || 'The plan picker can’t be read from here, so nothing can be sent.',
    };
  }
  if (!body.answerable) {
    return { state: PlanGateState.BLOCKED, reason: 'The terminal is in the middle of an answer: finish it there.' };
  }
  return { state: PlanGateState.READY, reason: '' };
}

// The picker's options the card's buttons send: the first "Yes" for Approve,
// the feedback field for Refine and Stop. Either may be missing.
export function answerOptions(body) {
  const options = (body && body.options) || [];
  return {
    approve: options.find(function (o) { return o.kind === 'approve'; }) || null,
    feedback: options.find(function (o) { return o.kind === 'feedback'; }) || null,
  };
}

// The permission-prompt route's reasons, worded for the permission card
// (board/permission-gate.js), which moves through the same states.
const PERMISSION_REASONS = {
  detached: 'Detached session: its screen can’t be read, so answer it in the PC console.',
  no_screen: 'The terminal screen can’t be read, so nothing can be sent from here.',
  session_not_found: 'This session is no longer running.',
  session_host_unreachable: 'The session host is unreachable: try again in a moment.',
  unsupported_agent: 'Only a Claude session’s prompt can be answered here.',
  not_showing: 'The prompt isn’t on the terminal screen, so nothing can be sent from here.',
  not_owner: 'Only your own sessions’ prompts are answered here.',
  signed_out: 'Signed out: sign in to read the prompt.',
  read_failed: 'The prompt could not be read from the terminal: it is read again shortly.',
};

// `card`: the Board card. `body`: the permission-prompt answer, or null with
// no read yet. A prompt the launcher can't read is BLOCKED: it needs you in
// the session, and nothing is guessed. Returns { state, reason }.
export function readPermissionState(card, body) {
  if (card.kind === 'remote') return { state: PlanGateState.BLOCKED, reason: PERMISSION_REASONS.detached };
  if (!body) return { state: PlanGateState.READING, reason: '' };
  if (!body.showing) {
    return {
      state: PlanGateState.BLOCKED,
      reason: body.detail || PERMISSION_REASONS[body.reason] ||
        'The prompt can’t be read from here, so nothing can be sent.',
    };
  }
  if (!body.recognised || !body.allow || !body.deny) {
    return { state: PlanGateState.BLOCKED, reason: 'Needs you: the launcher can’t read this prompt, so tap the row to open the session and answer it.' };
  }
  return { state: PlanGateState.READY, reason: '' };
}
