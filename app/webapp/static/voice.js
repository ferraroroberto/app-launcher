/* Shared voice dictation — one implementation, every mic.
 *
 * One module, many mics: the compose bar, the Board
 * dispatch bar and the shared composer (terminal, Chat, Board drawer) each mount a
 * `createDictation` instance on their own button + textarea. The recording
 * pipeline is unchanged from the compose-bar original: preferred flow is
 * *streamed* (create a voice session, POST audio chunks at a 1 s cadence,
 * subscribe to an SSE stream of rolling `partial` transcripts that revise
 * the dictated span live); on any streaming-setup failure it falls back to
 * the single-shot path (buffer the whole take, POST once to
 * /api/transcribe) so dictation degrades rather than breaks. Recording starts
 * as soon as the mic is granted; the session opens behind it and receives the
 * audio held meanwhile (the vendored recorder, _vendored/recorder). The `finish`
 * call is the source of truth either way. The transcript always lands in
 * the target textarea for review — never straight into a PTY or a dispatch.
 *
 * A tap while recording stops and transcribes; so does a pause in speech when
 * Settings > Voice turns the auto-stop on (voice-autostop.js). A tap while
 * the stopped take is still transcribing cancels it: its requests are aborted,
 * the button is at rest again at once with "Dictation cancelled", and whatever
 * text is already in the textarea stays. The voice-transcriber has no abort
 * route, so its server-side session is simply dropped.
 */

import { AuthRequiredError, apiFailToast, apiRaw, apiRawJson, toast, urlTicket } from './api.js';
import { icon } from './_vendored/icons/icons.js';
import { state } from './state.js';
import { readTerminalToken } from './webauthn.js';
import { trackFeature } from './settings/feature-track.js';
import { usage } from './usage.js';
import { syncTrackId, watchWithheldClick } from './shared/voice-tap.js';
import { watchMicLongPress } from './shared/voice-mic-picker.js';
import { attachMicNotice } from './_vendored/mic-notice/mic-notice.js';
import { REMOTE_MIC_HINT, inRemoteDesktopSession } from './voice-remote.js';
import { watchForPause } from './voice-autostop.js';
import { abandonPcm, closeQuietly, openPcmContext, startPcmCapture } from './shared/voice-pcm.js';
import { uploadForm } from './shared/voice-upload.js';
import { createRecorder } from './_vendored/recorder/recorder.js';

// A chunk upload that fails (network error or non-2xx) is retried this many
// times in all, backing off _CHUNK_RETRY_MS x attempt, before it is counted
// as lost. Chunks stay in order: the drain waits on each one.
const _CHUNK_ATTEMPTS = 3;
const _CHUNK_RETRY_MS = 500;

// The mic-button availability gate shared by every dictation mount point
// (compose bar, Board dispatch bar, Board drawer reply): the
// voice-transcriber must be configured server-side and the browser must
// support MediaRecorder.
export function voiceDictationAvailable() {
  return !!(state.status && state.status.voice_dictation) &&
    !!window.MediaRecorder;
}

// Only one mic can own the microphone at a time — starting a second
// instance while another records is refused, not silently hijacked.
let _activeInstance = null;


// Tiny "working" indicator: swap a button's label for a ticking
// elapsed-seconds timer so a blind background wait — OCR, single-shot
// transcribe, streamed finish — visibly shows progress instead of looking
// stuck. ``workingLabel`` defaults to the hourglass glyph; pass a richer
// label for wide buttons. Labels are HTML (the Lucide icon() markup rides
// them). Returns a stop() that restores ``restoreHtml``.
export function startWorkTimer(btn, restoreHtml, workingLabel) {
  const lbl = workingLabel || icon('hourglass') + ' ';
  const t0 = Date.now();
  btn.classList.add('working');
  function tick() {
    const s = Math.floor((Date.now() - t0) / 1000);
    btn.innerHTML = lbl + s + 's';
  }
  tick();
  const id = setInterval(tick, 500);
  return function stop() {
    clearInterval(id);
    btn.classList.remove('working');
    btn.innerHTML = restoreHtml;
  };
}

