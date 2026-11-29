/* Pull gestures on the Chat pane's list: a drag that starts and ends at one
 * edge forces a fetch there — down at the top for older turns (which also
 * covers a list too short to scroll, where the pane's scroll listener never
 * fires), up past the bottom for new ones. The listeners are passive and only
 * read the drag, so native scrolling, iOS rubber-banding and the Latest pill
 * are untouched; a drag that scrolled the list ends away from the edge it
 * started at and does nothing.
 */

// How far a finger must drag past an edge before it counts as a pull, well
// beyond a tap's jitter and short of a deliberate scroll.
const PULL_PX = 64;

// `onTop` and `onBottom` are the two fetches; each guards its own state.
export function wirePullGestures(box, onTop, onBottom) {
  let startY = null;
  let fromTop = false;
  let fromBottom = false;
  const atTop = function () { return box.scrollTop <= 0; };
  const atBottom = function () {
    return box.scrollTop + box.clientHeight >= box.scrollHeight - 2;
  };
  box.addEventListener('touchstart', function (ev) {
    if (!ev.touches || ev.touches.length !== 1) {
      startY = null;
      return;
    }
    startY = ev.touches[0].clientY;
    fromTop = atTop();
    fromBottom = atBottom();
  }, { passive: true });
  box.addEventListener('touchend', function (ev) {
    if (startY == null || !ev.changedTouches || !ev.changedTouches.length) return;
    const dy = ev.changedTouches[0].clientY - startY;
    startY = null;
    if (dy >= PULL_PX && fromTop && atTop()) {
      onTop();
    } else if (dy <= -PULL_PX && fromBottom && atBottom()) {
      onBottom();
    }
  }, { passive: true });
}
