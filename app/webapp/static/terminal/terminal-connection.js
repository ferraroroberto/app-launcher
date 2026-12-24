/* PTY WebSocket lifecycle and reconnect policy for terminal.js.
 *
 * The active terminal object remains in shared state; this module owns the
 * socket handlers, terminal status affordance, visibility-aware backoff, and
 * passkey refresh needed to reconnect it.
 */

import { els, state } from '../state.js';
import {
  AuthRequiredError, apiFailToast, escapeHtml, sessionRoute, urlTicket,
} from '../api.js';
import { clearTerminalToken, ensureTerminalToken } from '../shell/webauthn.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { createRepaintClearer } from './repaint-scrollback.js';
import { SCREEN_FIRST, applyHistory, isHistoryMarker } from './replay-order.js';

const RECONNECT_DELAYS_MS = [1000, 2000, 4000, 8000];
const RECONNECT_GIVE_UP_MS = 30000;

// First-paint watchdog: a session that opened on the phone
// during a heavy multi-worker run was observed painting nothing at all —
// blank screen, no prompt, no scrollback, no status line — indistinguishable
// from "still connecting" with no way to recover short of leaving and
// reopening. Root cause wasn't pinned down (candidates: a stuck/lost attach,
// a race in which frame arrives first under load), but the failure mode is
// fixable regardless of cause: if the WS opens but nothing has painted
// within this window, surface an explicit, actionable state instead of
// staying silently blank forever. Generous on purpose — a normal agent boot
// (Claude Code / Codex CLI startup) can legitimately take a couple of
// seconds before its first frame, and a genuinely fresh session with no
// output yet sends nothing at connect time at all (session-host only
// replays a *non-empty* snapshot) — this must not misfire on either.
const PAINT_WATCHDOG_MS = 8000;

function armPaintWatchdog(terminal) {
  disarmPaintWatchdog(terminal);
  terminal.paintWatchdog = setTimeout(function () {
    terminal.paintWatchdog = null;
    if (terminal !== state.terminal) return;
    setTapToReconnect(terminal, 'No response yet — tap to reconnect');
  }, PAINT_WATCHDOG_MS);
}

function disarmPaintWatchdog(terminal) {
  if (!terminal || !terminal.paintWatchdog) return;
  clearTimeout(terminal.paintWatchdog);
  terminal.paintWatchdog = null;
}

// Repaint batching for full-screen differential agents. Empirical
// probe: Codex/ratatui re-emits its ENTIRE transcript on every winsize
// change (~65 KB for a long conversation — same magnitude as a full
// `codex resume` attach). The session-host deliberately fires such a
// change on every (re)connect (the width-toggle nudge), and a real
// rotation fires one too. Written chunk-by-chunk into xterm that storm
// renders as a visible scroll-through of the whole conversation. Instead,
// buffer everything that arrives right after a (re)connect / resize and
// write it in ONE term.write() — xterm renders once, landing directly on
// the final frame. The batch closes on the first quiet gap (the storm is
// a burst) or at a hard deadline, whichever comes first.
const REPAINT_BATCH_QUIET_MS = 700;
const REPAINT_BATCH_MAX_MS = 6000;

// A keystroke whose echo takes this long to paint is reported to the webapp,
// which logs it when its terminal_timing_log switch is on. Only slow ones are
// sent, so a healthy terminal adds no frames.
const SLOW_ECHO_MS = 100;

// Called for each keystroke sent: the first unanswered one is the one timed.
export function markKeystroke(terminal) {
  if (!terminal.keyAt) terminal.keyAt = performance.now();
}