// One mic's mutable state, threaded through the module-level helpers below.
// The helpers read and write these fields instead of closing over locals, so
// each stays a small function of its own.
function newDictationState(opts) {
  return {
    button: opts.button,
    getTextarea: opts.getTextarea,
    onRender: opts.onRender || function () {},
    onStart: opts.onStart || function () {},
    onTranscript: opts.onTranscript || function () {},
    // Optional element the recorder's input name and no-sound banner render
    // into; without one a silent input is announced by a toast instead.
    noticeEl: opts.noticeEl || null,
    // Stops the live input-level watch of the take in progress, or null.
    levelStop: null,
    // The take's silence auto-stop watch ({ source, stop }), or null when the
    // setting is off or the level cannot be measured.
    pauseWatch: null,
    // The public object createDictation returns; the one-mic-at-a-time mutex
    // compares against it.
    api: null,
    // The vendored recorder (its state is idle, arming, recording or stopping);
    // set by createDictation once this state exists for its callbacks to close over.
    recorder: null,
    // The take's PCM capture (shared/voice-pcm.js): the audio context opened in
    // the tap, then the capture's promise; `streaming` once its chunks, not the
    // recorder's, feed the streamed session.
    pcm: { ctx: null, start: null, streaming: false },
    // True from the stop tap until the recorder's end handler runs: a tap in
    // that gap would start a second take, which the recorder refuses.
    stopping: false,
    // Set by dispose(): the background session open checks this after resuming
    // and bails out; the take's end handler checks it to skip finish/transcribe
    // for a caller that no longer wants this take. Reset at the top of every
    // startRecording(), so a disposed-while-idle instance can record again normally.
    aborted: false,
    // Streaming state. voiceSession is the upstream session id;
    // streaming flips true only once a session is created. The chunk queue
    // drains sequentially so chunks reach the session-host in order.
    voiceSession: null,
    streaming: false,
    voiceEvents: null,
    chunkQueue: [],
    // The drain in flight: one promise, settled only once the queue is
    // empty, so /finish can wait for the whole take. Must stay a promise,
    // not a boolean — a boolean lets a second caller (finishStreaming)
    // return at once while the first drain still has chunks queued, so
    // /finish would close the session before the tail of the take is sent.
    drain: null,
    // Chunks that could not be delivered even after retries, this take.
    chunksLost: 0,
    // The dictated span inside the textarea: [dictStart, dictStart+dictLen].
    // Each partial replaces exactly that span, preserving text typed before it.
    dictStart: 0,
    dictLen: 0,
    // True from the moment recording stops until the canonical transcript has
    // settled. A long dictation gives the finalize network round
    // trip a real window to still be in flight when the user taps Send; Send
    // reading+clearing the textarea mid-window raced the late
    // renderDictation() call, which writes into the tracked span with
    // ``setRangeText`` — on an already-cleared textarea that clamps to offset
    // 0, so the final transcript landed unsent instead of Send ever seeing it.
    finishing: false,
    // True from the tap until the recorder is actually capturing: the permission
    // prompt can take a moment, and no feedback then invites a second tap, which
    // would start a second recorder since the mutex above only refuses *another*
    // instance. While arming the button shows an hourglass and toggle() ignores taps.
    arming: false,
    // The button's own accessible label and title, put back when a busy state
    // (arming, or finalizing a take) ends.
    labelHeld: false,
    idleLabel: null,
    idleTitle: '',
    // One take's requests: the session create, the chunk uploads, the
    // finish and the single-shot transcribe all carry this signal, so a cancel
    // or a dispose aborts whatever is still in flight. New per take.
    takeCtrl: null,
    // The finalizing phase in progress, or null: `{ stopTimer }`. A cancel ends
    // it at once and clears this, so the aborted request's own settle, when it
    // comes back later, sees it is no longer current and touches nothing.
    finishOp: null,
    // True from a fallback-run tap until the click iOS may still send for the
    // same touch: that click is swallowed, logged as `mic.late-click`.
    lateClick: false,
    // The picked input `{ id, label }`, or null for the default; set at every start.
    pick: null,
    // A hold opened the picker: the tap fallback must not run that touch (voice-tap.js).
    micHeld: false,
  };
}

function holdLabel(d, text) {
  const button = d.button;
  if (!button) return;
  if (!d.labelHeld) {
    d.labelHeld = true;
    d.idleLabel = button.getAttribute('aria-label');
    d.idleTitle = button.title;
  }
  button.setAttribute('aria-busy', 'true');
  button.setAttribute('aria-label', text);
  button.title = text;
}

