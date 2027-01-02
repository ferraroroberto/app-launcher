/* Read-aloud UI orchestration for the live terminal (finishes
 * the split terminal-readback.js started): the two ⋮ session-menu items,
 * the summary modal, and the two user-facing actions ("Read aloud"
 * verbatim / "Summarize & read"). terminal-readback.js stays the
 * low-level engine (buffer extraction, Web Speech, hub streaming); this
 * module is the DOM-facing layer wired onto it.
 *
 * The ⋮ menu (terminal-bar.js) carries "Read aloud" (the verbatim path) and
 * "Summarize & read" — condense the reply via the hub's claude-haiku-4-5
 * first, for hands-free / driving listening. Read aloud turns into "Stop
 * reading" while speech plays, and the ⋮ button pulses green so the state
 * shows with the menu closed. Summarize is offered only once the hub is
 * reachable. On a phone the menu has Read aloud alone, and once the hub is
 * reachable it asks which of the two in a small sheet.
 *
 * Text provider: Terminal mode reads the live xterm scrollback via
 * terminal-readback.js's extractLastReply() — keyed on Claude Code's own
 * bullet colours, so it only ever works for that one agent. Chat mode, and
 * any session with no PTY (a detached session can only ever show Chat), reads
 * the newest assistant entry from session-transcript.js's loaded page
 * instead — harness-agnostic for every agent with a transcript reader.
 */

import { els, state } from '../state.js';
import { apiFailToast, readToken, showLogin, toast } from '../api.js';
import { readTerminalToken } from '../shell/webauthn.js';
import { isPhoneLayout } from '../shell/layout.js';
import { inChatMode } from '../sessions/session-overlay.js';
import { lastAssistantEntryFullText } from '../chat/chat-outbox.js';
import {
  cancelHub,
  cancelSpeech,
  extractLastReply,
  isHubAvailable,
  isSpeaking,
  isSpeechSupported,
  onSpeakingChange,
  onSpeechEnd,
  prepareHub,
  probeHub,
  speak,
  speakHub,
  speakHubInto,
  summarizeReply,
} from './terminal-readback.js';

// Stop read-aloud whichever voice is active — the hub <audio> and the Web
// Speech queue are independent engines sharing one speaking-state flag, so a
// stop (re-press, tab-leave, new dictation) must silence both.
export function stopReading() {
  cancelHub();
  cancelSpeech();
}

// Reflect speaking state on the ⋮ button: green pulse while reading. The menu
// items re-read isSpeaking() whenever it opens, so they need no repaint here.
function setSpeakingUI(on) {
  // Auto-close the summary modal the moment reading stops —
  // whether it finished naturally, was stopped, or the tab was left. This is
  // the single sink for every speaking→idle transition, so the modal can't
  // outlive the read.
  if (!on) closeSummaryModal();
  const btn = els.terminalMenu;
  if (!btn) return;
  btn.classList.toggle('speaking', on);
  btn.dataset.speaking = on ? 'true' : 'false';
}

// ── Summary modal ──────────────────────────────────────────────
// Shows the hub summary on screen while it's read aloud — and readable on its
// own when audio is muted. Auto-closes when the read ends (via setSpeakingUI);
// a tap anywhere (or the ✕) dismisses it and stops the read.
function showSummaryModal(text) {
  if (!els.summaryModal) return;
  els.summaryModalText.textContent = text;
  els.summaryModal.hidden = false;
}

function closeSummaryModal() {
  if (!els.summaryModal || els.summaryModal.hidden) return;
  els.summaryModal.hidden = true;
}

function wireSummaryModal() {
  if (!els.summaryModal) return;
  // Tap the backdrop (or ✕) → dismiss + stop reading. stopReading() flips the
  // speaking state, which closeSummaryModal()s via setSpeakingUI as a backstop.
  els.summaryModal.addEventListener('click', function () {
    stopReading();
    closeSummaryModal();
  });
}

// ── Availability ───────────────────────────────────────────────
// Whether the ⋮ menu offers each action for the session now open; set by
// refreshReadAloudAvailability() and read by the item `hidden` callbacks.
let _readAloudAvailable = false;
let _summarizeAvailable = false;

