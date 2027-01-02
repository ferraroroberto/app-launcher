/* Session overlay mode routing.
 *
 * One overlay (#terminalOverlay), two render modes of the same session:
 *
 *   terminal — the live PTY (terminal.js): xterm + WebSocket + composer.
 *   chat     — the agent's own history as chat-style cards
 *              (session-transcript.js), for any session kind whose agent
 *              has a transcript reader.
 *
 * Switching modes shows/hides a pane; nothing reconnects or reloads. A
 * connected terminal stays connected while Chat is showing (its resize
 * path is inert, see terminal.js applySize), and the chat pane keeps its
 * pages and fold state while Terminal is showing. The terminal is
 * connected lazily — opening straight into Chat never runs the passkey /
 * WebSocket path until Terminal is first tapped.
 *
 * Availability: Terminal needs a PTY (`kind !== 'remote'`); Chat needs a
 * reader for the agent. A segment the session can't offer is aria-disabled
 * and a tap on it toasts the reason. A detached session opens in Chat; a
 * PTY session of an agent with no reader opens in Terminal; otherwise the
 * mode the session was last viewed in wins (remembered per session id in
 * localStorage), defaulting to Chat (Terminal with the Settings switch off). A session that can offer *neither*
 * (detached, no reader) still opens, in Chat, on the reader's reason line
 * — the overlay is the only place its Rename and Stop live.
 *
 * While the view is open, in either mode, it re-reads its session's row and
 * repaints the bar from it (startViewRefresh below).
 */

import { els, state, SESSIONS_POLL_MS } from '../state.js';
import { jsonApi, opensInChatFirst, toast } from '../api.js';
import {
  attachTerminalPane,
  hideTerminal,
  showSessionShell,
  stashActiveTerminal,
} from '../terminal/terminal.js';
import {
  chatPaneSession,
  closeChatComposerPopovers,
  closeChatPane,
  hasTranscriptReader,
  openChatPane,
  syncLiveRefresh,
} from '../chat/session-transcript.js';
import { pinChatToKeyboard } from '../chat/chat-send.js';
import { applyTermTheme } from '../terminal/terminal-theme.js';
import { closeTerminalMenu, updateLatestPill } from '../terminal/terminal-bar.js';
import { renderHeaderRings, syncContextRing } from './context-ring.js';
import { wireModelChip } from '../terminal/model-chip.js';
import { refreshTerminalTitle, setTerminalTitleText } from '../terminal/terminal-mirror.js';
import { setModelSwitchRefresh } from '../terminal/model-chip.js';
// Circular with this module, like terminal.js: nothing here runs at import time.
import { reclaimPtySize } from '../terminal/terminal-size.js';
import { startPoll } from '../_vendored/data/poll/poll.js';
import { refreshReadAloudAvailability } from '../terminal/terminal-readaloud.js';
import { terminalComposer } from '../terminal/terminal-compose.js';
import { isWideLayout } from '../shell/layout.js';
import { setTab } from '../tabs.js';
import { bindLongPressHint } from '../widgets/long-press-hint.js';

// Last-viewed mode per session id — one JSON map under one key rather than
// a key per session, capped so ended sessions don't accumulate forever.
const MODES_KEY = 'launcher.sessionModes';
const MODES_MAX = 50;

function readModes() {
  try {
    const raw = localStorage.getItem(MODES_KEY);
    const obj = raw ? JSON.parse(raw) : {};
    return obj && typeof obj === 'object' && !Array.isArray(obj) ? obj : {};
  } catch (_) {
    return {};
  }
}

export function lastMode(sid) {
  const m = readModes()[sid];
  return m === 'chat' || m === 'terminal' ? m : null;
}

function rememberMode(sid, mode) {
  try {
    const modes = readModes();
    // Re-insert so insertion order doubles as LRU.
    delete modes[sid];
    modes[sid] = mode;
    const keys = Object.keys(modes);
    while (keys.length > MODES_MAX) delete modes[keys.shift()];
    localStorage.setItem(MODES_KEY, JSON.stringify(modes));
  } catch (_) { /* private mode / quota: the mode just isn't remembered */ }
}