function releaseLabel(d) {
  const button = d.button;
  if (!button || !d.labelHeld) return;
  d.labelHeld = false;
  button.removeAttribute('aria-busy');
  if (d.idleLabel === null) button.removeAttribute('aria-label');
  else button.setAttribute('aria-label', d.idleLabel);
  button.title = d.idleTitle;
  d.idleLabel = null;
}

function setArmingUI(d) {
  const button = d.button;
  d.arming = true;
  syncTrackId(d);
  if (!button) return;
  holdLabel(d, 'Starting…');
  button.classList.add('arming');
  button.innerHTML = icon('hourglass');
}

function setRecordingUI(d, on) {
  const button = d.button;
  d.arming = false;
  syncTrackId(d);
  if (!button) return;
  if (button.classList.contains('arming')) {
    button.classList.remove('arming');
    releaseLabel(d);
  }
  button.classList.toggle('recording', on);
  button.setAttribute('aria-pressed', on ? 'true' : 'false');
  button.innerHTML = on ? icon('square') : icon('mic');
  button.title = on ? 'Stop recording' : 'Dictate (voice to text)';
}

// A take put text in the textarea: one feature use, and the owner's hook.
function dictationLanded(d) {
  trackFeature('feat.dictation');
  d.onTranscript();
}

// Replace the tracked dictation span with the latest transcript, leaving
// any text the user typed before the span untouched, and keep the caret /
// end in view.
function renderDictation(d, text) {
  const ta = d.getTextarea();
  ta.setRangeText(text, d.dictStart, d.dictStart + d.dictLen, 'end');
  d.dictLen = text.length;
  d.onRender();
}

function closeVoiceEvents(d) {
  // Also cancels a stream still waiting on its ticket.
  d.voiceEventsGen = (d.voiceEventsGen || 0) + 1;
  if (d.voiceEvents) {
    try { d.voiceEvents.close(); } catch (_) { /* best effort */ }
    d.voiceEvents = null;
  }
}

// POST one chunk, retrying a failure. A non-2xx answer must count as a
// failure too: api() throws only on 401, so without this check a 502 from
// a loaded proxy would count as delivered. Resolves true once the server
// accepted the chunk.
async function sendChunk(sid, blob, signal) {
  for (let attempt = 1; attempt <= _CHUNK_ATTEMPTS; attempt++) {
    if (signal.aborted) return false;
    try {
      const res = await apiRaw(
        '/api/transcribe/sessions/' + encodeURIComponent(sid) + '/chunk',
        { method: 'POST', terminalToken: readTerminalToken(), body: blob, signal: signal }
      );
      if (res.ok) return true;
      console.warn('dictation: chunk upload answered HTTP ' + res.status +
        ' (attempt ' + attempt + '/' + _CHUNK_ATTEMPTS + ')');
    } catch (exc) {
      if (exc instanceof AuthRequiredError || signal.aborted) return false;
      console.warn('dictation: chunk upload failed (attempt ' + attempt +
        '/' + _CHUNK_ATTEMPTS + ')', exc);
    }
    if (attempt < _CHUNK_ATTEMPTS) {
      await new Promise(function (r) { setTimeout(r, _CHUNK_RETRY_MS * attempt); });
    }
  }
  return false;
}

// Sequentially POST queued audio chunks so they reach the session-host in
// order (overlapping POSTs could interleave on the raw file). Every caller
// gets the same promise, which settles only when the queue is empty.
//
// Each POST carries everything queued so far, not one chunk: the
// recorder's chunks are consecutive slices of one byte stream, so joined
// they are still valid audio, in order. On 2026-09-25 a 1 s chunk took
// 3-5 s to upload under load; one chunk per request then fell further
// behind every second of speech, and at stop the rest of the take was
// still queued. Batched, a slow request simply carries more audio.
function drainChunks(d) {
  if (!d.drain) {
    const signal = d.takeCtrl.signal;
    d.drain = (async function () {
      try {
        while (d.chunkQueue.length && d.voiceSession && !signal.aborted) {
          const batch = d.chunkQueue.slice();
          const blob = batch.length === 1
            ? batch[0]
            : new Blob(batch, { type: batch[0].type });
          if (!(await sendChunk(d.voiceSession, blob, signal))) d.chunksLost += batch.length;
          d.chunkQueue.splice(0, batch.length);
        }
      } finally {
        // An aborted drain was already let go by dropFinishing(); clearing
        // d.drain now could drop the next take's.
        if (!signal.aborted) d.drain = null;
      }
    })();
  }
  return d.drain;
}