// The frame after a keystroke has painted: report the keystroke if it was slow.
function reportEcho(terminal, frameAt) {
  const keyAt = terminal.keyAt;
  if (!keyAt) return;
  terminal.keyAt = 0;
  const now = performance.now();
  const keyToPaint = now - keyAt;
  if (keyToPaint < SLOW_ECHO_MS) return;
  if (terminal.ws && terminal.ws.readyState === WebSocket.OPEN) {
    terminal.ws.send(JSON.stringify({
      type: 'timing',
      key_to_paint_ms: Math.round(keyToPaint),
      paint_ms: Math.round(now - frameAt),
    }));
  }
}

// What Claude Code paints while it turns a pasted image path into an
// attachment: a "Pasting…" hint first, then the "[Image #N]" chip in
// place of the path. The space before "#N" is a cursor move in the raw
// stream, so only the "[Image" prefix is matched.
const ATTACH_START_MARK = 'Pasting…';
const ATTACH_CHIP_MARK = '[Image';

// Stamp one PTY output frame on the terminal for the composer's settle
// watches (terminal-compose.js): the bulk watch reads `lastOutputAt`,
// the attachment watch also reads when the agent last started and last
// finished converting a pasted image path.
export function stampOutput(terminal, data) {
  const now = Date.now();
  terminal.lastOutputAt = now;
  if (typeof data !== 'string') return;
  if (data.indexOf(ATTACH_START_MARK) !== -1) terminal.attachStartAt = now;
  if (data.indexOf(ATTACH_CHIP_MARK) !== -1) terminal.attachChipAt = now;
}

// `resized`: a later size change on a live connection. Unlike a connect, it may
// draw nothing at all (a taller idle screen), so its quiet gap starts at once
// instead of leaving the canvas hidden until the deadline. A batch still being
// filled is this connection's own output, so the resize joins it.
export function beginRepaintBatch(terminal, resized) {
  if (!terminal || !terminal.isFullscreen) return;
  if (resized && terminal.batchBuf) return;
  // Every caller (a fresh (re)connect's ws.onopen, or the first real size
  // sent on a connection) means "start a clean concealment window" — never
  // preserve a batch left over from a previous call. Without this, a
  // connection that dropped mid-batch (e.g. after the server's _CLEAR_FRAME
  // message but before its snapshot payload arrived) leaves batchBuf
  // partially filled AND its batchQuietTimer still armed; the next
  // reconnect's beginRepaintBatch only reset batchTimer, so that stale
  // timer could later fire on its own old schedule and flush whatever
  // happens to be in batchBuf at that moment — content from two different
  // connections mixed or clobbered together. Reported as a live-session
  // "conversation beginning visible, middle missing, latest lines visible"
  // corruption.
  if (terminal.batchQuietTimer) {
    clearTimeout(terminal.batchQuietTimer);
    terminal.batchQuietTimer = null;
  }
  terminal.batchBuf = [];
  terminal.batchDeadline = Date.now() + REPAINT_BATCH_MAX_MS;
  // Conceal the storm: even flushed as ONE write, xterm
  // parses large writes in per-animation-frame slices, so the transcript
  // still visibly scrolls through. Hide the canvas for the batch window
  // and reveal on flush — the user lands directly on the final frame.
  try {
    if (terminal.term && terminal.term.element) {
      terminal.term.element.style.visibility = 'hidden';
    }
  } catch (_) { /* best effort */ }
  setTerminalStatus('Loading the current frame…', { icon: 'hourglass' });
  if (terminal.batchTimer) clearTimeout(terminal.batchTimer);
  terminal.batchTimer = setTimeout(function () {
    flushRepaintBatch(terminal);
  }, REPAINT_BATCH_MAX_MS);
  if (resized) {
    terminal.batchQuietTimer = setTimeout(function () {
      flushRepaintBatch(terminal);
    }, REPAINT_BATCH_QUIET_MS);
  }
}

