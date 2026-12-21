/* The parts of an answer item that a chief question, an owner check and an
 * agent's question card in Chat share: the option rows and the Other row (a
 * text field with a mic when dictation is available, and the item's paperclip
 * where the form takes files).
 *
 * Each form decides what a pick or a typed word means; this only draws the
 * controls and reports taps. board-answers.js builds a chief question from them,
 * owner-checks.js an owner check and chat/transcript-decisions.js an agent's
 * question, so the owner answers every kind of question through one form.
 */

import { askOption } from '../chat/ask-option.js';
import { el } from '../dom-utils.js';
import { icon } from '../_vendored/icons/icons.js';
import { createDictation, voiceDictationAvailable } from '../voice.js';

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

// The mics of one form's Other fields. `hook()` is what otherRow takes as `mic`,
// or null while dictation is unavailable, so no mic shows and typing still
// works. A form stops its takes when its question stops taking answers,
// disposes them when its fields are rebuilt or closed so no mic outlives the
// field it types into, and waits while one `isBusy` (a stopped take still
// landing in its field) before it sends.
export function dictationMics() {
  let dictations = [];
  const mic = function (input, onRender) {
    const button = el('button', 'icon-button compose-record tr-ask-mic');
    button.type = 'button';
    button.title = 'Dictate (voice to text)';
    button.setAttribute('aria-label', 'Dictate');
    button.setAttribute('aria-pressed', 'false');
    button.innerHTML = icon('mic');
    const dictation = createDictation({
      button: button,
      getTextarea: function () { return input; },
      onRender: onRender,
    });
    button.addEventListener('click', dictation.toggle);
    dictations.push(dictation);
    return button;
  };
  return {
    hook: function () { return voiceDictationAvailable() ? mic : null; },
    stop: function () { dictations.forEach(function (d) { if (d.isRecording()) d.stop(); }); },
    dispose: function () {
      dictations.forEach(function (d) { d.dispose(); });
      dictations = [];
    },
    isBusy: function () { return dictations.some(function (d) { return d.isBusy(); }); },
  };
}

// The Other row: the text field, its mic when `mic(input)` returns a button, and
// the paperclip (`files`, from answer-files.js; left out where the form takes no
// files). `trailing` is an optional control at the row's right end. `onInput(input)`
// runs on each keystroke or transcript, so it reads the field's text. `count` is
// the hint to append under the row: it fills in near `maxLength`, so a limit is
// seen before Send. `recount` refreshes it after the form sets the field's text
// itself.
export function otherRow({ value, placeholder, ariaLabel, files, mic, trailing, onInput, maxLength = ANSWER_TEXT_MAX }) {
  const input = el('input', 'tr-ask-input');
  input.type = 'text';
  input.maxLength = maxLength;
  input.placeholder = placeholder;
  input.setAttribute('aria-label', ariaLabel);
  input.value = value;
  const count = el('p', 'tr-ask-hint tr-ask-count');
  count.setAttribute('role', 'status');
  const recount = function () {
    count.textContent = answerCountText(input.value.length, maxLength);
    count.hidden = !count.textContent;
  };
  const changed = function () { recount(); onInput(input); };
  recount();
  input.addEventListener('input', changed);
  const row = el('div', 'tr-ask-other');
  row.appendChild(input);
  const button = mic ? mic(input, changed) : null;
  if (button) row.appendChild(button);
  if (files) {
    files.wirePaste(input);
    row.appendChild(files.button);
  }
  if (trailing) row.appendChild(trailing);
  return { input: input, row: row, count: count, files: files, recount: recount };
}

// Which option rows read as pressed: `isOn(index)` for each.
export function paintOptions(block, isOn) {
  block.querySelectorAll('.tr-ask-opt').forEach(function (b) {
    b.setAttribute('aria-pressed', isOn(Number(b.dataset.i)) ? 'true' : 'false');
  });
}
