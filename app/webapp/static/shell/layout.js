/* The wide desktop layout (design.md Layout "Wide layout").
 *
 * At this query the nav is a left rail and the Code tab is list-and-detail:
 * the session view (#terminalOverlay) docks beside the session list instead
 * of covering it. CSS owns the placement (styles/wide.css); this is
 * the one JS spelling of the same breakpoint, for the few behaviours that
 * change with it. Below it, or on a coarse pointer, nothing changes.
 */

export const WIDE_LAYOUT_QUERY = '(min-width: 1100px) and (pointer: fine)';

// The phone band: the vendored nav's own rule for its floating pill.
const PHONE_LAYOUT_QUERY = '(pointer: coarse) and (max-width: 520px)';

export function isPhoneLayout() {
  try {
    return window.matchMedia(PHONE_LAYOUT_QUERY).matches;
  } catch (_) {
    return false;
  }
}

export function isWideLayout() {
  try {
    return window.matchMedia(WIDE_LAYOUT_QUERY).matches;
  } catch (_) {
    return false;
  }
}
