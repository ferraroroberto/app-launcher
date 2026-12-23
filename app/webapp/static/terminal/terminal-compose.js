/* The live terminal's composer transport (split off terminal.js; the composer itself lives in composer.js).
 *
 * composer.js owns the surface — textarea, mic, keys, image menu, OCR tray,
 * send — and knows nothing about sessions. This module is the terminal's
 * binding of it: ➤ Send forwards the buffered text over the PTY WebSocket,
 * then a submitting \r as a SEPARATE WS frame (sendSubmit); attach
 * uploads through the session-host's inline image route and hands the
 * composer the stored path; the ⌨ D-pad writes escape bytes down the same
 * `input` channel. The compose bar was born here as a normal
 * <textarea> with default predictive/autocorrect so iOS/Android keyboards
 * offer suggestions — which they can't inside xterm's per-keystroke-wiped
 * helper textarea — and it is always docked: no ✏️ toggle, the
 * PC mirror window is the only place it hides (terminal.js).
 */

import { els, state } from '../state.js';
import { apiRawJson, sessionRoute } from '../api.js';
import { readTerminalToken } from '../shell/webauthn.js';
import { mountComposer } from '../composer/composer.js';
import { largeFileLine, oversizeReason } from '../composer/attach-batch.js';
import { shrinkImage, shrinkLevel } from './image-shrink.js';
import { stopReading } from './terminal-readaloud.js';

// Attachment settle (not a fixed 350 ms defer): a
// CR that reaches Claude Code while it is still turning a pasted image path
// into an attachment is absorbed, and the prompt sits unsent in its composer
// until someone presses Enter again. The conversion is not a fixed cost: it
// paints "Pasting…" at once and the "[Image #N]" chip only when done,
// measured at ~200 ms for a 1.5 MB PNG, ~340 ms for 7.7 MB and ~400 ms for
// 11 MB on an idle box, so a full-resolution photo pasted from the phone's
// clipboard outran the fixed defer. The CR now waits on the bulk watch below
// and, while a "Pasting…" has no chip after it, keeps waiting however quiet
// the stream is (terminal-connection.js stamps both). An agent that never
// paints either marker echoes the path as text and settles on the plain
// echo-then-quiet rule. The cap is longer than the bulk one because the
// conversion scales with the image and with machine load; a CR sent at the
// cap is no worse than the old fixed defer.
const _ATTACH_CAP_MS = 10000;

// Bulk-text CR settle watch: a dictation-sized paste can outrun
// Claude Code's bracketed-paste ingest when the machine is under load
// (concurrent PTY sessions, gates, browsers — 5× latency
// spikes were measured), so the immediately-following CR lands mid-ingest and becomes a
// newline into the still-settling composer instead of Submit. For payloads
// past the threshold, the CR is held until the session's output stream shows
// the paste was ingested AND settled: some output arrived after the send
// (Claude echoes the paste / collapses it into a "[Pasted text #N]" chip)
// and that output has been quiet for _BULK_QUIET_MS — with a floor (never
// sooner than _BULK_FLOOR_MS) and a cap (send anyway at _BULK_CAP_MS).
// Calibrated with a real-Claude ConPTY probe under synthetic load:
// immediate CR submitted 1/20, fixed 350 ms 19/20, fixed 1000 ms 19/20, a
// bare quiet-window 13/20 (under load the echo itself is deferred, so it
// fires early) — this echo-then-quiet protocol was the only one to run
// clean 20/20. Short sends stay instant. Threshold: dictations that
// reproduced the swallow are ~1–2 KB; typed prompts stay well under this.
const _BULK_SUBMIT_THRESHOLD_CHARS = 500;
const _BULK_FLOOR_MS = 350;
const _BULK_QUIET_MS = 350;
const _BULK_CAP_MS = 3000;

// The terminal's mounted composer handle (composer.js), set once by
// mountTerminalComposer() from wireTerminal(). Live binding: importers read
// it after wiring.
export let terminalComposer = null;

