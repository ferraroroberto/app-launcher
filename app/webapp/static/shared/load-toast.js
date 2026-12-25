/* The toast a period switch raises while its load runs, the same indicator the
 * GitHub Copilot usage app shows.
 *
 * A switch to a long period can take several seconds with nothing on screen to say a load is
 * running. The toast appears only once the load has outlasted `delayMs`, so a fast one shows
 * nothing, and counts the seconds as they pass. It belongs to the newest announced load: a newer
 * switch reuses it and restarts the count. The toast is the app's own `show`, so the vendored
 * toast files stay untouched; another toast that takes the element over also takes the count's
 * text node with it, which is how this module knows to stop ticking and leave that toast alone.
 */

const DELAY_MS = 500;
const TICK_MS = 1000;

export function createLoadToast({ show, hide, delayMs = DELAY_MS, tickMs = TICK_MS }) {
  let owner = 0;        // the load number whose landing or failure ends the toast; 0 when none runs
  let startedAt = 0;
  let delayTimer = 0;
  let tickTimer = 0;
  let label = null;     // the toast's text node while it is ours
  let seconds = null;

  const ours = () => label !== null && label.isConnected;

  function stopTimers() {
    clearTimeout(delayTimer);
    clearInterval(tickTimer);
    delayTimer = 0;
    tickTimer = 0;
  }

  function paint() {
    if (!ours()) {
      stopTimers();
      label = null;
      return;
    }
    const elapsed = Math.floor((Date.now() - startedAt) / 1000);
    seconds.textContent = elapsed >= 1 ? ' ' + elapsed + ' s' : '';
  }

  function appear() {
    delayTimer = 0;
    const el = show('Loading data…', undefined, { ms: 0 });
    label = el.querySelector('.toast-text');
    seconds = document.createElement('span');
    // The count changes every second; a screen reader hears "Loading data" once, not each tick.
    seconds.setAttribute('aria-hidden', 'true');
    label.append(seconds);
    tickTimer = setInterval(paint, tickMs);
    paint();
  }

  function clear() {
    owner = 0;
    stopTimers();
    if (ours()) hide();
    label = null;
  }

  return {
    // A load the user asked for has started.
    begin(seq) {
      owner = seq;
      startedAt = Date.now();
      if (ours()) {
        paint();
        return;
      }
      stopTimers();
      label = null;
      delayTimer = setTimeout(appear, delayMs);
    },
    // A load was drawn: it ends the toast unless a newer announced load owns it.
    drawn(seq) {
      if (owner !== 0 && owner <= seq) clear();
    },
    // A load failed: it ends the toast only when it is the one the toast is counting.
    failed(seq) {
      if (owner === seq) clear();
    },
  };
}
