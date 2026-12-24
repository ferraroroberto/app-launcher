# `recorder` — the tap-to-record core

The one recorder behind every dictation button. A take starts recording the moment the microphone is granted; the upload or streaming session it feeds opens in the background and the audio recorded meanwhile is held, in order, and sent first once the session connects. Nothing the app's transport does sits between the tap and the first captured audio, whatever the speech backend's speed. Normalized from the take feed and take timing of the fastest shipped dictation (tap to recording is the mic grant and nothing else). No markup, no styles, no imports: it runs under plain Node.

## Files

| File | Role |
| --- | --- |
| `recorder.js` | `createRecorder(opts)`, the take feed `createTakeFeed()`, the per-take `createTakeTiming(now?)` and `pickAudioMime(MediaRecorder?)`. |

## How to vendor

1. Copy this `recorder/` folder **verbatim** into your app's static dir (`app/webapp/static/_vendored/controls/recorder/`). Do **not** edit the file per-app.
2. Declare it in `.fleet.toml` `[vendored]` so `/propagate-vendored` finds it.
3. Import it and pass the app's transport and UI as callbacks:
   ```js
   import { createRecorder } from './_vendored/controls/recorder/recorder.js';

   const rec = createRecorder({
     // The app's transport. Runs behind the recording, never on the tap's path.
     openSession: async (signal) => {
       const id = await openServerSession(signal);        // null/throw = no session
       return id ? (chunk) => queueUpload(id, chunk) : null;
     },
     onRecording: ({ stream }) => { showRecordingUi(stream); },  // wave, notice, button
     onEnd: ({ reason, streamed, blob }) => {                    // the mic is already released
       hideRecordingUi();
       if (reason !== 'stop') return;
       if (streamed) finishSession();
       else if (blob) uploadOnce(blob);
     },
     onError: (exc, stage) => toastFailure(stage, exc),          // 'mic' | 'recorder'
   });

   button.addEventListener('click', () => (rec.state === 'recording' ? rec.stop() : rec.start()));
   ```

## Contract

- **`start()`** resolves `true` once the recorder runs, which is the moment the mic is granted: it never waits for `openSession`. It resolves `false` when it is refused (a take is already running), when the mic or the recorder fails (`onError` runs first), or when the take was cancelled while the permission prompt was up (the late grant is released unused). Call it inside the tap's own turn.
- **`openSession(signal)`** resolves a function that takes one `Blob` chunk, or `null` for no session (a throw counts as `null`). Once it resolves a sink, every chunk held so far is passed to it in order, then each new one as it is recorded. A stop or cancel before it answers aborts `signal`; an answer that arrives later is dropped, so the take goes up as one upload. Leave it out for a recorder that only ever uploads once.
- **`onEnd({ reason, streamed, blob, timing })`** runs once per take, after the mic is released. `reason` is `'stop'` or `'cancel'`. `streamed` says a session connected, so the audio already went to its sink and the app finishes the session. `blob` is the whole take for the single upload: only on a `'stop'` that never streamed and recorded something, typed with the recorder's real MIME. A cancel carries neither audio nor a blob.
- **`stop()`** ends the take and hands it over; **`cancel()`** ends it and drops the audio. Both return `false` and do nothing when there is nothing to end, and `stop()` is ignored while the permission prompt is up. A second tap never opens a second take or releases the mic twice.
- **The mic is released on every path**: stop, cancel, a device that ends the recording itself, a recorder that cannot be built, a late grant.
- **Chunks are always sliced** (`chunkMs`, default 1000), so chunks recorded before the session opens are held and sent once it does, and joined they are still one take for the single upload.
- **Timing.** One `[dictation] timing from tap: mic 40 ms, recording 45 ms, first chunk 1052 ms, session 380 ms (streamed)` line is logged per take (`log`, default `console.info`); a slow start names its step. Each step keeps its first mark.

### Options

| Option | Default | Meaning |
| --- | --- | --- |
| `openSession` | none | The app's transport, above. |
| `onRecording` | none | The take is recording; `{ stream, mime }`. Show the recording state here. |
| `onEnd` | none | The take is over, above. |
| `onError` | none | `(exc, stage)`; `stage` is `'mic'` or `'recorder'`. The recorder is ready for the next tap. |
| `chunkMs` | `1000` | The recorder's slice length. |
| `mime` | `pickAudioMime()` | A MIME type, or `''` to let the browser choose. |
| `constraints` | `{ audio: true }` | Passed to `getUserMedia`. |
| `log` | `console.info` | Receives the timing line. |
| `now` | `performance.now` | The clock the timing reads. |
| `env` | globals | `{ mediaDevices, MediaRecorder }`, a seam for tests. |

`rec.state` is `'idle'`, `'arming'` (permission prompt up), `'recording'` or `'stopping'`; `rec.stream` and `rec.timing` are the running take's, or `null`.

## What stays the app's

The transport (the session open, the chunk upload and its retries, the finish call, partial transcripts), the recording UI, and any measurement of the stream (`rec-wave` and `mic-notice` attach to the `stream` in `onRecording`). A capture the app builds from the same stream, such as a PCM capture to stream a WAV, is its own to start from `onRecording` and hand over inside `openSession`.

## Required design tokens

None.

## Don't diverge

`recorder.js` is vendored verbatim — to change the contract, change it **here in `project-scaffolding`** and re-vendor downstream. An app with its own recorder start code is drifting from the fastest path; adopt this one. Streamlit POC spikes are exempt.