// Wrap a clipboard / compose payload in bracketed-paste markers (DECSET
// 2004) when the agent's TUI has them enabled, so it buffers the whole
// block as one atomic paste instead of absorbing a per-keystroke burst —
// which the Windows console input queue silently drops spans of under a
// multi-KB load. This is exactly what xterm already does for its own
// native paste (term.onData); compose ➤ Send bypasses xterm, so it has to
// replicate it. Only bracket when the app actually asked for it
// (`term.modes.bracketedPasteMode`) — otherwise the literal `\x1b[200~`
// would land as garbage in an agent that doesn't grok it.
//
// Framing only — this never appends the submitting carriage return. A
// submit goes through `sendSubmit`, which delivers the CR as its OWN WS
// frame after this block.
export function framePaste(t, text) {
  const bracketed = !!(t.term && t.term.modes && t.term.modes.bracketedPasteMode);
  if (!bracketed) return text;
  return '\x1b[200~' + text + '\x1b[201~';
}

// Send a composed prompt to the PTY and submit it. The submitting carriage
// return is sent as its OWN WS frame *after* the (possibly bracketed) text
// block — never concatenated onto it.
//
// Why split: the webapp proxies each WS `input` frame to the session-host
// as a distinct `pty.write()`, so two frames become two PTY writes. That
// guarantees the `\x1b[201~` paste-end marker is written — and the TUI has
// finished exiting bracketed-paste mode — before the bare CR arrives. When
// the CR rode in the same frame as the end marker, the TUI intermittently
// absorbed it into paste finalization instead of running the prompt: the
// "➤ Send sometimes does nothing" race. A CR *inside* the markers
// is literal pasted text by design, so the split is the only ordering that
// reliably submits. With bracketed mode off there is no paste state machine
// to race, but the two-frame path is harmless there, so it stays uniform.
// `opts.bulkSettle`: hold the CR until the session's output
// stream shows the paste was ingested and settled (echo seen after the send,
// then quiet — floor/quiet/cap constants above). Used for dictation-sized
// text payloads, whose ingest under machine load outlives any fixed delay.
// `opts.attachSettle`: the same watch for a payload carrying
// an attached-file path, which also waits out an image conversion still in
// flight, up to _ATTACH_CAP_MS (see that constant).
// Short plain-text sends pass no options and stay instant (the CR still
// goes as its own frame, preserving the ordering).
export function sendSubmit(t, text, opts) {
  if (!t || !t.ws || t.ws.readyState !== WebSocket.OPEN) return;
  const sentAt = Date.now();
  t.ws.send(JSON.stringify({ type: 'input', data: framePaste(t, text) }));
  const submit = function () {
    if (t.ws && t.ws.readyState === WebSocket.OPEN) {
      t.ws.send(JSON.stringify({ type: 'input', data: '\r' }));
    }
  };
  if (!opts || !(opts.bulkSettle || opts.attachSettle)) {
    submit();
    return;
  }
  const cap = opts.attachSettle ? _ATTACH_CAP_MS : _BULK_CAP_MS;
  const watch = setInterval(function () {
    const now = Date.now();
    const converting = t.attachStartAt > sentAt
      && !(t.attachChipAt >= t.attachStartAt);
    const settled = now - sentAt >= _BULK_FLOOR_MS
      && t.lastOutputAt > sentAt
      && now - t.lastOutputAt >= _BULK_QUIET_MS
      && !converting;
    if (settled || now - sentAt >= cap) {
      clearInterval(watch);
      submit();
    }
  }, 50);
}

// Store one attachment on the session-host for session `sid` and resolve its
// path. `inline=1` asks the host to skip its paste-into-PTY step and just
// return the stored path, so the composer can append it for
// review-before-send. A terminal can't hold an image: the agent is handed
// the *file path* and reads the image from there. Always inline, so it
// serves a detached session too — the host saves under the session's
// project_dir and never writes to it.
// a failure throws its reason and does not toast — the composer names
// every failed file in the one summary toast that ends the batch, instead of
// one toast per file.
// `signal` is the composer's per-upload AbortSignal: a second tap on
// the busy image button aborts the request instead of waiting it out.
// `kind === 'large'` takes the large-file path instead and resolves
// the line the composer appends, not a bare path.
export async function uploadSessionFile(sid, file, signal, kind) {
  if (!sid || !file) throw new Error('no session to attach to');
  if (kind === 'large') return uploadLargeFile(sid, file, signal);
  // A large photo is re-encoded smaller first (the bytes are the upload time),
  // as far as Settings > Photo compression allows. Read per attach, so a change
  // applies without a reload.
  const level = shrinkLevel(state.config && state.config.photo_compression);
  const sent = await shrinkImage(file, level);
  if (/^image\//.test(file.type || '')) {
    console.info('[composer] shrink', level, file.name, file.size + ' B -> ' + sent.size + ' B');
  }
  const fd = new FormData();
  fd.append('file', sent, sent.name || 'image.png');
  const body = await apiRawJson(
    sessionRoute(sid, '/image?inline=1'),
    { method: 'POST', terminalToken: readTerminalToken(), body: fd, signal: signal }
  );
  const path = body && body.path;
  if (!path) throw new Error('the host returned no path');
  return path;
}

