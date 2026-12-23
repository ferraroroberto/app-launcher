/* The sheet behind a Board plan card's Refine… (board/plan-gate.js): the
 * lane's title and a note saying what should change. Send back hands the note
 * to the card, which sends it to the lane through the plan picker's
 * "Tell Claude what to change" option; the sheet closes at once and the card
 * shows how the send goes. The note stays text, never HTML.
 *
 * The note's box is the shared composer as a field (text, mic, paperclip, as
 * Anything else on the answer sheet), mounted per open so an upload or a take of
 * a closed sheet never lands in the next one.
 */

import { toast } from '../api.js';
import { mountComposer } from '../composer/composer.js';
import { el } from '../widgets/dom-utils.js';
import { recheckDictation } from '../shared/voice-gate.js';
import { uploadSessionFile } from '../terminal/terminal-compose.js';

// The longest note the route takes (src/ask_user_question.py FREE_TEXT_MAX).
const NOTE_MAX = 500;

let wired = false;
let onSend = null;
// The open sheet's box.
let box = null;

function byId(id) { return document.getElementById(id); }

function send() {
  if (!box || !onSend) return;
  if (box.isBusy()) {
    toast('Still transcribing — wait for the transcript, then send', 'error', { icon: 'mic' });
    return;
  }
  if (box.isUploading()) {
    toast('Still uploading — wait for the files, then send', 'error', { icon: 'paperclip' });
    return;
  }
  // The terminal takes the note as one line, so the limit is on that line.
  const text = box.textarea.value.split(/\s+/).filter(Boolean).join(' ');
  if (!text) return;
  if (text.length > NOTE_MAX) {
    toast('The note is ' + (text.length - NOTE_MAX) + ' characters over the ' + NOTE_MAX + ' limit: shorten it', 'error');
    return;
  }
  const go = onSend;
  onSend = null;
  byId('planRefineDialog').close();
  go(text);
}

function wire() {
  const dialog = byId('planRefineDialog');
  byId('planRefineClose').addEventListener('click', function () { dialog.close(); });
  // A tap on the backdrop lands on the <dialog> itself, outside the card.
  dialog.addEventListener('click', function (ev) { if (ev.target === dialog) dialog.close(); });
  dialog.addEventListener('close', function () {
    onSend = null;
    if (box) box.reset();
    box = null;
    byId('planRefineText').replaceChildren();
  });
  byId('planRefineSend').addEventListener('click', send);
  wired = true;
}

function mountNote(sid) {
  const host = el('div', '');
  byId('planRefineText').replaceChildren(host);
  const note = mountComposer(host, {
    field: true,
    upload: function (file, signal, kind) { return uploadSessionFile(sid, file, signal, kind); },
    onChange: function () { byId('planRefineSend').disabled = !note.textarea.value.trim(); },
  });
  note.setPlaceholder('What should change?');
  note.textarea.maxLength = NOTE_MAX;
  box = note;
  recheckDictation();
}

// `lane`: the lane's title, `sid` its session, which stores an attached file.
// `then(text)`: called with the note on Send back.
export function openPlanRefineSheet(lane, sid, then) {
  const dialog = byId('planRefineDialog');
  if (!dialog || dialog.open) return;
  if (!wired) wire();
  byId('planRefineLane').textContent = lane;
  mountNote(sid);
  byId('planRefineSend').disabled = true;
  dialog.showModal();
  // The dialog closing (✕, backdrop, Escape) clears onSend, so set it after.
  onSend = then;
  box.textarea.focus();
}