// Speak `text` aloud, preferring the hub's Orpheus voice and falling back to
// on-device Web Speech. `handle` is an optional pre-armed hub context from
// prepareHub() — the summarize path arms it inside the click gesture, then
// awaits the summary, then reads into it (so iOS still lets the audio sound
// after the network round-trip). The verbatim path passes none; speakHub then
// arms its own context inside this call's synchronous prologue.
async function readTextAloud(text, handle, quiet) {
  const peek = text.length > 60 ? text.slice(0, 60) + '…' : text;
  const opts = { token: readToken(), terminalToken: readTerminalToken() };
  // `quiet` suppresses the peek toast — the summarize path already shows the
  // full text in the modal, so the toast would be redundant noise.
  if (handle || isHubAvailable()) {
    if (!quiet) toast('Reading: ' + peek, 'good', { icon: 'volume-2' });
    try {
      if (handle) await speakHubInto(handle, text, opts);
      else await speakHub(text, opts);
      return true;
    } catch (exc) {
      // A stale session: reopen the sign-in sheet, but still
      // fall through to Web Speech below — losing the nicer hub voice is a
      // fair trade for not breaking read-aloud outright on an expired token.
      if (exc && exc.status === 401) showLogin();
    }
  }
  if (!speak(text)) {
    toast('Speech not supported on this browser', 'error');
    return false;
  }
  if (!quiet) toast('Reading: ' + peek, 'good', { icon: 'volume-2' });
  return true;
}

// "Read aloud": extract the last reply and speak it verbatim. Terminal mode
// (a live PTY) reads the xterm scrollback; Chat mode, and any
// session with no PTY, reads the transcript's newest assistant entry instead
// — the harness-agnostic source, since the xterm extractor is
// keyed on Claude Code's own bullet colours. Must be called directly from the
// menu-tap gesture (speakHub / prepareHub arm audio synchronously) — the
// transcript path arms hub audio before its own awaited fetch for the same
// reason the summarize path below does.
async function readLastReplyAloud() {
  if (inChatMode()) {
    let handle = null;
    if (isHubAvailable()) {
      try { handle = prepareHub(); } catch (_) { handle = null; }
    }
    const text = await lastAssistantEntryFullText();
    if (!text) {
      if (handle) cancelHub();
      toast('No reply to read yet.', undefined, { icon: 'volume-2' });
      return;
    }
    readTextAloud(text, handle);
    return;
  }
  const t = state.terminal;
  if (!t || !t.term) return;
  const text = extractLastReply(t.term);
  if (!text) { toast('No reply to read yet.', undefined, { icon: 'volume-2' }); return; }
  readTextAloud(text, null);
}

// "Summarize & read": condense the last reply via the hub, then speak the
// summary. Arms the hub audio context in the gesture tick (before any awaited
// fetch — the text-provider fetch in Chat mode, then the summary) so iOS lets
// the synthesized summary sound. Must be called directly from the
// menu-tap gesture.
async function summarizeAndReadLastReply() {
  const useTranscript = inChatMode();
  let text = null;
  if (!useTranscript) {
    const t = state.terminal;
    if (!t || !t.term) return;
    text = extractLastReply(t.term);
    if (!text) { toast('No reply to read yet.', undefined, { icon: 'volume-2' }); return; }
  }
  const opts = { token: readToken(), terminalToken: readTerminalToken() };
  // Arm hub audio now, in the gesture, so the summary can sound after the
  // awaited round-trip(s) below; null when Web Audio is unavailable → Web
  // Speech fallback.
  let handle = null;
  if (isHubAvailable()) {
    try { handle = prepareHub(); } catch (_) { handle = null; }
  }
  if (useTranscript) {
    text = await lastAssistantEntryFullText();
    if (!text) {
      if (handle) cancelHub();
      toast('No reply to read yet.', undefined, { icon: 'volume-2' });
      return;
    }
  }
  toast('Summarizing…', undefined, { icon: 'notebook-text' });
  let summary;
  try {
    summary = await summarizeReply(text, opts);
  } catch (exc) {
    if (handle) cancelHub();   // release the armed context + reset the button
    // Routes a stale-session 401 to showLogin() instead of a generic toast
    // — apiFailToast() already treats err.status === 401 that
    // way; any other failure still gets this friendly prefixed message.
    apiFailToast('Could not summarize the reply', exc);
    return;
  }
  // Show the summary on screen (readable on its own when audio is muted); it
  // auto-closes when the read finishes — or stays until dismissed if silent.
  showSummaryModal(summary);
  await readTextAloud(summary, handle, true);
}

