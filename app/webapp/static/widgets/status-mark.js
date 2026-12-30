/* The status mark between a list row's text and its kebab: the Life
 * conversation list and the Code tab's session rows draw the same one
 * (styles/lifeos.css `.lifeos-live`). It has no legend, so its words are its
 * accessible name and tooltip.
 */

import { icon } from '../_vendored/shell/icons/icons.js';

// A state with no glyph is drawn by its CSS.
const MARKS = {
  running: { label: 'Running' },
  waiting: { label: 'Waiting for you' },
  idle: { label: 'Idle', glyph: 'pause' },
  stopping: { label: 'Stopping' },
  unknown: { label: 'Couldn’t check for a running session', glyph: 'circle-help' },
};

export function isMarkState(state) {
  return Object.prototype.hasOwnProperty.call(MARKS, state);
}

// The mark for one of the states above, or null for any other ('none', '').
export function statusMark(state) {
  if (!isMarkState(state)) return null;
  const spec = MARKS[state];
  const mark = document.createElement('span');
  mark.className = 'lifeos-live';
  mark.dataset.live = state;
  mark.setAttribute('role', 'img');
  mark.setAttribute('aria-label', spec.label);
  mark.title = spec.label;
  if (spec.glyph) mark.innerHTML = icon(spec.glyph);
  return mark;
}
