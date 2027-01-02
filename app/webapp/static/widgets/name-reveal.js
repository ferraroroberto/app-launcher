// The whole of a name its box had to shorten, in a popover on hover. A name that
// fits gets none. A tap or click is never taken: it belongs to the row.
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
}