// The new streamed session's id, or null on any failure: the take then
// stays on the buffered single-shot path.
async function openStreamSession(signal) {
  try {
    const res = await apiRaw('/api/transcribe/sessions', {
      method: 'POST', terminalToken: readTerminalToken(), signal: signal,
    });
    if (!res.ok) return null;
    const body = await res.json().catch(function () { return null; });
    return (body && body.session_id) || null;
  } catch (_) {
    return null;
  }
}

// Queues one chunk of a streamed take for upload, in order.
function queueChunk(d, blob) {
  if (d.aborted) return;
  d.chunkQueue.push(blob);
  drainChunks(d);
}

// The recorder's transport hook: opens the take's streamed session while it
// already records, never on the tap's path. Once open, the take streams: the
// PCM capture (which holds its samples since the take began) or the recorder
// chunks the recorder held go up first, in order. A stop, cancel or dispose
// before then aborts `signal` and the take goes up as one upload; the
// voice-transcriber has no abort route, so a session that opened too late is
// simply dropped. Resolves the chunk sink, or null for the single upload.
async function openTakeSession(d, signal) {
  const sid = await openStreamSession(signal);
  if (!sid) return null;
  const capture = d.pcm.start ? await d.pcm.start.catch(function () { return null; }) : null;
  // Nothing awaits between this check and the return, so the recorder cannot
  // drop the answer after the fields below are set.
  if (signal.aborted || d.aborted) return null;
  d.voiceSession = sid;
  d.streaming = true;
  startStreamedSpan(d);
  const sink = function (blob) { queueChunk(d, blob); };
  if (!capture) return sink;
  // The capture's WAV stands in for the recorder's container from here: the
  // recorder's own chunks go nowhere.
  d.pcm.streaming = true;
  capture.streamTo(sink);
  return function () { /* the PCM capture feeds the session */ };
}

// Anchor the dictation span at the caret (after a separator space when
// the textarea already has trailing content), then stream partials in.
function startStreamedSpan(d) {
  const ta = d.getTextarea();
  const before = ta.value.slice(0, ta.selectionStart);
  const sep = (before && !/\s$/.test(before)) ? ' ' : '';
  ta.setRangeText(sep, ta.selectionStart, ta.selectionEnd, 'end');
  d.dictStart = ta.selectionStart;
  d.dictLen = 0;
  openVoiceEvents(d);
}

// EventSource can't set headers, so the SSE URL carries a single-use ticket
// that also stands in for the passkey token. The partials are a nicety:
// /finish returns the transcript, so a stream that fails to open is dropped.
async function openVoiceEvents(d) {
  closeVoiceEvents(d);
  const gen = d.voiceEventsGen;
  const path = '/api/transcribe/sessions/' + encodeURIComponent(d.voiceSession) + '/events';
  let ticket;
  try {
    ticket = await urlTicket(path, readTerminalToken());
  } catch (exc) {
    console.warn('[dictation] live partials unavailable', exc);
    return;
  }
  if (gen !== d.voiceEventsGen) return;
  try {
    d.voiceEvents = new EventSource(path + (ticket ? '?ticket=' + encodeURIComponent(ticket) : ''));
    d.voiceEvents.addEventListener('partial', function (ev) {
      try {
        const data = JSON.parse(ev.data);
        if (typeof data.transcript === 'string') renderDictation(d, data.transcript);
      } catch (_) { /* ignore a malformed frame */ }
    });
    // `final` also arrives via /finish's return value; closing here is
    // harmless — finish() is the source of truth.
    d.voiceEvents.addEventListener('final', function () { closeVoiceEvents(d); });
  } catch (_) { d.voiceEvents = null; }
}

