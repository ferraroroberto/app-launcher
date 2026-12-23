/* Stamp "Roberto just looked" for the Board's journal card.
 *
 * The chat send, the drawer's reply box and the answer sheet each call
 * markLooked() after a message reached the chief; the card itself calls it
 * with { keep: true } once it has been read on screen. It imports only the
 * API layer, so those callers take no dependency on the card; the card
 * registers what to do once the stamp landed (re-read the journal, or keep
 * the entries painted for the rest of the visit).
 */

import { terminalJsonApi } from '../shell/webauthn.js';

let afterLook = function () {};

// fn receives the options markLooked was called with.
export function onLooked(fn) { afterLook = fn; }

// A failed stamp changes nothing and says nothing: the card then keeps
// counting the entries it did before. Never throws, so a caller's send
// path is never failed by it.
export async function markLooked(opts) {
  try {
    await terminalJsonApi('/api/board/chief/journal/looked', { method: 'POST' });
  } catch (_exc) {
    return;
  }
  await afterLook(opts || {});
}
