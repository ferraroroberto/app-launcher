/* Restart a session: quit it and resume its own conversation in a new one in
 * the same folder. One path for the Board drawer's Restart and the Code tab's
 * session menu, so both ask the same question and say the same things; the
 * server (board_lane/__init__.py) does the stopping and the resume. */

import { apiFailToast, toast } from '../api.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { confirmDialog } from '../widgets/confirm-dialog.js';
import { applyLaunchSizePayload } from './launch-size.js';

function restartConfirm(name) {
  return {
    title: 'Restart ' + name + '?',
    message: 'The session quits and a new one resumes the same conversation in the same folder. ' +
      'The worktree, branch and uncommitted files stay as they are.',
    action: 'Restart',
  };
}

// Quit the session and resume its conversation; whether the new session started.
async function restartSession(sessionId) {
  const payload = {};
  applyLaunchSizePayload(payload);
  toast('Restarting…', '', { icon: 'rotate-ccw' });
  try {
    await terminalJsonApi(
      '/api/board/sessions/' + encodeURIComponent(sessionId) + '/restart',
      { method: 'POST', body: payload }
    );
  } catch (exc) {
    apiFailToast('Restart failed', exc);
    return false;
  }
  toast('Restarted: the same conversation resumed in a new session', 'good', { icon: 'rotate-ccw' });
  return true;
}

// Ask first, naming the session, then restart it; whether a new session started.
export async function confirmAndRestart(sessionId, name) {
  if (!(await confirmDialog(restartConfirm(name)))) return false;
  return restartSession(sessionId);
}
