/* Settings > This PC > Email through folder-explorer.
 *
 * The switch is the saved `email_enabled`; its hint line is the live answer of
 * GET /api/email/status (folder-explorer's search status, read when the
 * settings are read, never on a timer). Off asks nothing. An answer that
 * cannot be read is shown as not answering, never as available.
 */
import { els, state } from '../state.js';
import { jsonApi } from '../api.js';
import { setSwitch } from '../_vendored/switch/switch.js';

const OFF_HINT = 'Off. The chief cannot read your email.';
const WORDS = {
  available: 'Available',
  unreachable: 'Folder Explorer not answering',
  'not-set-up': 'Email not set up there',
};

let generation = 0;

function paint(text) {
  const hint = els.emailStatusHint;
  if (hint) hint.textContent = text;
}

export async function renderEmailStatus(body) {
  const enabled = !!(body && body.email_enabled === true);
  if (els.emailEnabledToggle) setSwitch(els.emailEnabledToggle, enabled);
  const mine = ++generation;
  if (!enabled) {
    paint(OFF_HINT);
    return;
  }
  paint('Checking…');
  let answer = null;
  try {
    answer = await jsonApi('/api/email/status');
  } catch (_e) { /* its own state below */ }
  if (mine !== generation || !state.config || state.config.email_enabled !== true) return;
  const label = answer && WORDS[answer.state];
  if (!label) {
    paint(WORDS.unreachable);
    return;
  }
  paint(answer.reason ? label + ': ' + answer.reason : label);
}
