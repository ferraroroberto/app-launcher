// The whole of a name its box had to shorten: a popover on hover where there is
// a mouse, a toast on tap where there is not. A name that fits gets neither.
import { showToast } from '../_vendored/surfaces/toast/toast.js';
import { usage } from '../shell/usage.js';

const TOAST_MS = 4500; // long enough to read a few lines
const GAP_PX = 6;

let pop = null;
let anchor = null;

const isClipped = function (el) { return el.scrollWidth > el.clientWidth; };
const hasHover = function () { return window.matchMedia('(hover: hover)').matches; };

function hide() {
  if (!anchor) return;
  anchor = null;
  pop.hidePopover();
  document.removeEventListener('pointerover', hideOutside);
  document.removeEventListener('scroll', hide, true);
}

// A re-render removes the anchor without a pointerleave, so any move onto
// something else closes the popover too.
function hideOutside(ev) {
  if (!anchor.contains(ev.target)) hide();
}

function show(el) {
  hide();
  if (!pop) {
    pop = document.createElement('div');
    pop.className = 'name-popover';
    pop.popover = 'manual'; // the top layer, above the session view and any sheet
    pop.dataset.surface = 'code.name-popover';
    pop.dataset.userContent = '';
    // The name's own element already reads in full to a screen reader.
    pop.setAttribute('aria-hidden', 'true');
    document.body.appendChild(pop);
  }
  anchor = el;
  pop.textContent = el.textContent;
  pop.showPopover();
  const box = el.getBoundingClientRect();
  const left = Math.min(box.left, window.innerWidth - pop.offsetWidth - GAP_PX);
  const below = box.bottom + GAP_PX;
  const fits = below + pop.offsetHeight <= window.innerHeight;
  pop.style.left = Math.max(GAP_PX, left) + 'px';
  pop.style.top = (fits ? below : box.top - pop.offsetHeight - GAP_PX) + 'px';
  document.addEventListener('pointerover', hideOutside);
  document.addEventListener('scroll', hide, true);
}

// `el` is the one-line, ellipsized element holding the whole name as its text.
// Its `title` offers that text to anything that reads the markup; a pointer
// swaps the native tooltip for the popover, or for nothing when the name fits.
export function revealClippedName(el) {
  el.title = el.textContent;
  el.addEventListener('pointerenter', function (ev) {
    if (ev.pointerType === 'touch' || !hasHover()) return;
    if (!isClipped(el)) { el.removeAttribute('title'); return; }
    el.title = ''; // no native tooltip over the popover, the row's included
    show(el);
  });
  el.addEventListener('pointerleave', function () {
    el.title = el.textContent;
    hide();
  });
  el.addEventListener('click', function (ev) {
    if (hasHover() || !isClipped(el)) return; // the tap goes on to the row
    ev.preventDefault();
    ev.stopPropagation();
    usage.track('sessions.name-reveal');
    showToast(el.textContent, undefined, { ms: TOAST_MS });
  });
}
