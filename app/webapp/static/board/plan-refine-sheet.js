/* The sheet behind a Board plan card's Refine… (board/plan-gate.js): the
 * lane's title and a note saying what should change. Send back hands the note
 * to the card, which sends it to the lane through the plan picker's
 * "Tell Claude what to change" option; the sheet closes at once and the card
 * shows how the send goes. The note stays text, never HTML.
 */

let wired = false;
let onSend = null;

function byId(id) { return document.getElementById(id); }

function send() {
  const text = byId('planRefineText').value.trim();
  if (!text || !onSend) return;
  const go = onSend;
  onSend = null;
  byId('planRefineDialog').close();
  go(text);
}

function wire() {
  const dialog = byId('planRefineDialog');
  const input = byId('planRefineText');
  byId('planRefineClose').addEventListener('click', function () { dialog.close(); });
  // A tap on the backdrop lands on the <dialog> itself, outside the card.
  dialog.addEventListener('click', function (ev) { if (ev.target === dialog) dialog.close(); });
  dialog.addEventListener('close', function () { onSend = null; });
  input.addEventListener('input', function () { byId('planRefineSend').disabled = !input.value.trim(); });
  byId('planRefineSend').addEventListener('click', send);
  wired = true;
}

// `lane`: the lane's title. `then(text)`: called with the note on Send back.
export function openPlanRefineSheet(lane, then) {
  const dialog = byId('planRefineDialog');
  if (!dialog || dialog.open) return;
  if (!wired) wire();
  byId('planRefineLane').textContent = lane;
  byId('planRefineText').value = '';
  byId('planRefineSend').disabled = true;
  dialog.showModal();
  // The dialog closing (✕, backdrop, Escape) clears onSend, so set it after.
  onSend = then;
  byId('planRefineText').focus();
}