// Whether Read aloud asks first: on a phone it also stands for Summarize & read.
function offersChoice() {
  return isPhoneLayout() && _summarizeAvailable;
}

// The phone's choice sheet. Each button reads inside its own tap, so iOS still
// lets the audio sound.
function wireReadAloudSheet() {
  const sheet = els.readAloudSheet;
  if (!sheet) return;
  const close = function () { sheet.close(); };
  els.readAloudSheetClose.addEventListener('click', close);
  sheet.addEventListener('click', function (ev) { if (ev.target === sheet) close(); });
  els.readAloudVerbatim.addEventListener('click', function () { close(); readLastReplyAloud(); });
  els.readAloudSummarize.addEventListener('click', function () { close(); summarizeAndReadLastReply(); });
}

// The ⋮ menu's two read-aloud rows. Row-menu runs onTap synchronously inside
// the click that chose the item, so the read helpers still arm iOS audio in
// the user gesture.
export const READ_ALOUD_ITEM = {
  dataset: { item: 'overlay-read-aloud-btn', track: 'session.read-aloud' },
  glyph: function () { return isSpeaking() ? 'square' : 'volume-2'; },
  label: function () { return isSpeaking() ? 'Stop reading' : 'Read aloud'; },
  ariaLabel: function () {
    return isSpeaking() ? 'Stop reading aloud' : 'Read the last reply aloud';
  },
  hidden: function () { return !_readAloudAvailable; },
  onTap: function () {
    if (isSpeaking()) stopReading();
    else if (offersChoice()) els.readAloudSheet.showModal();
    else readLastReplyAloud();
  },
};

export const SUMMARIZE_READ_ITEM = {
  dataset: { item: 'overlay-summarize-read-btn', track: 'session.summarize-read' },
  glyph: 'file-text', label: 'Summarize & read',
  ariaLabel: 'Summarize the last reply and read it aloud',
  hidden: function () { return isPhoneLayout() || !_summarizeAvailable || isSpeaking(); },
  onTap: summarizeAndReadLastReply,
};

// Decide which read-aloud rows the ⋮ menu offers for the session just
// opened — called from attachTerminalPane (Terminal mode) and from
// session-overlay.js's setSessionMode (Chat mode, including a detached
// session with no PTY). `state.status.tts` is the cheap config-presence
// flag; the live /api/tts/health probe then refines it — summarize only ever
// appears once the hub is confirmed reachable.
export function refreshReadAloudAvailability() {
  const ttsConfigured = !!(state.status && state.status.tts);
  _readAloudAvailable = isSpeechSupported() || ttsConfigured;
  _summarizeAvailable = false;
  // `data-hub` tells a test (and a curious DevTools) the probe has settled.
  if (els.terminalMenu) delete els.terminalMenu.dataset.hub;
  probeHub({
    token: readToken(),
    terminalToken: readTerminalToken(),
  }).then(function (ok) {
    // A reachable hub means read aloud is useful even where Web Speech
    // isn't supported (e.g. some embedded WebViews), and unlocks summarize.
    if (ok) _readAloudAvailable = true;
    _summarizeAvailable = ok;
    if (els.terminalMenu) els.terminalMenu.dataset.hub = ok ? 'up' : 'down';
  });
}

// Single wiring entrypoint for terminal.js's wireTerminal(): the speaking-state
// sync, the summary modal and the phone's choice sheet.
export function wireReadAloud() {
  onSpeakingChange(setSpeakingUI);
  // When the reply finishes reading on its own, reset the ⋮ pulse (done by
  // setSpeakingUI(false) via onSpeakingChange) and confirm with a toast.
  onSpeechEnd(function () { toast('Finished reading.', 'good', { icon: 'volume-2' }); });
  wireSummaryModal();
  wireReadAloudSheet();
}