function revealTerminal(terminal) {
  try {
    if (terminal.term && terminal.term.element) {
      terminal.term.element.style.visibility = '';
    }
  } catch (_) { /* best effort */ }
  // The status line is global chrome — only the ACTIVE terminal may clear
  // it (a stashed terminal's late flush must not wipe another's message).
  if (terminal === state.terminal &&
      els.terminalStatus && !els.terminalStatus.hidden &&
      els.terminalStatus.textContent.indexOf('Loading the current frame') !== -1) {
    setTerminalStatus(null);
  }
}

export function flushRepaintBatch(terminal) {
  if (!terminal) return;
  if (terminal.batchTimer) {
    clearTimeout(terminal.batchTimer);
    terminal.batchTimer = null;
  }
  if (terminal.batchQuietTimer) {
    clearTimeout(terminal.batchQuietTimer);
    terminal.batchQuietTimer = null;
  }
  const buf = terminal.batchBuf;
  terminal.batchBuf = null;
  terminal.batchDeadline = 0;
  // A stashed (hidden but warm) terminal still gets its batch
  // written — its buffer must stay current for the instant re-open. Only
  // a torn-down terminal is off-limits; disposeTerminal clears the batch
  // timers before term.dispose(), so this can't fire post-dispose. The
  // element check is belt-and-braces for a not-yet-opened xterm.
  if (!terminal.term || !terminal.term.element) return;
  if (!buf || !buf.length) {
    revealTerminal(terminal);
    return;
  }
  terminal.term.write(buf.join(''), function () {
    try { terminal.term.scrollToBottom(); } catch (_) { /* best effort */ }
    revealTerminal(terminal);
  });
}

function termWsUrl(sid, ticket, order, isMirror) {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const params = new URLSearchParams();
  if (ticket) params.set('ticket', ticket);
  if (order) params.set('order', order);
  // Only the PC mirror window declares role=pc (it never sizes the PTY);
  // the proxy treats every other client, loopback or not, as the sizer.
  if (isMirror) params.set('role', 'pc');
  const query = params.toString();
  return proto + '//' + location.host + sessionRoute(sid, '/ws' + (query ? '?' + query : ''));
}

// opts.icon (a Lucide glyph name) renders a leading icon before the escaped
// message; without it the status stays plain text as before.
//
// The message sits inside the always-laid-out bottom strip
// (#terminalStatusStrip), which reserves the row whether or not there
// is a message — so toggling this child's `hidden` changes the strip's
// content, never its box, and nothing above it moves. `hidden` is kept as
// the idle signal on purpose: the e2e suite waits on
// `#terminalStatus.hidden === true` as "connected". Clearing also empties the
// text, so the strip's live region never holds a stale message.
export function setTerminalStatus(message, opts) {
  if (!els.terminalStatus) return;
  if (message) {
    const iconName = opts && opts.icon;
    if (iconName) {
      els.terminalStatus.innerHTML = icon(iconName) + ' ' + escapeHtml(message);
    } else {
      els.terminalStatus.textContent = message;
    }
    els.terminalStatus.hidden = false;
  } else {
    els.terminalStatus.hidden = true;
    els.terminalStatus.textContent = '';
  }
}

function isShutdownFrame(data) {
  if (typeof data !== 'string' || data.charCodeAt(0) !== 0x7b) return false;
  try {
    const message = JSON.parse(data);
    return !!message && typeof message === 'object' && message.type === 'shutdown';
  } catch (_) {
    return false;
  }
}

export function routeFrame(data, isMirror) {
  if (isShutdownFrame(data)) return isMirror ? 'close-mirror' : 'swallow';
  return 'write';
}

