/* The tap-to-record core every dictation button shares.
 *
 * A take records the moment the microphone is granted. The upload or streaming
 * session it feeds opens in the background, behind the recording, and may
 * answer seconds later or never; the audio recorded meanwhile is held in order
 * and sent first once the session connects, and goes up as one upload when it
 * does not. Nothing the app's transport does sits between the tap and the
 * first captured audio. The mic is released on every way a take ends.
 *
 * The transport is the app's: `openSession(signal)` resolves a function that
 * takes one chunk, or null for the single upload. This file never touches the
 * network, the page or a button, so it runs under plain Node.
 */

// The recorder MIME ladder: iOS Safari usually offers only audio/mp4, every
// other browser audio/webm. The server sniffs the real container, so a truthful
// label is all that matters. '' lets the browser choose.
const MIME_LADDER = [
  'audio/webm;codecs=opus',
  'audio/webm',
  'audio/mp4;codecs=mp4a.40.2',
  'audio/mp4',
];

export function pickAudioMime(MR) {
  const Rec = MR || globalThis.MediaRecorder;
  if (!Rec || !Rec.isTypeSupported) return '';
  for (let i = 0; i < MIME_LADDER.length; i++) {
    if (Rec.isTypeSupported(MIME_LADDER[i])) return MIME_LADDER[i];
  }
  return '';
}

// A take's chunks from the first one, whatever the upload is doing. It holds
// them in order until a sink connects, hands it everything held, then passes
// each new chunk straight through. A take whose sink never connects takes its
// held chunks back for one upload at the end.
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
const STEPS = ['mic', 'recording', 'first chunk', 'session'];

// Marks steps in ms since the tap; each step keeps its first mark, so a slow
// start names its step instead of being guessed at. `line()` is the one log
// line of the take, steps never reached left out.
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

const DEFAULT_CHUNK_MS = 1000;

// The recorder's states: idle -> arming (mic prompt up) -> recording -> stopping -> idle.
const STATE = Object.freeze({
  IDLE: 'idle', ARMING: 'arming', RECORDING: 'recording', STOPPING: 'stopping',
});

function releaseStream(stream) {
  stream.getTracks().forEach(function (tr) { tr.stop(); });
}

function getUserMedia(env, constraints) {
  const md = env.mediaDevices || (globalThis.navigator && globalThis.navigator.mediaDevices);
  if (!md || !md.getUserMedia) return Promise.reject(new Error('This browser cannot record'));
  return md.getUserMedia(constraints);
}

function newTake(now) {
  return {
    timing: createTakeTiming(now), feed: createTakeFeed(), stream: null,
    recorder: null, mime: '', streamed: false, connectCtrl: null, cancelled: false,
  };
}

// Opens the session behind the recording. A stop, cancel or failure before it
// answers leaves the take on the single upload, and an answer that arrives
// after that is dropped.
async function connectSession(t, openSession) {
  const op = new AbortController();
  t.connectCtrl = op;
  let sink = null;
  try {
    sink = await openSession(op.signal);
  } catch (_) {
    sink = null;
  }
  if (t.connectCtrl !== op) return;
  t.connectCtrl = null;
  if (!sink) {
    t.timing.mark('session', 'none, single upload');
    return;
  }
  t.streamed = true;
  t.timing.mark('session', 'streamed');
  t.feed.connect(sink);
}

// Releases the mic and settles the take: its audio as the single upload's blob
// (a stop that never streamed), or dropped (a cancel, or a take a session has).
function settleTake(t, reason, log) {
  if (t.connectCtrl) {
    t.timing.mark('session', 'still opening at the stop, single upload');
    t.connectCtrl.abort();
    t.connectCtrl = null;
  }
  log(t.timing.line());
  releaseStream(t.stream);
  const held = t.feed.take();
  let blob = null;
  if (reason === 'stop' && !t.streamed && held.length) {
    const type = (t.recorder && t.recorder.mimeType) || t.mime || 'audio/webm';
    blob = new Blob(held, { type: type });
    if (!blob.size) blob = null;
  }
  return { reason: reason, streamed: t.streamed, blob: blob, timing: t.timing };
}

