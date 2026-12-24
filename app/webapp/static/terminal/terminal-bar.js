/* Terminal bar ⋮ session menu + the floating "Latest" pill.
 *
 * The bar carries only ‹ Back · title · context ring (context-ring.js) ·
 * Terminal⇄Chat toggle (* session-overlay.js) · ⋮ — no permanent
 * ✕ Kill or ↓ Jump control, so the bar fits a 390px phone without
 * scrolling.
 *
 *   ⋮ menu — Rename · Copy link · Download snapshot · Changed files · Show repo diff · [Background tasks, Claude
 *   sessions only] · Read aloud · [Summarize & read, hub up] · [Hide/Show steps · Hide/Show automatic,
 *   Chat mode only] · [Compact, Claude sessions only] · [Hand to chief or Release from chief] · Stop · Stop and kill. Every
 *   item carries a constant data-track id, so each tap lands in the usage log. Copy link is the
 *   sessions list's own action (sessions.js::copySessionLink): the
 *   provider-native URL, else this launcher's tailnet-only ?session= link.
 *   Built once on the vendored row-menu component
 *   (the same one as the sessions-list gear); the chat-only rows are
 *   declared with function-valued `hidden`, so the menu re-evaluates them
 *   on every open and they are simply absent from the DOM in Terminal
 *   mode. Every item resolves the open session when tapped, so one menu
 *   serves whichever session the overlay shows.
 *
 *   Latest pill — shown only while the viewport is more than one screen
 *   above the tail; a tap jumps back down and the pill hides again. It is
 *   a child of #terminalHost, so the Chat pane hides it with the terminal.
 */

import { els, state } from '../state.js';
import { apiFailToast, toast } from '../api.js';
import {
  canCompact, canInterrupt, copySessionLink, interruptSession, openSessionRename,
  sendOutcome, sendSessionMessage, sessionTitle, stopSession,
} from '../sessions/sessions.js';
import { openRepoDiff, openSessionChanges } from '../changes/changes-overlay.js';
import { hasBackgroundTasks, openBackgroundTasks } from '../background-tasks/background-tasks-sheet.js';
import { hasLinks, openLinks } from '../links/links-sheet.js';
import { canHandToChief, canReleaseFromChief, handToChief, releaseFromChief } from '../chief-lane/chief-lane.js';
import { openSnapshot } from '../snapshot/snapshot-sheet.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { createLatestPill } from '../composer/latest-pill.js';
import { refreshTerminalTitle, setTerminalTitleText } from './terminal-mirror.js';
import {
  agentIsKnownIdle, automaticIsHidden, groupsAreHidden, hasTranscriptReader,
  toggleAutomatic, toggleGroups,
} from '../chat/session-transcript.js';
import { inChatMode } from '../sessions/session-overlay.js';
import { isHiddenChannel } from '../sessions/channel-sessions.js';
import { READ_ALOUD_ITEM, SUMMARIZE_READ_ITEM } from './terminal-readaloud.js';

// Drops below the overlay bar, right edges 8px in. The offset is measured
// from the bar's border box, so 1 here puts the menu 2px under its padding
// box, where it always sat (the bar's bottom border is 1px).
const terminalMenu = createRowMenu({
  className: 'terminal-menu',
  placement: {
    against: function (kebab) { return kebab.closest('.terminal-bar'); },
    offset: 1, inset: 8,
  },
});

// The open session as the list knows it (it carries kind / agent /
// manual_title for the chief guard and the rename dialog). Falls back to
// the object the overlay was opened with — a bare {session_id, name} for a
// ?session= deep link or a Board drill-down opened before the list loaded.
function currentSession() {
  const v = state.sessionView;
  if (!v) return null;
  const sid = v.session.session_id;
  const s = (state.sessions || []).find(function (x) {
    return x.session_id === sid;
  });
  return s || v.session;
}

export function closeTerminalMenu() {
  terminalMenu.close();
}

function notInChat() {
  return !inChatMode();
}

// Whether ⋮ Changed files applies: any agent with a
// transcript reader (a missing agent reads as Claude), whose transcript the
// fold reads.
function hasChangedFiles(s) {
  return !!s && hasTranscriptReader(s);
}

const COPY_LINK_ITEM = {
  dataset: { track: 'terminal.copy-link' },
  glyph: 'link', label: 'Copy link', ariaLabel: 'Copy session link',
  onTap: function () {
    const s = currentSession();
    if (s) copySessionLink(s);
  },
};

// Download snapshot: one HTML file holding the conversation, in both modes.
// It is read from the transcript, so an agent with no reader has none.
const SNAPSHOT_ITEM = {
  dataset: { item: 'overlay-snapshot-btn', track: 'terminal.download-snapshot' },
  glyph: 'download', label: 'Download snapshot',
  hidden: function () { const s = currentSession(); return !s || !hasTranscriptReader(s); },
  onTap: function () {
    const s = currentSession();
    if (s) openSnapshot(s);
  },
};