// The recorder's input line ("Mic: AirPods"), the live level strip and, when the
// input carries no sound, the warning under them are the vendored mic-notice,
// mounted in d.noticeEl. With none mounted it runs in a detached container
// (the reader still serves the verdict) and only the warning's news survives,
// as a toast. One reader on the stream the recorder already holds flags a dead
// route within seconds, not at finish.
function watchTakeLevel(d, stream) {
  d.levelStop = attachMicNotice(d.noticeEl || document.createElement('div'), stream, {
    source: d.pauseWatch ? d.pauseWatch.source : undefined,
    onSilent: function (text) {
      console.info('[dictation] no sound from the input after the first seconds');
      if (!d.noticeEl) toast(text, 'error', { icon: 'mic' });
      try { if (navigator.vibrate) navigator.vibrate([200, 100, 200]); } catch (_) { /* no haptic */ }
    },
  });
}

function clearInputNotice(d) {
  if (d.levelStop) { d.levelStop(); d.levelStop = null; }
  if (d.pauseWatch) { d.pauseWatch.stop(); d.pauseWatch = null; }
}

// Settings > Voice: the quiet that ends a take, in ms; 0 when it is off.
function autoStopMs() {
  const seconds = state.config && state.config.dictation_auto_stop_seconds;
  return typeof seconds === 'number' && seconds > 0 ? seconds * 1000 : 0;
}

// Start the take's pause watch when the setting is on. A short buzz on the
// stop tells a phone user the mic let go without looking at it.
function watchTakePause(d, stream) {
  const pauseMs = autoStopMs();
  if (!pauseMs) return;
  d.pauseWatch = watchForPause(stream, pauseMs, function () {
    if (d.recorder.state !== 'recording') return;
    console.info('[dictation] auto-stop: ' + pauseMs / 1000 + ' s of quiet after speech');
    usage.track('mic.auto-stop');
    try { if (navigator.vibrate) navigator.vibrate(60); } catch (_) { /* no haptic */ }
    stopRecording(d);
  });
  if (!d.pauseWatch) console.info('[dictation] auto-stop off for this take: the input level cannot be measured');
}

// Releases the take's audio context when no capture will use it.
function dropPcm(d) { closeQuietly(d.pcm.ctx); d.pcm.ctx = null; }

// The recorder started: the mic is granted and the take records. Everything
// here reads the stream the recorder holds, so none of it delays the capture.
function takeRecording(d, stream) {
  d.pcm.start = startPcmCapture(d.pcm.ctx, stream);
  d.pcm.ctx = null;
  d.pcm.streaming = false;
  // The capture keeps samples only once its context runs, so its lag behind
  // the recorder is audio the WAV lacks: logged, so it is measured.
  const timing = d.recorder.timing;
  d.pcm.start.then(function (capture) {
    if (!capture) return;
    timing.mark('pcm capture');
    console.info('[dictation] PCM capture running ' + timing.ms('pcm capture') + ' ms from tap');
  }, function () { /* logged by the capture */ });
  setRecordingUI(d, true);
  logTakeSource(d, stream);
  watchTakePause(d, stream);
  watchTakeLevel(d, stream);
}

// One line per take naming the input it records from, so a wrong-mic report
// can be read off the console.
function logTakeSource(d, stream) {
  const track = stream.getAudioTracks ? stream.getAudioTracks()[0] : null;
  const name = (track && track.label) || (d.pick && d.pick.label) || 'unnamed input';
  console.info('[dictation] source: ' + name + (d.pick ? ' (picked)' : ' (default)'));
}

// A picked microphone that is no longer there (a headset unplugged between the
// pick and the grant) is refused with one of these.
function pickedMicGone(d, exc) {
  return !!d.pick && !!exc && (exc.name === 'OverconstrainedError' || exc.name === 'NotFoundError');
}

// The mic or the recorder could not start; the recorder is ready for the next tap.
async function takeFailed(d, exc, stage) {
  if (_activeInstance === d.api) _activeInstance = null;
  dropPcm(d);
  setRecordingUI(d, false);
  if (stage === 'mic' && pickedMicGone(d, exc)) {
    console.info('[dictation] the picked microphone is gone (' + exc.name + '): recording from the default');
    toast('That microphone is gone: recording from the default one', undefined, { icon: 'mic' });
    startRecording(d);
    return;
  }
  if (stage === 'recorder') {
    apiFailToast('Recorder failed', exc);
    return;
  }
  // No device at all is what a Remote Desktop session without a redirected
  // mic reports; any other refusal (permission, in use) keeps its own text.
  if (exc && exc.name === 'NotFoundError' && (await inRemoteDesktopSession())) {
    toast(REMOTE_MIC_HINT, 'error', { ms: 9000 });
  } else {
    apiFailToast('Microphone unavailable', exc);
  }
}

