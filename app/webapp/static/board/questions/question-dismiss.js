/* Remove a chief question from the Board, with no chief turn.
 *
 * A swipe on a question row (chief-plan.js) or the sheet's Remove question
 * (board-answers.js) hides the question at once and shows an Undo toast.
 * Only when the toast runs out does the webapp write the removal (POST
 * /api/board/chief/questions/<id>/dismiss, fleet-config's `plan dismiss`):
 * an Undo before then writes nothing. The request carries the plan's
 * `updated_at` from when the tap was made, so a plan the chief rewrote since
 * (a re-asked question) refuses, and the question comes back with the reason.
 *
 * Only a question with the chief's own id can be removed: the writer matches
 * the id alone, never a position that a rewritten plan could shift.
 */

import { state } from '../../state.js';
import { apiFailToast, jsonApi, toast } from '../../api.js';
import { ensureTerminalToken, terminalJsonApi } from '../../shell/webauthn.js';
import { usage } from '../../shell/usage.js';
import { renderBoard } from '../board.js';
import { setRemoving } from '../chief-keys.js';

// How long Undo is offered before the removal is written: long enough to
// notice the toast and reach it, short enough that the plan rarely moves
// under it.
export const UNDO_MS = 6000;

// Removals waiting out their Undo, by question id.
const pending = new Map();

export function canRemove(item) {
  return !!(item && item.id);
}

function dismissPath(id) {
  return '/api/board/chief/questions/' + encodeURIComponent(id) + '/dismiss';
}

// The plan stamp the removal is guarded by: the newest plan this page holds
// when it still asks `item` exactly as shown, so a plan rewritten since for
// another reason (a removal just made, a lane moving) does not refuse; else
// the stamp of the plan `item` was shown from, which a re-asked plan refuses.
function stampFor(plan, item) {
  const live = state.chiefPlan;
  if (live && live.state === 'ok' && live.updated_at) {
    const now = (live.waiting_on_roberto || []).find(function (w) { return w.id === item.id; }); // term-name-exempt: the plan format's own field name
    if (now && JSON.stringify(now) === JSON.stringify(item)) return live.updated_at;
  }
  return (plan && plan.updated_at) || '';
}

// Show the question again: an Undo, or a removal the webapp refused.
function restore(id, onRestore) {
  setRemoving(id, false);
  renderBoard();
  if (onRestore) onRestore();
}

async function write(id, stamp, token, options) {
  pending.delete(id);
  try {
    // The passkey, when one is needed, was asked for inside the tap.
    await token;
    const res = await terminalJsonApi(dismissPath(id), { method: 'POST', body: { updated_at: stamp } });
    if (res && res.dismissed) usage.track('board.question-removed');
  } catch (exc) {
    restore(id, options.onRestore);
    // In the sheet's own toast while the sheet is still open, else the page's.
    const host = options.host && options.host.closest('dialog[open]') ? options.host : undefined;
    apiFailToast('Question not removed', exc, { host: host });
    return;
  }
  // Removed (or already gone); a failed re-read only means the next poll shows it.
  try {
    state.chiefPlan = await jsonApi('/api/board/chief-plan');
  } catch (_exc) { /* the poll picks it up */ }
  setRemoving(id, false);
  renderBoard();
}

// Remove `item`, a question of `plan`, after the Undo window. `opts.host` is
// the open sheet's toast; `opts.onRestore` runs when the question comes back.
export function removeQuestion(plan, item, opts) {
  if (!canRemove(item) || pending.has(item.id)) return;
  const id = item.id;
  const options = opts || {};
  const stamp = stampFor(plan, item);
  const token = ensureTerminalToken();
  // A passkey refused here surfaces when the write awaits it.
  token.catch(function () {});
  setRemoving(id, true);
  renderBoard();
  pending.set(id, setTimeout(function () { write(id, stamp, token, options); }, UNDO_MS));
  toast('Question removed', '', {
    icon: 'trash-2',
    host: options.host,
    ms: UNDO_MS,
    action: {
      label: 'Undo',
      onClick: function () {
        const timer = pending.get(id);
        if (timer === undefined) return;
        clearTimeout(timer);
        pending.delete(id);
        restore(id, options.onRestore);
      },
    },
  });
}