export function connectTerminalWs(terminal) {
  if (terminal.ws) {
    try {
      terminal.ws.onopen = null;
      terminal.ws.onmessage = null;
      terminal.ws.onerror = null;
      terminal.ws.onclose = null;
      // Detaching the handlers above isn't enough on its own — an old
      // socket still OPEN (e.g. the paint-watchdog "tap to reconnect"
      // path firing while the WS was in fact healthy) stays a live
      // session-host subscriber for the rest of the page's life otherwise,
      // fanned every output frame with nothing left to read them.
      terminal.ws.close();
    } catch (_) { /* dying socket; replacement continues */ }
    terminal.ws = null;
  }
  // A history pass the old socket left pending must not land on the new one.
  terminal.historyGen = (terminal.historyGen || 0) + 1;
  terminal.awaitingHistory = false;
  terminal.historyHold = null;
  // The socket URL carries a single-use ticket, asked for just before it
  // opens; a newer connect or a dispose while it is awaited supersedes it.
  // Resolves once the socket is opened or the attempt is settled.
  const gen = (terminal.connectGen || 0) + 1;
  terminal.connectGen = gen;
  return urlTicket(sessionRoute(terminal.sid, '/ws'), terminal.tt).then(function (ticket) {
    if (terminal.connectGen === gen) openTerminalWs(terminal, ticket);
  }, function (exc) {
    if (terminal.connectGen !== gen || terminal !== state.terminal) return;
    // A 401 already raised the sign-in sheet; anything else is a dropped
    // network and retries like a dropped socket.
    if (exc instanceof AuthRequiredError) {
      setTapToReconnect(terminal, 'Sign in, then tap to reconnect', { icon: 'lock' });
      return;
    }
    if (!terminal.giveUpAt) terminal.giveUpAt = Date.now() + RECONNECT_GIVE_UP_MS;
    scheduleReconnect(terminal);
  });
}

function openTerminalWs(terminal, ticket) {
  // Inline agents ask for the current screen before the scrollback
  // (replay-order.js). A full-screen agent's replay stays concealed behind
  // the repaint batch, so it keeps the single frame.
  const order = terminal.isFullscreen ? '' : SCREEN_FIRST;
  const ws = new WebSocket(termWsUrl(terminal.sid, ticket, order, terminal.mirror));
  terminal.ws = ws;
  // Inline agents only: a fresh stream, so no carry from the old
  // socket's last message. A full-screen agent paints from the host's VT
  // snapshot and keeps no scrollback of its own to duplicate into.
  terminal.repaintClearer = terminal.isFullscreen ? null : createRepaintClearer();

  ws.onopen = function () {
    if (terminal !== state.terminal) return;
    terminal.retryCount = 0;
    terminal.giveUpAt = 0;
    clearTerminalReconnect(terminal);
    setTerminalStatus(null);
    if (terminal.isFullscreen && terminal.term) {
      try { terminal.term.clear(); } catch (_) { /* best effort */ }
      // The session-host answers every fullscreen (re)connect with a
      // clear-frame + a headless-VT snapshot (bounded scrollback history
      // + current frame) sent as a couple of WS messages —
      // batch them into a single paint so xterm doesn't visibly crawl in.
      beginRepaintBatch(terminal);
    }
    if (terminal.applySize) terminal.applySize();
    if (terminal.term) terminal.term.focus();
    // arm after clearTerminalReconnect (which disarms any stale
    // watchdog from a superseded connection attempt) so this fresh one
    // isn't immediately wiped out by its own setup.
    armPaintWatchdog(terminal);
  };
  ws.onmessage = function (event) { onTerminalFrame(terminal, event); };
  ws.onerror = function () { /* onclose drives UI */ };
  ws.onclose = function (event) { onTerminalClose(terminal, event); };
}