// The take is over and the mic already released: finish the streamed session,
// upload the buffered take, or drop it (a cancel, or a dispose).
function takeEnded(d, end) {
  d.stopping = false;
  const pcm = d.pcm.start;
  const pcmStreaming = d.pcm.streaming;
  d.pcm.start = null;
  d.pcm.streaming = false;
  dropPcm(d);
  clearInputNotice(d);
  setRecordingUI(d, false);
  if (_activeInstance === d.api) _activeInstance = null;
  if (end.reason === 'cancel' || d.aborted) {
    // dispose() ended the take: it is abandoned, not just paused.
    closeVoiceEvents(d);
    d.voiceSession = null;
    d.streaming = false;
    abandonPcm(pcm);
    return;
  }
  if (end.streamed) {
    finishStreaming(d, pcmStreaming ? pcm : null);
  } else if (end.blob) {
    sendBufferedRecording(d, end.blob, pcm);
  } else {
    abandonPcm(pcm);
  }
}

// One recorder per mic: the vendored core owns the mic grant, the slicing, the
// held chunks and the release; this file owns the transport and the UI.
function makeRecorder(d) {
  return createRecorder({
    // Read when the take asks for the mic, so a picked input applies to that take only.
    get constraints() {
      return d.pick ? { audio: { deviceId: { exact: d.pick.id } } } : null;
    },
    openSession: function (signal) { return openTakeSession(d, signal); },
    onRecording: function (rec) { takeRecording(d, rec.stream); },
    onEnd: function (end) { takeEnded(d, end); },
    onError: function (exc, stage) { takeFailed(d, exc, stage); },
  });
}

function startRecording(d, pick) {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia ||
      !window.MediaRecorder) {
    console.info('[dictation] tap ignored: this browser cannot record');
    toast('Recording not supported on this browser', 'error');
    return;
  }
  if (_activeInstance && _activeInstance !== d.api) {
    console.info('[dictation] tap ignored: another dictation holds the mic');
    toast('Another dictation is already recording', 'error');
    return;
  }
  // Claim synchronously, before the recorder's first `await` — otherwise two
  // taps (e.g. dispatch-bar mic then a drawer reply-box mic) can both read
  // _activeInstance as falsy before either's getUserMedia() promise
  // settles, and both proceed. Released when the take ends or fails.
  _activeInstance = d.api;
  d.aborted = false;
  d.pick = pick || null;
  d.takeCtrl = new AbortController();
  d.chunkQueue = [];
  d.drain = null;
  d.chunksLost = 0;
  d.voiceSession = null;
  d.streaming = false;
  setArmingUI(d);
  d.onStart();
  // iOS starts an audio context only from the tap's own turn, so before any await.
  d.pcm.ctx = openPcmContext();
  // The permission prompt is the one wait between the tap and recording:
  // nothing after it awaits the network or the audio context.
  d.recorder.start();
}

function stopRecording(d) {
  // Set first: a recorder may end the take from inside stop(), which clears it.
  const wasStopping = d.stopping;
  d.stopping = true;
  if (d.recorder.stop()) return;
  d.stopping = wasStopping;
  // Nothing recording: put the button at rest, unless the mic is still arming.
  if (!d.arming) setRecordingUI(d, false);
}

// The finalizing phase: from stop until the transcript has settled. The
// button stays tappable — a tap now cancels — so it is aria-busy
// with a Cancel label, never `disabled`: iOS fires no tap on a disabled
// button, so a `disabled` button would strand a hung request for good
// with no way to cancel it.
function beginFinishing(d) {
  d.finishing = true;
  holdLabel(d, 'Cancel dictation');
  d.finishOp = { stopTimer: startWorkTimer(d.button, icon('mic')) };
  syncTrackId(d);
  return d.finishOp;
}

// Back to rest, once per phase. False when `op` was already ended (by a
// cancel or a dispose) — the caller's late settle then does nothing.
function endFinishing(d, op) {
  if (d.finishOp !== op) return false;
  d.finishOp = null;
  d.finishing = false;
  syncTrackId(d);
  op.stopTimer();
  releaseLabel(d);
  return true;
}

