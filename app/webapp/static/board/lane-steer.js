/* The drawer's structured steers: Pause, Continue and Restart.
 *
 * The server owns the words a lane receives (src/board/lane_steer.py) and
 * remembers a sent Pause, so each card's `steer` block says what to offer:
 * `disabled` (why every button is off), `restart` (why Restart is off),
 * `lane` and `pause` ({state, reason}). This module words that block and makes
 * the two calls; drawer.js builds the buttons. Nothing here ever resends: a
 * failed or unconfirmed send stays on the card until the owner taps again.
 */

import { apiFailToast, toast } from '../api.js';
import { terminalJsonApi } from '../webauthn.js';
import { applyLaunchSizePayload } from '../shared/launch-size.js';
import { chip } from '../glance.js';

// A remembered Pause, by its state: the card chip and the drawer's line.
const PAUSE_WORDS = {
  sent: { chip: 'pause sent', tone: 'accent', line: 'Pause sent. The lane stops at the end of its turn.' },
  paused: { chip: 'paused', tone: 'neutral', line: 'Paused. The lane waits for Continue or a message.' },
  unconfirmed: { chip: 'pause unconfirmed', tone: 'attention', line: 'Pause sent, but nothing confirmed the lane took it' },
  failed: { chip: 'pause failed', tone: 'danger', line: 'Pause not delivered' },
};

export function pauseOf(card) {
  return (card && card.steer && card.steer.pause) || null;
}

// A Pause that never left is offered again; any other is answered by Continue.
export function offersContinue(card) {
  const pause = pauseOf(card);
  return !!pause && pause.state !== 'failed';
}

export function steerChip(card) {
  const pause = pauseOf(card);
  const words = pause && PAUSE_WORDS[pause.state];
  return words ? chip(words.chip, words.tone, 'board-steer-chip') : null;
}

export function steerLine(card) {
  const pause = pauseOf(card);
  const words = pause && PAUSE_WORDS[pause.state];
  if (!words) return '';
  return pause.reason && pause.state !== 'sent' && pause.state !== 'paused'
    ? words.line + ': ' + pause.reason
    : words.line;
}

// The toast for one steer answer; `delivery` is the server's word.
function steerToast(action, body) {
  const verb = action === 'pause' ? 'Pause' : 'Continue';
  const reason = body.reason ? ': ' + body.reason : '';
  switch (body.delivery) {
    case 'delivered':
      return { text: verb + ' sent', kind: 'good' };
    case 'pending':
      return { text: verb + ' queued: the lane is busy, Enter goes in once it settles', kind: '' };
    case 'unconfirmed':
      return { text: verb + ' sent, not confirmed' + reason, kind: '' };
    default:
      return { text: verb + ' not delivered' + reason, kind: 'error' };
  }
}

// Send Pause or Continue; resolves the answer body, or null when the call threw.
export async function sendSteer(card, action) {
  let body;
  try {
    body = await terminalJsonApi(
      '/api/board/sessions/' + encodeURIComponent(card.session_id) + '/steer',
      { method: 'POST', body: { action: action } }
    );
  } catch (exc) {
    apiFailToast(action === 'pause' ? 'Pause failed' : 'Continue failed', exc);
    return null;
  }
  const outcome = steerToast(action, body);
  toast(outcome.text, outcome.kind, { icon: action === 'pause' ? 'pause' : 'play' });
  // Shown at once, ahead of the poll that confirms it.
  const steer = card.steer || {};
  if (action === 'pause') {
    const state = body.delivery === 'failed' || body.delivery === 'unconfirmed' ? body.delivery : 'sent';
    steer.pause = { state: state, reason: body.reason || '' };
  } else if (body.delivery !== 'failed') {
    steer.pause = null;
  }
  return body;
}

export function restartConfirm(name) {
  return {
    title: 'Restart ' + name + '?',
    message: 'The session quits and a new one resumes the same conversation in the same folder. ' +
      'The worktree, branch and uncommitted files stay as they are.',
    action: 'Restart',
  };
}

// Quit the lane and resume its conversation; whether the new session started.
export async function restartLane(card) {
  const payload = {};
  applyLaunchSizePayload(payload);
  toast('Restarting…', '', { icon: 'rotate-ccw' });
  try {
    await terminalJsonApi(
      '/api/board/sessions/' + encodeURIComponent(card.session_id) + '/restart',
      { method: 'POST', body: payload }
    );
  } catch (exc) {
    apiFailToast('Restart failed', exc);
    return false;
  }
  toast('Restarted: the same conversation resumed in a new session', 'good', { icon: 'rotate-ccw' });
  return true;
}