export function terminalAvailable(s) {
  return !!s && s.kind !== 'remote';
}

export function chatAvailable(s) {
  return hasTranscriptReader(s);
}

function agentLabel(s) {
  const known = (state.agents || []).find(function (a) { return a.id === s.agent; });
  return known ? known.label : (s.agent || 'this agent');
}

// The one-line reason a segment is off, shown as the segment's title and
// toasted on tap (a phone has no hover).
export function modeReason(s, mode) {
  if (mode === 'terminal') return 'Detached session — no terminal';
  return 'No transcript reader for ' + agentLabel(s);
}

function inChatMode() {
  return !!els.terminalOverlay && els.terminalOverlay.dataset.mode === 'chat';
}

function segment(mode) {
  return mode === 'chat' ? els.sessionModeChat : els.sessionModeTerminal;
}

function syncSegment(mode, session) {
  const btn = segment(mode);
  if (!btn) return;
  const ok = mode === 'chat' ? chatAvailable(session) : terminalAvailable(session);
  const label = mode === 'chat' ? 'Chat' : 'Terminal';
  if (ok) {
    btn.removeAttribute('aria-disabled');
    // What the long-press hint and a desktop hover say.
    btn.title = mode === 'chat' ? 'Show the chat' : 'Show the terminal';
    btn.setAttribute('aria-label', label);
  } else {
    btn.setAttribute('aria-disabled', 'true');
    btn.title = modeReason(session, mode);
    btn.setAttribute('aria-label', label + ' — ' + btn.title);
  }
}

function syncPressed(mode) {
  ['terminal', 'chat'].forEach(function (m) {
    const btn = segment(m);
    if (btn) btn.setAttribute('aria-pressed', m === mode ? 'true' : 'false');
  });
}

// Release a keyboard pin left by whichever pane was showing, so the
// next pane starts from the CSS-driven full height; the pane re-pins itself
// if the keyboard is genuinely still up.
function releasePin() {
  const o = els.terminalOverlay;
  if (!o) return;
  o.style.height = '';
  o.style.bottom = '';
  o.style.top = '';
}

export function setSessionMode(mode) {
  const v = state.sessionView;
  if (!v) return;
  const s = v.session;
  if (mode === 'chat' && !chatAvailable(s)) mode = 'terminal';
  if (mode === 'terminal' && !terminalAvailable(s)) mode = 'chat';
  const changed = v.mode !== mode;
  v.mode = mode;
  els.terminalOverlay.dataset.mode = mode;
  syncPressed(mode);
  rememberMode(s.session_id, mode);
  if (changed) {
    releasePin();
    closeTerminalMenu();
    terminalComposer.closePopovers();
    closeChatComposerPopovers();
  }
  // The chat pane's live refresh follows the mode: showing Terminal
  // stops it, showing Chat starts it. Called for both so a window sitting on
  // Terminal never fetches chat for the session it is showing — the "10
  // windows, only one being read" constraint the feature exists for.
  syncLiveRefresh();
  // The context ring polls its own route in both modes; a switch
  // reads it once more straight away.
  syncContextRing();
  if (mode === 'terminal') {
    const t = state.terminal;
    if (t && t.sid === s.session_id) {
      // Already connected (or warm): just re-measure the pane it hid behind.
      if (t.applySize) t.applySize();
      if (t.onShown) t.onShown();
      updateLatestPill();
      try { t.term.focus(); } catch (_) { /* no xterm yet */ }
    } else {
      attachTerminalPane(s);
    }
  } else {
    if (chatPaneSession() !== s.session_id) openChatPane(s);
    // A detached session never runs attachTerminalPane's refresh — the
    // ⋮ menu is shared, so Chat mode refreshes the read-aloud rows here too.
    refreshReadAloudAvailability();
    updateLatestPill();
    pinChatToKeyboard();
  }
  // The user background override paints the overlay only behind the
  // terminal; the chat pane is a reading surface on the app canvas.
  applyTermTheme();
}

