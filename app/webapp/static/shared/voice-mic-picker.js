/* Long-press the dictation mic to choose the microphone for one take.
 *
 * A tap is untouched: it records from the browser's default input. Holding the
 * button lists the connected inputs in a menu; picking one starts a take from
 * it, and only that take. With fewer than two inputs there is nothing to
 * choose, so the hold starts a default take like a tap would.
 *
 * `watchMicLongPress(button, hooks)` takes:
 *   canPick():   true while the mic is at rest (not arming, recording or finalizing),
 *   start(pick): begin a take; `pick` is `{ id, label }`, or null for the default input,
 *   held:        called with true once a hold fires, false at the next press.
 */

import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { usage } from '../shell/usage.js';
import { labelsHidden, microphoneChoices } from './mic-choices.js';

const HOLD_MS = 500;
// A finger that moves further than this is scrolling, not holding.
const MOVE_SLOP_PX = 10;

// The hidden anchor each mic's menu hangs from, and the mic each one stands
// for. The mic's own click must stay a plain tap, so the vendored menu, which
// toggles on its anchor's click, is wired to a stand-in beside it instead.
const anchorOf = new WeakMap();
const micOf = new WeakMap();
let nextKey = 1;

const micMenu = createRowMenu({
  className: 'mic-menu',
  placement: {
    against: function (anchor) { return micOf.get(anchor) || null; },
    side: 'above',
    align: 'start',
  },
});

function anchorFor(button) {
  let anchor = anchorOf.get(button);
  if (!anchor || !anchor.isConnected) {
    // untracked-control-exempt: an unseen stand-in no one can press; the pick is counted as mic.pick
    anchor = document.createElement('button');
    anchor.type = 'button';
    anchor.className = 'mic-picker-anchor';
    anchor.tabIndex = -1;
    anchor.setAttribute('aria-hidden', 'true');
    anchor.dataset.micKey = String(nextKey++);
    // Beside the mic, not on <body>, so a menu opened from a sheet lands in it.
    button.insertAdjacentElement('afterend', anchor);
    anchorOf.set(button, anchor);
    micOf.set(anchor, button);
  }
  return anchor;
}

// The inputs the browser lists. Names are readable only once the page has had
// the microphone permission, so a first hold asks for it and lists again.
async function listChoices() {
  const media = navigator.mediaDevices;
  if (!media || !media.enumerateDevices) return [];
  let devices = await media.enumerateDevices();
  if (labelsHidden(devices)) {
    const probe = await media.getUserMedia({ audio: true });
    probe.getTracks().forEach(function (track) { track.stop(); });
    devices = await media.enumerateDevices();
  }
  return microphoneChoices(devices);
}

function showMenu(button, choices, start) {
  const anchor = anchorFor(button);
  if (!anchor.isConnected) return false;
  const items = choices.map(function (choice) {
    return {
      label: choice.label + (choice.isDefault ? ' (default)' : ''),
      glyph: 'mic',
      dataset: { micId: choice.id },
      onTap: function () {
        usage.track('mic.pick');
        start({ id: choice.id, label: choice.label });
      },
    };
  });
  const menu = micMenu.attach('mic-' + anchor.dataset.micKey, anchor, items, { header: 'Record from' });
  menu.dataset.surface = 'terminal.mic-menu';
  anchor.click();
  return true;
}

async function openMicPicker(button, hooks) {
  let choices = [];
  try {
    choices = await listChoices();
  } catch (exc) {
    // A refused permission or no device API: the take that follows reports it.
    console.info('[dictation] could not list the microphones (' + (exc && exc.name) + '): using the default');
  }
  if (!hooks.canPick()) return;
  if (choices.length < 2 || !showMenu(button, choices, hooks.start)) {
    console.info('[dictation] hold: ' + choices.length + ' microphone(s) listed, recording from the default');
    hooks.start(null);
    return;
  }
  console.info('[dictation] hold: choosing between ' + choices.length + ' microphones');
}

export function watchMicLongPress(button, hooks) {
  let timer = null;
  let held = false;
  let startX = 0;
  let startY = 0;
  button.classList.add('mic-pickable');

  function cancel() {
    if (timer) clearTimeout(timer);
    timer = null;
  }

  button.addEventListener('pointerdown', function (ev) {
    held = false;
    hooks.held(false);
    cancel();
    if (ev.pointerType === 'mouse' && ev.button !== 0) return;
    if (button.disabled || button.getAttribute('aria-disabled') === 'true' || !hooks.canPick()) return;
    startX = ev.clientX;
    startY = ev.clientY;
    timer = setTimeout(function () {
      timer = null;
      if (!hooks.canPick()) return;
      held = true;
      hooks.held(true);
      openMicPicker(button, hooks);
    }, HOLD_MS);
  });
  button.addEventListener('pointermove', function (ev) {
    if (timer && Math.hypot(ev.clientX - startX, ev.clientY - startY) > MOVE_SLOP_PX) cancel();
  });
  button.addEventListener('pointerup', cancel);
  button.addEventListener('pointercancel', cancel);
  // The click that ends a hold is not a tap. Registered after the withheld-click
  // watch, whose own capture listener must see this click first to stand down.
  button.addEventListener('click', function (ev) {
    if (!held) return;
    held = false;
    ev.preventDefault();
    ev.stopImmediatePropagation();
  }, true);
  // The phone's own context menu and text selection would open over the hold.
  button.addEventListener('contextmenu', function (ev) {
    if (held || timer) ev.preventDefault();
  });
}