// One WebSocket frame for the open terminal.
function onTerminalFrame(terminal, event) {
  // any frame at all — including a shutdown/close-mirror one —
  // proves the pipe is alive and the "stuck, silently blank" state this
  // watchdog exists for cannot be it; a definitive close/shutdown gets
  // its own explicit status regardless.
  disarmPaintWatchdog(terminal);
  const route = routeFrame(event.data, terminal.mirror);
  if (route === 'close-mirror') {
    if (terminal.onShutdown) terminal.onShutdown();
    try { window.close(); } catch (_) { /* teardown still stands */ }
    return;
  }
  if (route === 'swallow' || !terminal.term) return;
  if (isHistoryMarker(event.data)) {
    terminal.awaitingHistory = true;
    return;
  }
  // stamp every PTY output frame so the compose bar's bulk-send
  // settle watch (terminal-compose.js) can tell "the agent echoed the
  // paste and went quiet" from "the paste is still being ingested"; it also
  // adds whether a pasted image is still converting.
  stampOutput(terminal, event.data);
  if (terminal.awaitingHistory) {
    terminal.awaitingHistory = false;
    writeHistory(terminal, event.data);
    return;
  }
  if (terminal.historyHold) {
    terminal.historyHold.push(event.data);
    return;
  }
  // Active repaint batch: buffer the burst, flush on the first
  // quiet gap or at the hard deadline — one write, one render.
  if (terminal.batchBuf) {
    terminal.batchBuf.push(event.data);
    if (terminal.batchQuietTimer) clearTimeout(terminal.batchQuietTimer);
    if (Date.now() >= terminal.batchDeadline) {
      flushRepaintBatch(terminal);
    } else {
      terminal.batchQuietTimer = setTimeout(function () {
        flushRepaintBatch(terminal);
      }, REPAINT_BATCH_QUIET_MS);
    }
    return;
  }
  writeOutput(terminal, event.data);
}

// The full replay behind a screen-first frame: it restarts the stream from
// a clear, so the repaint filter starts over with it.
function writeHistory(terminal, raw) {
  terminal.repaintClearer = createRepaintClearer();
  const data = terminal.repaintClearer(raw, terminal.term.rows);
  applyHistory(terminal, data, function (frame) {
    if (terminal.term) writeOutput(terminal, frame);
  }, function () {
    try { terminal.term.scrollToBottom(); } catch (_) { /* best effort */ }
  });
}

function writeOutput(terminal, raw) {
  const frameAt = performance.now();
  const buffer = terminal.term.buffer.active;
  const wasAtBottom = buffer.viewportY >= buffer.baseY - 1;
  // Claude Code's full-viewport repaint would re-commit the rows it
  // redraws to scrollback: clear scrollback right after it.
  const data = terminal.repaintClearer
    ? terminal.repaintClearer(raw, terminal.term.rows)
    : raw;
  terminal.term.write(data, function () {
    if (wasAtBottom) {
      try { terminal.term.scrollToBottom(); } catch (_) { /* best effort */ }
    }
    reportEcho(terminal, frameAt);
  });
}

// The terminal socket closed: say why, or schedule a reconnect.
function onTerminalClose(terminal, event) {
  // a close of any kind (clean or not) means the watchdog's own
  // "no response yet" message would be stale/wrong the moment it later
  // fires — every branch below sets its own definitive status instead.
  disarmPaintWatchdog(terminal);
  if (terminal !== state.terminal) return;
  const reason = event && event.reason ? event.reason : '';
  if (event.code === 4000) { setTerminalStatus('Session ended.'); return; }
  if (event.code === 4403) {
    setTerminalStatus((reason || 'Terminal is Tailscale-only') +
      ' — open the launcher over your Tailscale URL.', { icon: 'lock' });
    return;
  }
  if (event.code === 4404) {
    setTerminalStatus('Session not found — it may have ended.');
    return;
  }
  if (event.code === 4401) {
    clearTerminalToken();
    terminal.tt = '';
    setTapToReconnect(terminal, reason || 'Passkey unlock required', { icon: 'lock' });
    return;
  }
  if (!terminal.giveUpAt) {
    terminal.giveUpAt = Date.now() + RECONNECT_GIVE_UP_MS;
  }
  scheduleReconnect(terminal);
}

