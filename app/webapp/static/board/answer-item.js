/* The parts of an answer item that a chief question, an owner check and an
 * agent's question card in Chat share: the option rows and the Other row (a
 * text field, a mic and a paperclip, the controls Anything else has). The mic is
 * greyed with its reason while dictation is unavailable, never left out.
 *
 * Each form decides what a pick or a typed word means; this only draws the
 * controls and reports taps. board-answers.js builds a chief question from them,
 * owner-checks.js an owner check and chat/transcript-decisions.js an agent's
 * question, so the owner answers every kind of question through one form.
 */

import { askOption } from '../chat/ask-option.js';
import { growTextarea } from '../composer/composer.js';
import { el } from '../widgets/dom-utils.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { createDictation } from '../voice/voice.js';
import { wireMic } from '../shared/voice-gate.js';

// The option rows. `options`: [{ label, description, recommended?, key? }]; a tap
// calls `onPick(index)`. `key` is the answer an owner-check row stands for, kept
// on the row as `data-answer`. `track` is the constant tracking id of every row.
export function optionList({ groupLabel, options, track, onPick }) {
  const list = el('div', 'tr-ask-options');
  list.setAttribute('role', 'group');
  list.setAttribute('aria-label', groupLabel);
  options.forEach(function (opt, index) {
    const b = askOption({ n: index + 1, label: opt.label, description: opt.description, mark: true, track: track });
    b.dataset.i = String(index);
    if (opt.recommended) b.classList.add('is-recommended');
    if (opt.key) b.dataset.answer = opt.key;
    b.addEventListener('click', function () { onPick(index); });
    list.appendChild(b);
  });
  return list;
}

// The longest answer text either sheet takes. It is the owner-check route's own
// bound too (src/board/owner_checks.py ANSWER_TEXT_MAX, pinned equal), so no hop
// after the field cuts text the field let through. A dictated answer stays far under.
// The Chat card's typed answer and plan feedback share it (FREE_TEXT_MAX,
// src/ask_user_question.py, pinned equal).
export const ANSWER_TEXT_MAX = 20000;
// The remaining count shows only this close to the limit, or within a fifth of
// a smaller limit, so a short field does not count from its first letter.
const COUNT_NEAR = 2000;

// The line under an Other field naming how much room is left, '' while far from
// it. `max` is the field's own limit; a dictated take can pass it, since a typed
// limit stops only keystrokes.
export function answerCountText(length, max = ANSWER_TEXT_MAX) {
  const left = max - length;
  if (left < 0) return (-left) + ' characters over the ' + max + ' limit: shorten the answer';
  if (left <= Math.min(COUNT_NEAR, Math.floor(max / 5))) return left + ' characters left';
  return '';
}

// The mics of one form's Other fields. `mic` is what otherRow takes. A form
// stops its takes when its question stops taking answers,
// disposes them when its fields are rebuilt or closed so no mic outlives the
// field it types into, and waits while one `isBusy` (a stopped take still
// landing in its field) before it sends.
export function dictationMics() {
  let dictations = [];
  const mic = function (input, onRender) {
    const button = el('button', 'icon-button compose-record tr-ask-mic');
    button.type = 'button';
    button.setAttribute('aria-pressed', 'false');
    button.innerHTML = icon('mic');
    const dictation = createDictation({
      button: button,
      getTextarea: function () { return input; },
      onRender: onRender,
    });
    wireMic(button, dictation);
    dictations.push(dictation);
    return button;
  };
  return {
    mic: mic,
    stop: function () { dictations.forEach(function (d) { if (d.isRecording()) d.stop(); }); },
    dispose: function () {
      dictations.forEach(function (d) { d.dispose(); });
      dictations = [];
    },
    isBusy: function () { return dictations.some(function (d) { return d.isBusy(); }); },
  };
}

// The Other row: the text field, its mic (`mic`, from dictationMics) and the
// paperclip (`files`, from answer-files.js). `trailing` is an optional control at the row's right end. `onInput(input)`
// runs on each keystroke or transcript, so it reads the field's text. A
// `multiline` field grows with its text, keeps line breaks and has no typed
// stop: the count line names the limit and the caller holds the send. `count` is
// the hint to append under the row: it fills in near `maxLength`, so a limit is
// seen before Send. `recount` refreshes it after the form sets the field's text
// itself.
export function otherRow({ value, placeholder, ariaLabel, files, mic, trailing, onInput, maxLength = ANSWER_TEXT_MAX, multiline = false }) {
  const input = el(multiline ? 'textarea' : 'input', 'tr-ask-input');
  if (multiline) input.rows = 1;
  else {
    input.type = 'text';
    input.maxLength = maxLength;
  }
  input.placeholder = placeholder;
  input.setAttribute('aria-label', ariaLabel);
  input.value = value;
  const count = el('p', 'tr-ask-hint tr-ask-count');
  count.setAttribute('role', 'status');
  const recount = function () {
    count.textContent = answerCountText(input.value.length, maxLength);
    count.hidden = !count.textContent;
    if (multiline) growTextarea(input);
  };
  const changed = function () { recount(); onInput(input); };
  recount();
  input.addEventListener('input', changed);
  const row = el('div', 'tr-ask-other');
  row.appendChild(input);
  row.appendChild(mic(input, changed));
  files.wirePaste(input);
  row.appendChild(files.button);
  if (trailing) row.appendChild(trailing);
  return { input: input, row: row, count: count, files: files, recount: recount };
}

// Which option rows read as pressed: `isOn(index)` for each.
export function paintOptions(block, isOn) {
  block.querySelectorAll('.tr-ask-opt').forEach(function (b) {
    b.setAttribute('aria-pressed', isOn(Number(b.dataset.i)) ? 'true' : 'false');
  });
}
