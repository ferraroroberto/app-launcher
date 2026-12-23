/* Counts that the Board showed what a tap count cannot see: the overnight card
 * once per morning, and a proof verdict once per card. Shown means drawn while
 * the Board tab is up on a visible page, so a folded lane waits until it opens.
 * What was counted is kept in this device's storage, so a reload adds nothing.
 */

import { state } from '../../state.js';
import { usage } from '../../shell/usage.js';

const STORE_KEY = 'app-launcher.board-shown';
// Far more than the rows a Board holds; the oldest are forgotten first.
const KEEP = 300;

function countedKeys() {
  try {
    const keys = JSON.parse(localStorage.getItem(STORE_KEY));
    return Array.isArray(keys) ? keys : [];
  } catch (_) { return []; }
}

// True once per key; read each time, so two open windows count it once.
function firstTime(key) {
  const keys = countedKeys();
  if (keys.indexOf(key) !== -1) return false;
  keys.push(key);
  localStorage.setItem(STORE_KEY, JSON.stringify(keys.slice(-KEEP)));
  return true;
}

// In the layout: false in a hidden pane and in a folded <details>.
function drawn(node) {
  return node.checkVisibility ? node.checkVisibility() : node.getClientRects().length > 0;
}

function sweep(columns) {
  if (state.tab !== 'board' || document.hidden) return;
  const digest = document.getElementById('boardDigest');
  if (digest && drawn(digest) && firstTime('digest ' + state.board.digest.morning)) {
    usage.track('board.digest-shown');
  }
  columns.querySelectorAll('[data-proof-key]').forEach(function (block) {
    if (drawn(block) && firstTime('verdict ' + block.dataset.proofKey)) usage.track('board.verdict-shown');
  });
}

let wired = false;

// Called by every renderBoard(). Unfolding a lane draws no new rows, so it
// sweeps too (`toggle` does not bubble: it is caught on the way down).
export function countShown(columns) {
  if (!wired) {
    wired = true;
    columns.addEventListener('toggle', function () { sweep(columns); }, true);
  }
  sweep(columns);
}