function scheduleReconnect(terminal) {
  if (!terminal || terminal !== state.terminal || terminal.retryTimer) return;
  if (Date.now() >= terminal.giveUpAt) {
    setTapToReconnect(terminal, 'Tap to reconnect');
    return;
  }
  if (document.visibilityState !== 'visible') {
    setTerminalStatus('Reconnecting when visible…');
    if (!terminal.visibilityListener) {
      terminal.visibilityListener = function () {
        if (document.visibilityState !== 'visible') return;
        document.removeEventListener('visibilitychange', terminal.visibilityListener);
        terminal.visibilityListener = null;
        terminal.retryCount = 0;
        terminal.giveUpAt = Date.now() + RECONNECT_GIVE_UP_MS;
        scheduleReconnect(terminal);
      };
      document.addEventListener('visibilitychange', terminal.visibilityListener);
    }
    return;
  }
  const index = Math.min(
    terminal.retryCount || 0,
    RECONNECT_DELAYS_MS.length - 1
  );
  const delay = RECONNECT_DELAYS_MS[index];
  terminal.retryCount = (terminal.retryCount || 0) + 1;
  setTerminalStatus('Reconnecting…');
  terminal.retryTimer = setTimeout(function () {
    terminal.retryTimer = null;
    if (terminal === state.terminal) connectTerminalWs(terminal);
  }, delay);
}

function setTapToReconnect(terminal, label, opts) {
  if (!terminal || terminal !== state.terminal || !els.terminalStatus) return;
  clearTerminalReconnect(terminal);
  setTerminalStatus(label || 'Tap to reconnect', opts);
  els.terminalStatus.style.cursor = 'pointer';
  els.terminalStatus.style.textDecoration = 'underline';
  terminal.tapHandler = function () {
    if (terminal !== state.terminal) return;
    els.terminalStatus.removeEventListener('click', terminal.tapHandler);
    terminal.tapHandler = null;
    els.terminalStatus.style.cursor = '';
    els.terminalStatus.style.textDecoration = '';
    terminal.retryCount = 0;
    terminal.giveUpAt = Date.now() + RECONNECT_GIVE_UP_MS;
    setTerminalStatus('Connecting…');
    ensureTerminalToken().then(function (terminalToken) {
      if (terminal !== state.terminal) return;
      terminal.tt = terminalToken;
      connectTerminalWs(terminal);
    }).catch(function (error) {
      apiFailToast('Passkey unlock failed', error);
      setTapToReconnect(terminal, 'Tap to reconnect');
    });
  };
  els.terminalStatus.addEventListener('click', terminal.tapHandler);
}

export function clearTerminalReconnect(terminal) {
  if (!terminal) return;
  disarmPaintWatchdog(terminal);
  // Drop any pending repaint batch without writing it — this runs
  // on teardown and right before a fresh connect, where the next onopen
  // starts a new batch against a cleared screen anyway. Un-hide the
  // canvas so a give-up ("Tap to reconnect") never strands it invisible.
  if (terminal.batchTimer) {
    clearTimeout(terminal.batchTimer);
    terminal.batchTimer = null;
  }
  if (terminal.batchQuietTimer) {
    clearTimeout(terminal.batchQuietTimer);
    terminal.batchQuietTimer = null;
  }
  terminal.batchBuf = null;
  terminal.batchDeadline = 0;
  try {
    if (terminal.term && terminal.term.element) {
      terminal.term.element.style.visibility = '';
    }
  } catch (_) { /* best effort */ }
  if (terminal.retryTimer) {
    clearTimeout(terminal.retryTimer);
    terminal.retryTimer = null;
  }
  if (terminal.visibilityListener) {
    document.removeEventListener('visibilitychange', terminal.visibilityListener);
    terminal.visibilityListener = null;
  }
  if (terminal.tapHandler && els.terminalStatus) {
    els.terminalStatus.removeEventListener('click', terminal.tapHandler);
    terminal.tapHandler = null;
    els.terminalStatus.style.cursor = '';
    els.terminalStatus.style.textDecoration = '';
  }
}