// Show repo diff: git's view of the whole checkout the session runs in, so it
// also holds work from outside this session. Any agent, any mode.
const REPO_DIFF_ITEM = {
  dataset: { item: 'overlay-repo-diff-btn', track: 'terminal.repo-diff' },
  glyph: 'git-branch', label: 'Show repo diff',
  hidden: function () { const s = currentSession(); return !s || !s.project_dir; },
  onTap: function () {
    const s = currentSession();
    if (s) openRepoDiff(s, sessionTitle(s));
  },
};

// Background tasks: what this Claude session launched in the background,
// running and finished, in both modes.
const BACKGROUND_TASKS_ITEM = {
  dataset: { item: 'overlay-tasks-btn', track: 'terminal.session-menu.background-tasks' }, glyph: 'clipboard-list', label: 'Background tasks',
  ariaLabel: 'Show background tasks',
  hidden: function () { return !hasBackgroundTasks(currentSession()); },
  onTap: function () {
    const s = currentSession();
    if (s) openBackgroundTasks(s);
  },
};

// Links: every artifact and URL the transcript mentioned, in both modes.
const LINKS_ITEM = {
  dataset: { item: 'overlay-links-btn', track: 'terminal.session-menu.links' }, glyph: 'link', label: 'Links',
  ariaLabel: 'Show links',
  hidden: function () { return !hasLinks(currentSession()); },
  onTap: function () {
    const s = currentSession();
    if (s) openLinks(s);
  },
};

// Chat-only: fold the turns nobody typed (the chief's doorbell, a Stop hook's
// hold, a compact summary) behind a divider. Sits beside Hide steps, which it
// works like.
const HIDE_AUTOMATIC_ITEM = {
  dataset: { item: 'overlay-hide-automatic-btn', track: 'chat.hide-automatic' },
  glyph: 'bell',
  label: function () { return automaticIsHidden() ? 'Show automatic' : 'Hide automatic'; },
  ariaLabel: function () {
    return automaticIsHidden()
      ? 'Show automatic: doorbell, hook-hold and compact-summary turns'
      : 'Hide automatic: doorbell, hook-hold and compact-summary turns';
  },
  hidden: notInChat,
  onTap: toggleAutomatic,
};

// Stop: the agent's interrupt key (Esc; Ctrl+C for Grok, chosen by the
// server), which ends its current action and leaves the
// session open. Absent where it means nothing: a hidden Telegram session, a
// detached one (no PTY to press Esc in), and in Chat mode a Claude turn the
// transcript already shows has finished. Only Claude's idle is trusted: its
// busy signal is the live title, while the other agents' "not working" is
// only a quiet transcript, which a long tool call also leaves.
const STOP_ITEM = {
  dataset: { item: 'action-interrupt', track: 'terminal.session-menu.stop' },
  glyph: 'square', label: 'Stop', ariaLabel: 'Stop the current action',
  hidden: function () {
    const s = currentSession();
    if (!canInterrupt(s)) return true;
    return inChatMode() && (s.agent || 'claude') === 'claude' && agentIsKnownIdle(s.session_id);
  },
  onTap: interruptCurrentSession,
};

// Who the session reports to: whichever of the two applies, in both modes.
const HAND_TO_CHIEF_ITEM = {
  dataset: { item: 'overlay-hand-chief-btn', track: 'terminal.session-menu.hand-to-chief' },
  glyph: 'crown', label: 'Hand to chief', ariaLabel: 'Hand session to the chief',
  hidden: function () { return !canHandToChief(currentSession()); },
  onTap: function () { handToChief(currentSession()); },
};
const RELEASE_FROM_CHIEF_ITEM = {
  dataset: { item: 'overlay-release-chief-btn', track: 'terminal.session-menu.release-from-chief' },
  glyph: 'crown', label: 'Release from chief', ariaLabel: 'Release session from the chief',
  hidden: function () { return !canReleaseFromChief(currentSession()); },
  onTap: function () { releaseFromChief(currentSession()); },
};

// The shared ↓ Latest pill (latest-pill.js) over the xterm buffer,
// created by wireTerminalMenu().
let latestPill = null;

