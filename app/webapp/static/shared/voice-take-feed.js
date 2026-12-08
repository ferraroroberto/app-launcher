/* A recording take's audio from the first chunk, whatever the upload is doing.
 *
 * A take starts recording the moment the microphone is granted; the streamed
 * session it uploads into opens in the background and may answer seconds
 * later, or never. The feed holds the take's chunks in order until a sink
 * connects, hands it everything held, then passes each new chunk straight
 * through, so nothing recorded before the session opened is lost. A take whose
 * session never opens takes its held chunks back for one upload at the end.
 *
 * The timing records how long each step of a take took from the tap, so a slow
 * start names its step instead of being guessed at.
 *
 * No app imports: this file is the recorder core meant to move into the shared
 * scaffold component, and plain Node pins it (tests/js/shared/voice_take_feed.test.mjs).
 */

export function createTakeFeed() {
  let held = [];
  let sink = null;
  return {
    push: function (chunk) {
      if (sink) sink(chunk);
      else held.push(chunk);
    },
    // Sends everything held so far to `fn`, in order, then every later chunk.
    // Returns how many held chunks it flushed.
    connect: function (fn) {
      const flushed = held;
      held = [];
      sink = fn;
      flushed.forEach(fn);
      return flushed.length;
    },
    // The chunks held and not yet sent, handed over once; the feed is empty after.
    take: function () {
      const out = held;
      held = [];
      return out;
    },
  };
}

// Steps of one take, in the order they are reported.
const STEPS = ['mic', 'recording', 'pcm capture', 'first chunk', 'session'];

// Marks steps in ms since the tap; each step keeps its first mark. `line()` is
// the one log line of the take, steps never reached left out.
export function createTakeTiming(now) {
  const clock = now || function () { return performance.now(); };
  const t0 = clock();
  const marks = {};
  const notes = {};
  return {
    mark: function (step, note) {
      if (step in marks) return;
      marks[step] = Math.round(clock() - t0);
      if (note) notes[step] = note;
    },
    ms: function (step) { return step in marks ? marks[step] : null; },
    line: function () {
      const parts = STEPS.filter(function (s) { return s in marks; }).map(function (s) {
        return s + ' ' + marks[s] + ' ms' + (notes[s] ? ' (' + notes[s] + ')' : '');
      });
      return '[dictation] timing from tap: ' + (parts.join(', ') || 'no step reached');
    },
  };
}