// Abandon a stopped take still finalizing: abort its requests, stop partials
// landing in the textarea and put the button at rest now, not whenever the
// aborted request comes back. Text already in the textarea stays. Returns
// whether a take was finalizing.
function dropFinishing(d) {
  const op = d.finishOp;
  if (!op) return false;
  if (d.takeCtrl) d.takeCtrl.abort();
  d.chunkQueue = [];
  d.drain = null;
  closeVoiceEvents(d);
  d.voiceSession = null;
  d.streaming = false;
  endFinishing(d, op);
  return true;
}

// Streamed stop: flush remaining chunks, ask the voice-transcriber
// for the canonical transcript, settle the dictated span, tear down.
async function finishStreaming(d, pcm) {
  const sid = d.voiceSession;
  const signal = d.takeCtrl.signal;
  const op = beginFinishing(d);
  // A dispose() or a cancel that lands mid-finalize: the
  // caller has moved on (a torn-down compose bar, a collapsed drawer, a
  // retry), so a late transcript must not be written into whatever textarea
  // getTextarea() now resolves to.
  const gone = function () { return d.aborted || d.finishOp !== op; };
  try {
    // The capture's last partial second joins the queue when it stops; a
    // recorder-fed take already has its last chunk (the flush on stop) queued.
    if (pcm) {
      await pcm.then(function (capture) { return capture && capture.stop(); })
        .catch(function (exc) { console.warn('[dictation] PCM capture did not stop cleanly', exc); });
    }
    // Wait until the last chunk and every one before it reached the server.
    await drainChunks(d);
    if (gone()) return;
    const body = await apiRawJson(
      '/api/transcribe/sessions/' + encodeURIComponent(sid) + '/finish',
      { method: 'POST', terminalToken: readTerminalToken(), signal: signal }
    );
    if (gone()) {
      // no-op
    } else if (body && body.silent) {
      // Nothing heard — drop the empty span we anchored.
      renderDictation(d, '');
      toast('Nothing heard — silent recording', undefined, { icon: 'mic' });
    } else if (body && typeof body.transcript === 'string') {
      renderDictation(d, body.transcript);
      if (body.transcript) dictationLanded(d);
      if (d.chunksLost) {
        // Distinct from a failed transcription: the text is there, but
        // part of the take never reached the transcriber.
        toast('Transcribed, but ' + d.chunksLost + ' s of audio could not be ' +
          'uploaded — the text may be missing words.', 'error', { icon: 'mic' });
      } else {
        toast('Transcribed — review, then tap Send.', 'good', { icon: 'mic' });
      }
    }
    if (!gone()) d.getTextarea().focus();
  } catch (exc) {
    if (!gone()) apiFailToast('Transcription failed', exc);
  } finally {
    // A cancelled phase was torn down by dropFinishing(); a new take may
    // own the session fields by now.
    if (d.finishOp === op) {
      closeVoiceEvents(d);
      d.voiceSession = null;
      d.streaming = false;
      endFinishing(d, op);
    }
  }
}

// Single-shot fallback: the whole take in one POST to /api/transcribe.
async function sendBufferedRecording(d, blob, pcm) {
  const signal = d.takeCtrl.signal;
  const op = beginFinishing(d);
  // A dispose() or a cancel that lands mid-request must not
  // write a late transcript into whatever textarea getTextarea() now
  // resolves to.
  const gone = function () { return d.aborted || d.finishOp !== op; };
  try {
    const fd = await uploadForm(blob, pcm);
    if (gone()) return;
    const body = await apiRawJson('/api/transcribe', {
      method: 'POST', terminalToken: readTerminalToken(), body: fd, signal: signal,
    });
    if (gone()) return;
    const text = body && body.transcript;
    if (body && body.silent) {
      toast('Nothing heard — silent recording', undefined, { icon: 'mic' });
      return;
    }
    if (!text) {
      toast('No transcript returned', undefined, { icon: 'mic' });
      return;
    }
    // Insert at the caret with a leading space when the textarea already
    // has trailing content, so dictation appends cleanly to typed text.
    const ta = d.getTextarea();
    const before = ta.value.slice(0, ta.selectionStart);
    const sep = (before && !/\s$/.test(before)) ? ' ' : '';
    ta.setRangeText(sep + text, ta.selectionStart, ta.selectionEnd, 'end');
    d.onRender();
    dictationLanded(d);
    ta.focus();
    toast('Transcribed — review, then tap Send.', 'good', { icon: 'mic' });
  } catch (exc) {
    if (!gone()) apiFailToast('Transcription failed', exc);
  } finally {
    endFinishing(d, op);
  }
}