export function wireTerminalMenu() {
  terminalMenu.attach('terminal', els.terminalMenu, [
    {
      dataset: { track: 'terminal.session-menu.rename' },
      glyph: 'pencil', label: 'Rename', ariaLabel: 'Rename session',
      onTap: renameCurrentSession,
    },
    COPY_LINK_ITEM,
    SNAPSHOT_ITEM,
    // Changed files: every file this session edited, folded from
    // its transcript into the changes panel. In both modes.
    {
      dataset: { track: 'terminal.session-menu.changed-files' },
      glyph: 'file-diff', label: 'Changed files',
      hidden: function () { return !hasChangedFiles(currentSession()); },
      onTap: function () {
        const s = currentSession();
        if (s) openSessionChanges(s, sessionTitle(s));
      },
    },
    REPO_DIFF_ITEM,
    BACKGROUND_TASKS_ITEM,
    LINKS_ITEM,
    // Read aloud / Summarize & read (terminal-readaloud.js), in both modes.
    READ_ALOUD_ITEM,
    SUMMARIZE_READ_ITEM,
    // Chat-only: the step-line toggle. Absent from the DOM in
    // Terminal mode (function-valued `hidden`, the row menu). The step lines
    // show by default, so the item reads "Hide steps" first.
    {
      dataset: { track: 'terminal.session-menu.toggle-steps' },
      glyph: function () { return groupsAreHidden() ? 'eye' : 'eye-off'; },
      label: function () { return groupsAreHidden() ? 'Show steps' : 'Hide steps'; },
      ariaLabel: function () {
        return groupsAreHidden()
          ? 'Show steps: tool calls and system entries'
          : 'Hide steps: tool calls and system entries';
      },
      hidden: notInChat,
      onTap: toggleGroups,
    },
    HIDE_AUTOMATIC_ITEM,
    // Compact: sends Claude Code's /compact in one tap, in either
    // mode, through the same verified /input route Chat's Send uses, so the
    // toast says what actually happened. Claude only: /compact is its
    // command, and other agents would take it as a prompt.
    {
      dataset: { track: 'terminal.session-menu.compact' },
      glyph: 'chevrons-down-up', label: 'Compact', ariaLabel: 'Compact conversation',
      hidden: function () { return !canCompact(currentSession()); },
      onTap: compactCurrentSession,
    },
    HAND_TO_CHIEF_ITEM,
    RELEASE_FROM_CHIEF_ITEM,
    STOP_ITEM,
    {
      dataset: { item: 'action-stop-close', track: 'terminal.session-menu.stop-and-kill' },
      glyph: 'x', danger: true,
      label: 'Stop and kill', ariaLabel: 'Stop and kill session',
      // A hidden Telegram session can be looked at, never stopped.
      hidden: function () { return isHiddenChannel(currentSession()); },
      // stopSession() keeps the chief confirm and closes the overlay
      // once the session it is showing stops.
      onTap: function () {
        const s = currentSession();
        if (s) stopSession(s);
      },
    },
  ]).dataset.surface = 'terminal.session-menu';

  latestPill = createLatestPill(els.terminalLatest, {
    isAway: function () {
      const t = state.terminal;
      if (!t || !t.term) return false;
      const b = t.term.buffer.active;
      return isScrolledAwayFromTail(b.viewportY, b.baseY, t.term.rows);
    },
    jump: function () {
      const t = state.terminal;
      if (t && t.term) t.term.scrollToBottom();
    },
  });
}

// The menu's Rename: the bar shows the new name at once.
function renameCurrentSession() {
  const s = currentSession();
  if (!s) return;
  const t = state.terminal;
  openSessionRename(s, function (title) {
    // manual_title wins in sessionTitle(), so the bar shows the new
    // name now instead of waiting for the next title poll (which
    // then keeps it in step); an empty title clears the override, as
    // on the server. No list fetch: the list stays unrendered under
    // the overlay, and closing it refreshes the list on the way out.
    // A detached session viewed in Chat has no terminal to refresh
    // through — set the bar title directly.
    s.manual_title = title;
    if (t && t === state.terminal && t.sid === s.session_id) {
      refreshTerminalTitle(t, s);
    } else {
      setTerminalTitleText(s);
    }
  });
}

// The menu's Compact, with the verified send's outcome in a toast.
function compactCurrentSession() {
  const s = currentSession();
  if (!canCompact(s)) return;
  sendSessionMessage(s.session_id, '/compact').then(
    function (verdict) {
      const outcome = sendOutcome(verdict);
      toast('Compact: ' + outcome.text, outcome.kind, { icon: 'chevrons-down-up' });
    },
    function (exc) { apiFailToast('Compact failed', exc); }
  );
}

// The menu's Stop, with the outcome in a toast. Nothing can see the agent
// take the key, so success reads "sent", never "stopped".
function interruptCurrentSession() {
  const s = currentSession();
  if (!canInterrupt(s)) return;
  interruptSession(s.session_id).then(
    function (res) {
      const key = (res && res.key) || 'Esc';
      toast('Stop sent: ' + key + ' pressed, the session stays open', 'good', { icon: 'square' });
    },
    function (exc) { apiFailToast('Stop failed', exc); }
  );
}

// More than one screen of scrollback below the viewport → show the pill.
// A full-screen (alternate-buffer) agent has no scrollback, so it never
// shows there. Kept rather than unified with the scroll panes' 120px: a
// terminal scrolls in rows, and a screen is its natural "away" unit.
function isScrolledAwayFromTail(viewportY, baseY, rows) {
  return baseY - viewportY > rows;
}

export function updateLatestPill() {
  if (latestPill) latestPill.update();
}

// Keep the pill in step with one terminal's scroll position. Scrolling
// (touch, wheel, scrollToBottom), new output landing while scrolled up,
// and a reflow can each move the viewport off or back onto the tail.
// Coalesced to one check per frame by the pill; a stashed warm terminal
// is inert. Returns a disposer.
export function watchLatestPill(t) {
  const schedule = function () {
    if (latestPill && t === state.terminal) latestPill.schedule();
  };
  const subs = [
    t.term.onScroll(schedule),
    t.term.onWriteParsed(schedule),
    t.term.onResize(schedule),
  ];
  return function () {
    subs.forEach(function (d) { try { d.dispose(); } catch (_) {} });
  };
}
