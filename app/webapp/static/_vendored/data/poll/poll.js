/* The page's live polls: one read in flight per shape, nothing while hidden.
 *
 * A page that overlaps its own reads fills the server's worker pools on a slow
 * computer, so every poll here follows three rules:
 *
 *   - singleFlight(): a caller that asks while the last read is still out
 *     shares that read instead of starting a second one.
 *   - startPoll(): the next tick is scheduled when the last one has settled,
 *     so a slow server stretches the gap instead of stacking requests.
 *   - A hidden tab or locked screen arms no tick. Coming back reads once,
 *     straight away, then resumes the normal spacing.
 *
 * Two optional savings: a poll whose data only some in-app views show names
 * them (`inView`) and reads rarely elsewhere, and onlyChanged() skips the
 * redraw of an answer equal to the one already on screen.
 *
 * A poll faster than the fleet's 2 s floor is allowed only while a job is in
 * progress: it declares `activeWhile`, stops by itself once that turns false,
 * and `kick()` starts it again when the next job begins.
 */

// Wrap a read so concurrent callers share its one in-flight promise.
// `.fresh()` is for a caller that just wrote: a read already out may predate
// the write, so it waits for that one and then shares the next.
export function singleFlight(read) {
  let inFlight = null;
  function shared() {
    if (inFlight) return inFlight;
    let p;
    try {
      p = Promise.resolve(read());
    } catch (exc) {
      return Promise.reject(exc);
    }
    inFlight = p;
    p.finally(function () {
      if (inFlight === p) inFlight = null;
    }).catch(function () {});
    return p;
  }
  shared.fresh = function () {
    if (!inFlight) return shared();
    return inFlight.catch(function () {}).then(shared);
  };
  return shared;
}

// Wrap a redraw so an answer equal to the last one drawn draws nothing.
// `versionOf(payload)` names what the drawing depends on (a server version, or
// the fields without their timestamps); without it the whole payload is compared.
// A payload that cannot be compared is drawn: unknown is not unchanged.
// Returns true when it drew. `.reset()` draws the next one whatever it holds,
// for a caller that painted something else over it (an error state).
export function onlyChanged(draw, versionOf) {
  let last;
  function drawIfChanged(payload) {
    let next;
    try {
      next = JSON.stringify(versionOf ? versionOf(payload) : payload);
    } catch (_) {
      next = undefined;
    }
    if (next !== undefined && next === last) return false;
    // Forgotten first: a draw that throws is tried again on the next answer.
    last = undefined;
    draw(payload);
    last = next;
    return true;
  }
  drawIfChanged.reset = function () {
    last = undefined;
  };
  return drawIfChanged;
}

// The polls that declared `inView`, each told when the app switches view.
const viewPolls = new Set();

// Call once from the app's view switch, after its state says the new view.
export function viewChanged() {
  viewPolls.forEach(function (onViewChange) { onViewChange(); });
}

// The spacing of an `inView` poll on a view that does not show its data.
const ELSEWHERE_MS = 30000;

// Poll `read` every `ms` after it settles, paused while the page is hidden.
// opts.activeWhile: a predicate; while it returns false no tick is armed.
// opts.inView: a predicate; while it returns false the spacing is
// opts.elsewhereMs (default 30 s). viewChanged() reads once on the way in.
// Returns { stop, kick }: stop() ends the poll for good, kick() reads now.
export function startPoll(read, ms, opts) {
  const activeWhile = (opts && opts.activeWhile) || null;
  const inView = (opts && opts.inView) || null;
  const elsewhereMs = Math.max(ms, (opts && opts.elsewhereMs) || ELSEWHERE_MS);
  let wasInView = inView === null || !!inView();
  let timer = null;
  let running = false;
  let stopped = false;

  function idle() {
    return stopped || document.hidden || (activeWhile !== null && !activeWhile());
  }

  function spacing() {
    if (inView === null) return ms;
    wasInView = !!inView();
    return wasInView ? ms : elsewhereMs;
  }

  function arm() {
    window.clearTimeout(timer);
    timer = idle() ? null : window.setTimeout(tick, spacing());
  }

  async function tick() {
    window.clearTimeout(timer);
    timer = null;
    if (idle()) return;
    running = true;
    try {
      await read();
    } catch (_) {
      // Each read reports its own failure; the poll just asks again later.
    } finally {
      running = false;
    }
    // Hidden mid-read: arm nothing; the return to the foreground reads.
    arm();
  }
  // An e2e fake clock names a poll by the read it runs.
  tick.pollSource = String(read);

  function onVisibility() {
    if (document.hidden) {
      window.clearTimeout(timer);
      timer = null;
    } else if (!running) {
      tick();
    }
  }
  document.addEventListener('visibilitychange', onVisibility);

  function onViewChange() {
    const now = !!inView();
    if (now === wasInView) return;
    wasInView = now;
    // A read already out arms the right spacing when it settles.
    if (running) return;
    if (now) tick();
    else arm();
  }
  if (inView !== null) viewPolls.add(onViewChange);
  arm();

  return {
    stop: function () {
      stopped = true;
      window.clearTimeout(timer);
      timer = null;
      document.removeEventListener('visibilitychange', onVisibility);
      viewPolls.delete(onViewChange);
    },
    kick: function () {
      if (!running) tick();
    },
  };
}