// The wide layout's list-and-detail: the row whose session is in the
// docked view keeps the open row's accent tint (`is-selected`). Below 1100px
// the view covers the list.
export function markSelectedSession(sid) {
  document.querySelectorAll('#sessionsList li.session-item').forEach(function (li) {
    const on = !!sid && li.dataset.sessionId === sid;
    li.classList.toggle('is-selected', on);
    if (on) li.setAttribute('aria-current', 'true');
    else li.removeAttribute('aria-current');
  });
}

// The mode a session opens in: an explicit choice, else the one it was last
// viewed in (per session, remembered), else Chat — or Terminal with the
// "Open in Chat" setting off — clamped to the panes this session has. The
// row-tap's PC-window gate (sessions.js) resolves through this too, so
// only a session that resolves to Terminal can leave for the PC window.
export function resolveSessionMode(session, wantMode) {
  const termOK = terminalAvailable(session);
  const chatOK = chatAvailable(session);
  let mode = wantMode || lastMode(session.session_id) ||
    (chatOK && opensInChatFirst() ? 'chat' : (termOK ? 'terminal' : 'chat'));
  if (mode === 'chat' && !chatOK) mode = 'terminal';
  if (mode === 'terminal' && !termOK) mode = 'chat';
  return mode;
}

// The open view's own read of its session's row: the main list poll pauses
// under the overlay (main.js), so without this the title and model chip stay
// on their first paint. It follows the view, not the xterm, because a view
// that opened in Chat has no terminal. A direct fetch, so no list re-render.
let viewPoll = null;

function readViewRow() {
  const view = state.sessionView;
  if (!view) return;
  const askedAt = Date.now();
  return jsonApi('/api/claude-code/sessions').then(function (body) {
    if (state.sessionView !== view) return;
    const row = (body.sessions || []).find(function (x) {
      return x.session_id === view.session.session_id;
    });
    if (!row) return;
    // The model picker and a pane switch repaint from the view's own session,
    // so it has to carry the new values too.
    Object.assign(view.session, row);
    renderHeaderRings();
    const t = state.terminal;
    if (!t || t.sid !== row.session_id) {
      setTerminalTitleText(view.session);
      return;
    }
    refreshTerminalTitle(t, view.session);
    reclaimPtySize(t, row, askedAt);
  }).catch(function () { /* best-effort; the bar just won't refresh */ });
}

function stopViewRefresh() {
  if (viewPoll) viewPoll.stop();
  viewPoll = null;
}

function startViewRefresh() {
  stopViewRefresh();
  viewPoll = startPoll(readViewRow, SESSIONS_POLL_MS);
}

// Read the row now rather than on the next tick.
export function kickViewRefresh() {
  if (viewPoll) viewPoll.kick();
}

// The model chip follows a switch by re-reading this row.
setModelSwitchRefresh(kickViewRefresh);

// The tab the view was opened from, which Back returns to. sessionStorage: it
// belongs to this browser tab and goes with it. No record means Code.
const ORIGIN_KEY = 'launcher.sessionOrigin';
const TAB_NAMES = { board: 'Board', claude: 'Code', lifeos: 'Life', apps: 'Apps', jobs: 'Jobs' };

function readOrigin() {
  try {
    const o = JSON.parse(sessionStorage.getItem(ORIGIN_KEY));
    if (o && TAB_NAMES[o.tab]) return o;
  } catch (_) { /* blocked storage or a bad value: Code */ }
  return { tab: 'claude' };
}

// The wide layout scrolls main.app, a phone the document.
function paneScroller() {
  return document.querySelector('main.app');
}

function writeOrigin(origin) {
  try {
    if (origin) sessionStorage.setItem(ORIGIN_KEY, JSON.stringify(origin));
    else sessionStorage.removeItem(ORIGIN_KEY);
  } catch (_) { /* private mode / quota: Back goes to Code */ }
  const label = 'Back to ' + TAB_NAMES[readOrigin().tab];
  els.terminalBack.title = label;
  els.terminalBack.setAttribute('aria-label', label);
}