// A large file goes up as the raw request body, not a form: the
// webapp relays it to the session-host as it arrives and the host writes it
// to disk as it goes, so neither holds the whole file. The limit is the
// large_upload_max_mb Setting, checked here first so an oversize file costs no
// upload (the server enforces it again). Resolves the composer's line: path,
// size, and an instruction not to read it into context.
async function uploadLargeFile(sid, file, signal) {
  const maxMb = state.config && state.config.large_upload_max_mb;
  const tooBig = maxMb ? oversizeReason(file, maxMb * 1024 * 1024) : '';
  if (tooBig) throw new Error(tooBig);
  const body = await apiRawJson(
    sessionRoute(sid, '/large-file?name=' + encodeURIComponent(file.name || 'file')),
    {
      method: 'POST', terminalToken: readTerminalToken(), body: file, signal: signal,
      contentType: 'application/octet-stream',
    }
  );
  if (!body || !body.path) throw new Error('the host returned no path');
  return largeFileLine(body.path, body.bytes || file.size);
}

function uploadTerminalImage(file, signal, kind) {
  const t = state.terminal;
  return t ? uploadSessionFile(t.sid, file, signal, kind) : Promise.resolve(null);
}

// sendSubmit's options for one composed send. Bulk text (a long
// dictation) holds the CR until the paste's ingest visibly settles — under
// machine load a fixed defer still lands mid-ingest and the CR becomes a
// newline instead of Submit. An attached-file path holds it until the
// agent has finished converting the image, however short the buffer.
export function submitOptions(text, meta) {
  if (meta && meta.hasImage) return { attachSettle: true };
  if (text.length >= _BULK_SUBMIT_THRESHOLD_CHARS) return { bulkSettle: true };
  return undefined;
}

function sendComposed(text, meta) {
  const t = state.terminal;
  if (!t || !t.ws || t.ws.readyState !== WebSocket.OPEN) return false;
  sendSubmit(t, text, submitOptions(text, meta));
  return true;
}

function sendKeyBytes(bytes) {
  const t = state.terminal;
  if (t && t.ws && t.ws.readyState === WebSocket.OPEN) {
    t.ws.send(JSON.stringify({ type: 'input', data: bytes }));
  }
  if (t && t.term) t.term.focus();
}

function snapToTail() {
  // Opening the D-pad means the user is about to drive a prompt, which
  // lives at the tail — snap to the bottom like the ↓ button.
  const t = state.terminal;
  if (t && t.term) { try { t.term.scrollToBottom(); } catch (_) {} }
}

// Mount the shared composer into the terminal overlay, bound to the live
// PTY session. Called once from wireTerminal(); the mirror rule and the
// per-open availability sync (dictation / OCR) live in openTerminal.
export function mountTerminalComposer() {
  terminalComposer = mountComposer(els.terminalComposeBar, {
    placeholder: 'Type a prompt — predictive on.',
    send: sendComposed,
    upload: uploadTerminalImage,
    keys: { send: sendKeyBytes, onOpen: snapToTail },
    // Starting to talk silences any in-flight read-aloud:
    // you're answering, not still listening.
    onDictationStart: stopReading,
    // Ctrl/Cmd+Enter sends here as it does in Chat; plain Enter stays a newline.
    sendOnModEnter: true,
  });
  return terminalComposer;
}

// Leave-terminal teardown (stashActiveTerminal / disposeTerminal in
// terminal.js): drop the draft, staged screenshots and any in-flight
// recording so a re-open never shows a stale bar.
export function resetComposeBar() {
  if (terminalComposer) terminalComposer.reset();
}
