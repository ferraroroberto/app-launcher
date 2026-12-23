/* Whether dictation can start now, and how every mic button shows it.
 *
 * A mic always renders. When dictation cannot start it is greyed with the
 * reason, never hidden, so every message box and answer field keeps one shape.
 * The gate is `aria-disabled`, not `disabled`: a phone has no hover for a title,
 * and a disabled button fires no tap, so a tap here says the reason in a toast.
 *
 * The answer comes from /api/status, which the page reads once when it loads,
 * and a phone keeps a page for days. A read that failed, or landed after a sheet
 * drew its mics, would leave them off until a reload. So every read repaints the
 * mics on the page, and while dictation reads unavailable the status is read
 * again when a surface with a mic opens and when an off mic is tapped. Nothing
 * polls.
 */

import { jsonApi, toast } from '../api.js';
import { state } from '../state.js';

export const MIC_TITLE = 'Dictate (voice to text)';
// A status read this recent is current enough for a surface that only opens.
const FRESH_MS = 30000;

// Why dictation cannot start, '' when it can.
export function dictationOffReason() {
  if (!window.MediaRecorder) return 'This browser cannot record audio';
  if (!state.status) return 'Dictation is unknown: the app status has not loaded';
  if (!state.status.voice_dictation) return 'Dictation unavailable: voice-transcriber not configured';
  return '';
}

// Draw one mic's availability. The accessible name stays the verb; the reason
// rides on the title. A mic that is recording or busy keeps its own state.
export function paintMic(button) {
  if (button.getAttribute('aria-pressed') === 'true' || button.getAttribute('aria-busy') === 'true') return;
  const reason = dictationOffReason();
  button.title = reason || MIC_TITLE;
  if (reason) button.setAttribute('aria-disabled', 'true');
  else button.removeAttribute('aria-disabled');
}

// Bind a mic button to its dictation, drawn with its availability from now on.
export function wireMic(button, dictation) {
  button.dataset.micGate = '';
  button.setAttribute('aria-label', 'Dictate');
  paintMic(button);
  button.addEventListener('click', dictation.toggle);
}

// Read /api/status into `state.status` and redraw every mic on the page.
export async function readStatus() {
  const body = await jsonApi('/api/status');
  state.status = body;
  state.statusAt = Date.now();
  document.querySelectorAll('[data-mic-gate]').forEach(paintMic);
  return body;
}

// A take is about to start from `button`: true when dictation is off, with the
// reason said and the status looked at again.
export function refuseTake(button) {
  const reason = button && 'micGate' in button.dataset ? dictationOffReason() : '';
  if (!reason) return false;
  toast(reason, 'error', { icon: 'mic' });
  recheckDictation(true);
  return true;
}

let checking = false;

// Read the status again if it is why dictation is off. `asked` is a tap on an
// off mic: it always looks, and says so when dictation is back.
export async function recheckDictation(asked) {
  if (checking || !window.MediaRecorder || !dictationOffReason()) return;
  if (!asked && Date.now() - state.statusAt < FRESH_MS) return;
  checking = true;
  try {
    await readStatus();
    const reason = dictationOffReason();
    console.info('[dictation] looked again: ' + (reason || 'available'));
    if (asked && !reason) toast('Dictation is available: tap the mic again', 'good', { icon: 'mic' });
  } catch (exc) {
    console.warn('[dictation] could not read the status again', exc);
  } finally {
    checking = false;
  }
}