// A deep link opens the view from no tab, whatever tab the page restored.
export function forgetSessionOrigin() {
  writeOrigin(null);
}

// The Back button. Every other close (a tab switch, Stop) stays where it is.
export function backFromSessionOverlay() {
  const origin = readOrigin();
  closeSessionOverlay();
  // A phone's view lies over the opening tab, which never moved. The wide
  // layout docked it on Code, and a tab switch scrolls to the top.
  if (state.tab === origin.tab) return;
  setTab(origin.tab);
  window.scrollTo(0, origin.y || 0);
  paneScroller().scrollTop = origin.paneY || 0;
}

export function openSessionOverlay(session, wantMode) {
  if (!session || !session.session_id) return;
  // Read before the wide layout moves to Code below. A second open of the
  // session already showing keeps the record of the first.
  const view = state.sessionView;
  if (!view || view.session.session_id !== session.session_id) {
    writeOrigin(TAB_NAMES[state.tab]
      ? { tab: state.tab, y: window.scrollY, paneY: paneScroller().scrollTop }
      : null);
  }
  // On a wide window the view is the Code tab's detail pane, so a session
  // opened from elsewhere (the Board drawer) lands on the Code tab.
  if (isWideLayout() && state.tab !== 'claude') setTab('claude');
  // A session that can offer neither pane still opens: both segments
  // render aria-disabled and the chat pane shows the reader's own reason
  // line, which beats an unexplained dead row. That shape — detached, agent
  // with no reader — is the only way Rename and Stop stay reachable for it
  // now that the row gear is gone, and they live in the bar's ⋮ menu.
  const mode = resolveSessionMode(session, wantMode);
  // Panes left showing another session are stale for this one: the chat
  // pane is closed, and an active terminal is stashed warm (Terminal mode
  // re-attaches through the cache).
  if (chatPaneSession() && chatPaneSession() !== session.session_id) closeChatPane();
  if (state.terminal && state.terminal.sid !== session.session_id) stashActiveTerminal();
  showSessionShell(session);
  state.sessionView = { session: session, mode: null };
  startViewRefresh();
  syncSegment('terminal', session);
  syncSegment('chat', session);
  setSessionMode(mode);
  markSelectedSession(session.session_id);
}

export function closeSessionOverlay() {
  state.sessionView = null;
  stopViewRefresh();
  syncContextRing();
  closeChatPane();
  if (els.terminalOverlay) delete els.terminalOverlay.dataset.mode;
  hideTerminal();
  markSelectedSession(null);
  // A poll that pauses under this view starts again on this: a phone's Back
  // fires no tab event.
  document.dispatchEvent(new CustomEvent('launcher:session-view-closed'));
}

export function wireSessionModeToggle() {
  // A wide window shows the rail beside the docked view, so another tab is
  // one click away. The view belongs to the Code tab's list: leaving it
  // closes the view (a terminal stays warm), rather than leaving a
  // hidden chat polling for a reader who has gone.
  document.addEventListener('launcher:tab', function (ev) {
    const tab = ev.detail && ev.detail.tab;
    if (tab !== 'claude' && state.sessionView && isWideLayout()) closeSessionOverlay();
  });
  wireModelChip();
  if (!els.sessionMode) return;
  bindLongPressHint(els.sessionModeTerminal);
  bindLongPressHint(els.sessionModeChat);
  els.sessionMode.addEventListener('click', function (ev) {
    const btn = ev.target.closest('.session-mode-btn');
    if (!btn || !state.sessionView) return;
    const mode = btn.dataset.mode;
    if (btn.getAttribute('aria-disabled') === 'true') {
      toast(modeReason(state.sessionView.session, mode), '', {
        icon: mode === 'terminal' ? 'cloud' : 'messages-square',
      });
      return;
    }
    setSessionMode(mode);
  });
}

export { inChatMode };