// The MediaRecorder on the granted stream, feeding the take; null when the
// browser cannot build one. Always sliced: the chunks recorded while the
// session opens are held and sent once it does, and joined they are still one
// take for the single upload.
function buildRecorder(t, o, env, onStop) {
  t.mime = o.mime !== undefined ? o.mime : pickAudioMime(env.MediaRecorder);
  const Rec = env.MediaRecorder || globalThis.MediaRecorder;
  const rec = t.mime ? new Rec(t.stream, { mimeType: t.mime }) : new Rec(t.stream);
  rec.addEventListener('dataavailable', function (ev) {
    if (!ev.data || !ev.data.size) return;
    t.timing.mark('first chunk');
    t.feed.push(ev.data);
  });
  rec.addEventListener('stop', onStop);
  t.recorder = rec;
  return rec;
}

// Asks for the mic and starts the recorder the moment it is granted. The
// permission prompt is the one wait between the tap and recording: nothing
// after it awaits the network or the audio context. Resolves kind 'recording',
// 'cancel' (cancelled while the prompt was up: only the grant to hand back)
// or 'error' with the failing stage.
async function openTake(t, o, env, onStop) {
  try {
    t.stream = await getUserMedia(env, o.constraints || { audio: true });
  } catch (exc) {
    return { kind: 'error', exc: exc, stage: 'mic' };
  }
  t.timing.mark('mic');
  if (t.cancelled) return { kind: 'cancel' };
  let rec;
  try {
    rec = buildRecorder(t, o, env, onStop);
  } catch (exc) {
    releaseStream(t.stream);
    return { kind: 'error', exc: exc, stage: 'recorder' };
  }
  rec.start(o.chunkMs || DEFAULT_CHUNK_MS);
  t.timing.mark('recording');
  return { kind: 'recording' };
}

// One take at a time per recorder: `start()` while a take is running is
// refused, `stop()` and `cancel()` while idle do nothing, so a double tap
// cannot open a second take or release one twice.
//
//   const rec = createRecorder({
//     openSession: async (signal) => sink | null,   // the app's transport
//     onRecording: ({ stream, mime }) => {},        // recording UI on
//     onEnd: ({ reason, streamed, blob, timing }) => {},  // mic already released
//     onError: (exc, stage) => {},                  // stage: 'mic' | 'recorder'
//   });
//   rec.start();   // true once recording; false if refused or ended while arming
//   rec.stop();    // end the take and hand it over
//   rec.cancel();  // end the take and drop its audio
//
// `onEnd` runs once per take, after the mic is released. `reason` is 'stop' or
// 'cancel'; `streamed` says a session had connected, so the held audio already
// went to it; `blob` is the whole take for the single upload, only on a 'stop'
// that never streamed and recorded something.
export function createRecorder(opts) {
  const o = opts || {};
  const env = o.env || {};
  const log = o.log || function (msg) { console.info(msg); };
  const noop = function () {};
  const onRecording = o.onRecording || noop;
  const onEnd = o.onEnd || noop;
  const onError = o.onError || noop;

  let state = STATE.IDLE;
  let take = null;

  function end(t, reason) {
    const result = settleTake(t, reason, log);
    state = STATE.IDLE;
    take = null;
    onEnd(result);
  }

  function fail(exc, stage) {
    state = STATE.IDLE;
    take = null;
    onError(exc, stage);
    return false;
  }

  async function start() {
    if (state !== STATE.IDLE) {
      log('[dictation] tap ignored: a take is already running');
      return false;
    }
    const t = newTake(o.now);
    take = t;
    state = STATE.ARMING;
    const opened = await openTake(t, o, env, function () { end(t, t.cancelled ? 'cancel' : 'stop'); });
    if (opened.kind === 'cancel') {
      end(t, 'cancel');
      return false;
    }
    if (opened.kind === 'error') return fail(opened.exc, opened.stage);
    state = STATE.RECORDING;
    onRecording({ stream: t.stream, mime: t.mime });
    if (o.openSession) connectSession(t, o.openSession);
    return true;
  }

  function stop() {
    if (state !== STATE.RECORDING) return false;
    state = STATE.STOPPING;
    take.recorder.stop();
    return true;
  }

  function cancel() {
    if (state === STATE.ARMING) {
      take.cancelled = true;
      return true;
    }
    if (state !== STATE.RECORDING) return false;
    take.cancelled = true;
    state = STATE.STOPPING;
    take.recorder.stop();
    return true;
  }

  return {
    start: start,
    stop: stop,
    cancel: cancel,
    get state() { return state; },
    get stream() { return take ? take.stream : null; },
    get timing() { return take ? take.timing : null; },
  };
}