// Force-stop + release the mic and abandon this take, for a caller that
// is tearing the mount point down rather than just closing the bar
// — e.g. leaving the terminal, or a Board drawer collapsing
// out from under a per-render dictation instance. Unlike `stop`, which
// still runs finish/transcribe to settle the result into the textarea,
// `dispose` guarantees the mic and the app-wide `_activeInstance` mutex
// are released even mid-permission-prompt or mid-finalize, and drops the
// in-flight result instead of writing it into a textarea nobody owns
// anymore. Safe to call when idle (no-op beyond flipping `aborted`,
// which the next `startRecording()` clears) and safe to call more than
// once.
function disposeDictation(d) {
  d.aborted = true;
  // Abort the take's requests too: nothing will read their answers.
  if (d.takeCtrl) d.takeCtrl.abort();
  const recording = d.recorder.state === 'recording';
  // The recorder's end handler releases the mic and, seeing aborted, skips
  // finish/transcribe. A cancel during the permission prompt hands the late
  // grant straight back, so the button is put at rest below without waiting.
  d.recorder.cancel();
  if (recording) return;
  // Not actively recording: release what was already claimed — the mutex, and
  // an already-stopped take still awaiting its finalize network round trip.
  if (_activeInstance === d.api) _activeInstance = null;
  dropFinishing(d);
  closeVoiceEvents(d);
  setRecordingUI(d, false);
}

function toggleDictation(d) {
  // one info line per tap saying what it did. A report of "the mic
  // needed two taps" then reads off the device console: no line means the
  // tap never reached us (touch/layout), "ignored"/"cancelled" means the
  // state swallowed it, "start" means we did begin.
  if (d.arming) {
    console.info('[dictation] tap ignored: the mic is still arming');
    return;
  }
  // A tap while the stopped take is still transcribing cancels it.
  if (dropFinishing(d)) {
    console.info('[dictation] tap cancelled the take that was still finalizing');
    toast('Dictation cancelled', undefined, { icon: 'mic' });
    return;
  }
  if (d.recorder.state === 'recording') {
    console.info('[dictation] tap: stop recording');
    stopRecording(d);
  } else if (d.stopping) {
    console.info('[dictation] tap ignored: the take is still stopping');
  } else {
    console.info('[dictation] tap: start recording');
    startRecording(d);
  }
}

/* One dictation mic bound to one button + one target textarea.
 *
 *   createDictation({
 *     button:      the 🎤 <button> (UI state is handled here),
 *     getTextarea: () => the target <textarea> (a getter, because drawer
 *                  reply boxes are built per render),
 *     onRender:    optional — called after each transcript render (the
 *                  compose bar re-grows its textarea),
 *     onStart:     optional — called when recording starts (the compose
 *                  bar silences an in-flight read-aloud),
 *     onTranscript: optional — called when a take put text in the textarea,
 *     noticeEl:    optional — element that shows the input name and the
 *                  no-sound banner while recording,
 *   }) → { toggle, stop, dispose, isRecording, isBusy }
 */
export function createDictation(opts) {
  const d = newDictationState(opts);
  d.recorder = makeRecorder(d);
  syncTrackId(d);
  if (d.button) {
    watchWithheldClick(d, toggleDictation);
    watchMicLongPress(d.button, {
      canPick: function () {
        return !d.arming && !d.stopping && !d.finishing && !d.api.isRecording();
      },
      start: function (pick) {
        console.info('[dictation] hold: start recording');
        startRecording(d, pick);
      },
      held: function (on) { d.micHeld = on; },
    });
  }
  d.api = {
    toggle: function () { toggleDictation(d); },
    stop: function () { stopRecording(d); },
    dispose: function () { disposeDictation(d); },
    isRecording: function () { return d.recorder.state === 'recording'; },
    // True while actively recording OR while a stopped take is still
    // finalizing — the window a caller like Send must not race.
    isBusy: function () {
      return d.recorder.state === 'recording' || d.finishing;
    },
  };
  return d.api;
}
