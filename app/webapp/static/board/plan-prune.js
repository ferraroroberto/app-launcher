/**
 * "Clear merged (N)" on the Board's Chief's plan card.
 *
 * Finished queue rows stay listed as `merged` until someone removes them, so
 * the card grows over a long run. The tap asks the webapp to prune them
 * (POST /api/board/chief-plan/prune: fleet-config's writer does the edit,
 * the app never touches the plan file) and then re-reads the plan so the card
 * shows what is on disk. The control exists only while N > 0.
 */

import { state } from '../state.js';
import { apiFailToast, jsonApi, toast } from '../api.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { hideToast } from '../_vendored/surfaces/toast/toast.js';
import { renderBoard } from './board.js';

const MERGED = 'merged';

// Every merged row in the plan, whatever the Board's repo filter shows: the
// writer clears them all, so the number on the button is the number that goes.
export function mergedCount(plan) {
  return ((plan && plan.queue) || []).filter(function (q) { return q.status === MERGED; }).length;
}

let clearing = false;

// Busy and off while a clear is in flight. It reads the module flag, so a
// button the 5 s poll rebuilds meanwhile comes out the same way.
function paintClearing(btn) {
  btn.disabled = clearing;
  if (clearing) btn.setAttribute('aria-busy', 'true');
  else btn.removeAttribute('aria-busy');
}

// Repaints the button on the card now, which may not be the one tapped: a
// failed clear changes nothing in the plan, so no re-render would do it.
function setClearing(on) {
  clearing = on;
  document.querySelectorAll('[data-track="board.plan-clear-merged"]').forEach(paintClearing);
}

async function clearMerged() {
  if (clearing) return;
  setClearing(true);
  // Stays until the outcome replaces it in the same slot.
  toast('Clearing merged items…', '', { ms: 0 });
  try {
    const res = await terminalJsonApi('/api/board/chief-plan/prune', { method: 'POST' });
    toast('Cleared ' + res.pruned + (res.pruned === 1 ? ' merged item' : ' merged items'), '',
      { icon: 'circle-check' });
    // The clear landed; a failed re-read only means the next 5 s poll shows it.
    try {
      state.chiefPlan = await jsonApi('/api/board/chief-plan');
      renderBoard();
    } catch (_exc) { /* the poll picks it up */ }
  } catch (exc) {
    // An expired sign-in toasts nothing, so the pending toast is dropped first.
    hideToast();
    apiFailToast('Could not clear merged items', exc);
  } finally {
    setClearing(false);
  }
}

// The Board's one "clear" button: the journal card's Clear is built from it too,
// so the two stay the same tinted, full-width, trash-icon control. The caller
// passes its own constant `track` id in `opts` and sets the click handler.
export function boardClearButton(label, opts) {
  const btn = document.createElement('button');
  btn.dataset.track = opts.track;
  btn.type = 'button';
  btn.className = 'button-tint board-clear';
  btn.innerHTML = icon('trash-2') + ' ';
  btn.appendChild(document.createTextNode(label));
  return btn;
}

export function clearMergedButton(n) {
  const btn = boardClearButton('Clear merged (' + n + ')', { track: 'board.plan-clear-merged' });
  btn.addEventListener('click', clearMerged);
  paintClearing(btn);
  return btn;
}
