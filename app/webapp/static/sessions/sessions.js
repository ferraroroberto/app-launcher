/* Running Claude Code sessions panel: list, stop, refresh.
 *
 * A row is the Life tab's conversation row (actionRow): one tap into the
 * session overlay, a title over one meta line, its CPU and context rings, then a kebab (⋮)
 * opening the row's floating action menu (Terminal · Chat · Issue · Brief · Rename · Restart ·
 * Compact · Compact and quit · Quit session). On a touch screen it swipes right to Quit and left to Copy link.
 *
 * The kebab replaces the gear, not the action set: the gear becomes a
 * kebab (⋮) in the same 52px slot, carrying the same menu — contents,
 * order and behaviour unchanged, only the anchor's glyph differs. No
 * disclosure chevron is rendered anywhere on the row; a chevron in place
 * of the kebab deletes the row's whole action set instead of relocating
 * it, since the actions would then be reachable only by opening the
 * overlay first.
 *
 * stopSession() below is still the one "Quit session" path,
 * same for both kinds, called from this menu, the overlay's ⋮ menu and the
 * Board drawer. The session-host types the agent's own quit command (Claude's /quit,
 * Copilot's /exit, …), waits briefly for a clean exit so shutdown hooks
 * run, then force-terminates as a fallback — and the window always closes.
 * Detached (remote) rows have no PTY to type into, so the host force-kills
 * the console directly. One exception to the no-confirm design: the fleet
 * chief — see stopSession()'s isChiefSession() guard.
 */

import { els, state } from '../state.js';
import {
  apiFailToast, isDesktopClient, jsonApi, logPollFailure, opensInPcWindow, sessionRoute, toast, writeClipboard,
} from '../api.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { renderHomeHead } from '../shell/home-head.js';
import { readSnapshot, saveSnapshot } from '../shared/boot-snapshot.js';
import { isHiddenChannel, isOffBoard, renderChannelSummaries } from './channel-sessions.js';
// The session overlay's two modes. Circular with this module by
// design (session-overlay.js → terminal.js / session-transcript.js → here
// for sessionTitle and the send helpers); nothing runs at import time.
import { closeSessionOverlay, openSessionOverlay, resolveSessionMode } from './session-overlay.js';
import { revealInCard } from '../widgets/dom-utils.js';
import {
  CHIEF_QUIT_CONFIRM, CHIEF_RESTART_CONFIRM, QUIT_SWIPE, SESSION_COMMANDS,
  channelQuitConfirm, channelSessionName, isChannelSession, isChiefSession,
} from '../shared/session-kinds.js';
import { fmtDuration } from '../shared/format.js';
import { projectFolder, sessionTitle } from '../shared/session-title.js';
import { revealClippedName } from '../widgets/name-reveal.js';
import { SubmitState, submitState } from '../chat/submit-state.js';
import { SensitiveOutcome, runSensitiveAction } from '../shared/sensitive-action.js';
import { confirmDialog } from '../widgets/confirm-dialog.js';
import { failedFetchState, setAsyncState } from '../widgets/async-state.js';
import { attentionChip, chip, sessionMarkState, sessionRowMeta, sessionStatusParts } from '../widgets/glance.js';
import { ACTION_ROW_MENU, actionRow } from '../widgets/action-rows.js';
import { openLaneProcesses, wireLaneLoad } from './lane-load.js';
import { laneLinkItems } from './lane-links.js';
import { isPhoneLayout } from '../shell/layout.js';
import { sessionRings } from './session-rings.js';
import { swipeInProgress } from '../_vendored/controls/action-row/swipe.js';
import { renderUsage } from '../widgets/usage-meter.js';
import { confirmAndRestart } from '../shared/session-restart.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { hasTranscriptReader } from '../chat/session-transcript.js';
import { hasBackgroundTasks, openBackgroundTasks } from '../background-tasks/background-tasks-sheet.js';
import { hasLinks, openLinks } from '../links/links-sheet.js';
import { compactQuitItem, isCompactQuitting, toastCompactFailures } from './compact-quit.js';
import { canHandToChief, canReleaseFromChief, handToChief, releaseFromChief } from '../chief-lane/chief-lane.js';
import { syncFailed } from '../skill-repo/title-sync.js';
// runChiefAction (and the ensureChief it wraps) lives in board-dispatch.js,
// part of the Board view, which loads on first open (shared/lazy-views.js): a chief
// verb here loads it first rather than pulling the Board into the boot graph.
import { loadView } from '../shared/lazy-views.js';
import { openSettingsAt } from '../tabs.js';
import { singleFlight } from '../_vendored/data/poll/poll.js';

// Kept as a named re-export (apps.js, jobs.js, jobs-row.js, and this
// module's own row render all import it) over the shared formatter in
// format.js — same "3h 24m" elapsed-time granularity as before.
export function fmtAgo(epochSeconds) {
  return fmtDuration(epochSeconds, { fromEpoch: true, granular: true });
}

export { projectFolder, sessionTitle };

// ------------------------------------------------- row action menu
//
// One kebab per row opens a floating menu of the row's actions. The rail has
// no room for four separate icons on the phone without crowding the title,
// so they live behind one anchor. The menu machinery (open/close, outside
// tap, Escape, surviving the 4s poll re-render) is the vendored row-menu
// It opens under the kebab, where every action-row's menu does.
const sessionMenu = createRowMenu({
  className: 'session-menu',
  placement: ACTION_ROW_MENU,
});

// Sessions whose quit was sent and whose row has not left yet: the red mark.
const stopping = new Set();

// A chief verb on the Code tab: the Board view's chief lifecycle, loaded on
// the first tap. The button is held while it loads, so a second tap cannot
// start a second chief; runChiefAction holds it from there. A failed load
// says so; the verb's own errors are its toasts.
function runChief(opts) {
  opts.button.disabled = true;
  loadView('board').then(function (v) {
    opts.button.disabled = false;
    return v.dispatch.runChiefAction(opts);
  }, function (exc) {
    opts.button.disabled = false;
    apiFailToast('Chief ' + opts.label.toLowerCase() + ' failed', exc);
  });
}

// The chief's kebab items beyond a session's own: Resume while it is
// stopped, Restart while it runs, and Chief settings, which opens
// Settings › Chief, either way. Resume reattaches the most recent chief
// conversation, falling back server-side to a fresh spawn when nothing is
// resumable; Restart is the same graceful stop-then-resume as the Board's.
// Resume's restart=true: if a chief came up meanwhile, it is still stopped
// and resumed, as on the Board.
function chiefMenuItems(kebab, alive) {
  return [
    {
      dataset: { item: 'chief-resume-btn' }, glyph: 'rotate-ccw',
      label: 'Resume', ariaLabel: 'Resume the chief',
      hidden: alive,
      onTap: function () {
        runChief({
          button: kebab, label: 'Resume', fresh: false, resume: true,
          restart: true, onDone: fetchSessions.fresh,
        });
      },
    },
    {
      dataset: { item: 'chief-restart-btn' }, glyph: SESSION_COMMANDS.restart.glyph,
      label: SESSION_COMMANDS.restart.label, ariaLabel: 'Restart the chief',
      hidden: !alive,
      onTap: function () { restartChief(kebab); },
    },
    {
      dataset: { item: 'chief-settings-btn' }, glyph: 'sliders-horizontal',
      label: 'Chief settings',
      onTap: function () { openSettingsAt('chiefSheet'); },
    },
  ];
}

// The chief's Restart, from its row or from its open view. `sid` is the session
// the view shows: once that one has left the list, the view closes.
export function restartChief(button, sid) {
  runChief({
    button: button, label: 'Restart', fresh: true, resume: true,
    confirmMessage: CHIEF_RESTART_CONFIRM,
    onDone: function () {
      return fetchSessions.fresh().then(function () {
        if (sid && !state.sessions.some(function (x) { return x.session_id === sid; })) {
          closeViewOf(sid);
        }
      });
    },
  });
}

function closeViewOf(sid) {
  if (state.sessionView && state.sessionView.session.session_id === sid) closeSessionOverlay();
}

// The chief's row while no chief runs (replacing a separate
// "chief: not running" line): Start as the one plain icon-button verb where
// a session row has its rings, through the same ensure endpoint as
// the Board's chat mode. Resume sits in the kebab: no glyph a reader knows
// names it.
function stoppedChiefRow() {
  const start = document.createElement('button');
  start.dataset.track = 'sessions.chief-verb';
  start.type = 'button';
  start.id = 'codingChiefStart';
  start.className = 'icon-button action-row-verb chief-verb';
  start.innerHTML = icon('play');
  start.title = 'Start the fleet chief';
  start.setAttribute('aria-label', 'Start chief');
  start.addEventListener('click', function () {
    runChief({
      button: start, label: 'Start', fresh: false, resume: false,
      restart: false, onDone: fetchSessions.fresh,
    });
  });
  const row = actionRow({
    className: 'chief-stopped-row session-item-chief',
    title: 'Chief',
    metaNode: sessionRowMeta({ meta: 'stopped' }),
    inert: true,
    trailing: start,
    kebabClass: 'session-kebab',
    kebabLabel: 'Chief actions',
  });
  row.title.classList.add('name');
  row.kebab.dataset.track = 'sessions.chief-menu';
  sessionMenu.attach('chief:stopped', row.kebab, chiefMenuItems(row.kebab, false))
    .dataset.surface = 'code.chief-menu';
  return row.li;
}

// Like every polled list here, the new rows are built off the page and
// swapped in by one replaceChildren: the header fit reads layout, and a list
// that is empty at a layout read collapses the page, so the browser clamps the
// reader's scroll offset to the top.
export function renderSessions() {
  const host = els.sessionsList;
  const rows = document.createDocumentFragment();
  // Telegram channel sessions leave the list for one summary line.
  const shown = state.sessions.filter(function (s) { return !isHiddenChannel(s); });
  // "None" is a live read's answer, never the last-known list's.
  els.sessionsEmpty.hidden = !state.sessionsReadAt || shown.length !== 0;
  renderHomeHead();
  renderChannelSummaries();

  // The chief's row first, running or not: the standing
  // orchestrator is the one session that is always meant to be there.
  const chief = shown.find(isChiefSession);
  const ordered = chief
    ? [chief].concat(shown.filter(function (s) { return s !== chief; }))
    : shown;
  if (!chief) rows.appendChild(stoppedChiefRow());

  ordered.forEach(function (s) { rows.appendChild(sessionRow(s)); });
  // A row under a finger, or resting open, stays; the next poll draws.
  if (swipeInProgress(host)) return;
  host.replaceChildren(rows);
  // The open menu's row is gone (session ended) — drop the stale state.
  sessionMenu.endRender();
}

// One Running-sessions row. Every row opens the session overlay in the mode
// it was last viewed in: a full-control row has a terminal, a detached row of
// an agent with a transcript reader opens in Chat, and a detached row of one
// with no reader opens Chat showing the reader's own reason line, so no row is
// inert. The kebab's menu holds three blocks, open · manage · end:
//   · Terminal — full-control rows only: the session overlay in
//     Terminal mode (the PC mirror window instead, with that setting on
//     for a desktop browser, as a row tap does).
//   · Chat — every row whose agent has a transcript reader (Claude and Codex;
//     hasTranscriptReader mirrors the endpoint's flavour map): the same overlay
//     in Chat mode, read from the agent's native history, never the PTY capture.
//   · Issue and Brief (lane-links.js) — the issue the session works on, and the
//     brief its lane was dispatched with, each where there is one.
//   · Background tasks (Claude rows), Links and Processes (where there is a CPU
//     reading) — views of the session. Not on a phone, where the session view's
//     own menu has all three and this one has to fit the screen.
//   · Open in new window — full-control rows on a desktop browser only:
//     the PC Edge window, whatever the "Open sessions in a new window"
//     setting says.
//   · Rename — a launcher-native override that always wins
//     in sessionTitle()'s precedence, for both kinds. Submitting a blank
//     title clears it, reverting to the automatic precedence.
//   · Copy path — the full project path the row's context
//     line now shortens to its folder name. Not on a phone.
//   · Copy link — the session bar's own action (copySessionLink), so a
//     link can be taken without opening the session. Not on a touch screen,
//     where the row's swipe left does it.
//   · Restart — where `restart` is null: quit, then resume in the same folder.
//   · Hand to chief / Release from chief — whichever applies (`chief_lane`,
//     the server's verdict); the chief's own row has neither.
//   · Compact and quit — see compact-quit.js.
//   · Compact — Claude rows with an open input route.
//   · Quit session, both kinds: the session-host quits
//     gracefully then force-falls-back; the window always closes. Keeps
//     the `action-stop-close` hook (data-item; danger text, a danger
//     tint on press).
function sessionRow(s) {
  // The chief's row is the first one; the class is the hook.
  const isChief = isChiefSession(s);
  const remote = s.kind === 'remote';
  const title = sessionTitle(s);
  const row = actionRow({
    className: 'session-item' + (isChief ? ' session-item-chief' : ''),
    title: title,
    userTitle: true,
    metaNode: sessionMeta(s, isChief, remote),
    label: 'Open ' + title,
    onMain: function () { openSession(s); },
    trailing: rowRings(s, isChief),
    kebabClass: 'session-kebab',
    kebabLabel: 'Session actions',
    swipe: {
      leading: Object.assign({ onCommit: function () { stopSession(s); } }, QUIT_SWIPE),
      trailing: {
        label: 'Copy link', glyph: 'link', tone: 'neutral',
        onCommit: function () { copySessionLink(s); },
      },
    },
  });
  // Stable hook so a test (or any consumer) can target a specific
  // session's row by id rather than position — e.g. the kill regression
  // must act on the session it launched, never ".first".
  row.li.dataset.sessionId = s.session_id;
  // The session in the wide layout's docked view.
  if (state.sessionView && state.sessionView.session.session_id === s.session_id) {
    row.li.classList.add('is-selected');
    row.li.setAttribute('aria-current', 'true');
  }
  row.title.classList.add('name');
  revealClippedName(row.title);
  row.main.classList.add('session-open');
  row.main.dataset.track = 'sessions.open';
  row.main.dataset.kind = remote ? 'remote' : 'pty';
  if (s.project_dir) row.main.title = s.project_dir;
  row.kebab.dataset.track = 'sessions.menu';
  const items = sessionMenuItems(s, row.kebab, isChief, remote);
  sessionMenu.attach(s.session_id, row.kebab, items).dataset.surface = 'code.session-menu';
  return row.li;
}

// What stands before the kebab. A sent quit outranks the status.
function rowRings(s, isChief) {
  return sessionRings({
    status: stopping.has(s.session_id) ? 'stopping' : sessionMarkState(s.board_status, isChief),
    load: s.load, percent: s.context_percent,
  });
}

// The meta line, "folder · model · status · age · up uptime". Chips only for
// exceptions: a detached row says so; a full-control row is the normal case
// and says nothing. Which agent runs the session is not shown.
function sessionMeta(s, isChief, remote) {
  const chips = [];
  // What the Board says it needs from you: "needs you" or
  // "stalled", from the Board's own routing on this poll. No chip when
  // the placement is unknown.
  // The chief is out of the Board's lanes, so its row never claims it needs you.
  const attention = isOffBoard(s) ? null : attentionChip(s);
  if (attention) chips.push(attention);
  if (isCompactQuitting(s)) chips.push(chip('compacting…', 'neutral', 'session-compacting'));
  if (s.alive === false && !stopping.has(s.session_id)) {
    chips.push(chip('down', 'danger', 'session-down'));
  }
  if (isChannelSession(s)) chips.push(chip(channelSessionName(s), 'neutral', 'session-channel-tag'));
  if (remote) chips.push(chip('detached', 'neutral', 'session-detached'));
  if (s.chief_lane === true) chips.push(chip('chief', 'neutral', 'session-chief-lane'));
  const ago = fmtAgo(s.started_at);
  // The Board's own "status · age", from this poll's Board
  // placement: the same formatter and words as the Board's row. The word
  // is dropped where the attention chip already says it; the age
  // stays. No placement (null) shows neither.
  const status = sessionStatusParts(s.board_status, s.board_age_seconds, {
    chief: isChief,
    hideStatus: !!attention,
  });
  // The folder name, not the full Windows path that wrapped to four lines
  // on a phone. The full path is the row's hover hint and the
  // row menu's Copy path.
  return sessionRowMeta({
    // The model follows the folder; `model` is the transcript's live answer
    // over the launch flag (src/session_model.py), absent when unknown.
    metaHead: projectFolder(s),
    metaModel: s.model || '',
    meta: status.status,
    metaTail: [status.age, ago ? 'up ' + ago : ''],
    chips: chips,
  });
}

// The row menu's items in three blocks: open, manage, end (Quit session last).
function sessionMenuItems(s, kebab, isChief, remote) {
  const open = openItems(s, kebab, remote);
  const manage = [
    command('rename', {
      onTap: function () { openSessionRename(s); },
    }),
    command('copyPath', {
      dataset: { item: 'session-copy-path-btn', track: 'sessions.copy-path' },
      hidden: isPhoneLayout() || !s.project_dir,
      onTap: function () { copyProjectPath(s.project_dir); },
    }),
    command('copyLink', {
      dataset: { item: 'session-copy-link-btn', track: 'sessions.copy-link' },
      hidden: !isDesktopClient(),
      onTap: function () { copySessionLink(s); },
    }),
    command('restart', {
      dataset: { item: 'session-restart-btn', track: 'sessions.restart' },
      // The server's own verdict: null only where its restart route would act.
      hidden: s.restart !== null,
      onTap: function () { restartFromMenu(s); },
    }),
    command('handToChief', {
      dataset: { item: 'session-hand-chief-btn', track: 'sessions.hand-to-chief' },
      hidden: !canHandToChief(s),
      onTap: function () { handToChief(s); },
    }),
    command('releaseFromChief', {
      dataset: { item: 'session-release-chief-btn', track: 'sessions.release-from-chief' },
      hidden: !canReleaseFromChief(s),
      onTap: function () { releaseFromChief(s); },
    }),
  ];
  // The chief's own controls close the manage block.
  if (isChief) Array.prototype.push.apply(manage, chiefMenuItems(kebab, s.alive !== false));
  const end = [
    command('compact', {
      dataset: { item: 'session-compact-btn', track: 'sessions.compact' },
      hidden: !canCompact(s),
      onTap: function () { compactSession(s); },
    }),
    compactQuitItem(s),
    command('quit', {
      dataset: { item: 'action-stop-close' },
      onTap: function () { stopSession(s); },
    }),
  ];
  return inGroup('open', open).concat(inGroup('manage', manage), inGroup('end', end));
}

// The first block: what opens the session or a view of it.
function openItems(s, kebab, remote) {
  const links = laneLinkItems(function () { return s; }, kebab, {
    issue: { item: 'session-issue-btn', track: 'sessions.issue' },
    brief: { item: 'session-brief-btn', track: 'sessions.brief' },
  });
  return [
    {
      dataset: { item: 'session-terminal-btn' }, glyph: 'terminal',
      label: 'Terminal', ariaLabel: 'Open terminal',
      hidden: remote,
      onTap: function () { openSession(s, 'terminal'); },
    },
    {
      dataset: { item: 'session-chat-btn' }, glyph: 'messages-square',
      label: 'Chat', ariaLabel: 'Open chat',
      hidden: !hasTranscriptReader(s),
      onTap: function () { openSession(s, 'chat'); },
    },
    links[0],
    links[1],
    {
      dataset: { item: 'session-tasks-btn', track: 'sessions.background-tasks' }, glyph: 'clipboard-list',
      label: 'Background tasks', ariaLabel: 'Show background tasks',
      hidden: isPhoneLayout() || !hasBackgroundTasks(s),
      onTap: function () { openBackgroundTasks(s); },
    },
    {
      dataset: { item: 'session-links-btn', track: 'sessions.links' }, glyph: 'link',
      label: 'Links', ariaLabel: 'Show links',
      hidden: isPhoneLayout() || !hasLinks(s),
      onTap: function () { openLinks(s); },
    },
    command('processes', {
      dataset: { item: 'session-processes-btn', track: 'sessions.processes' },
      hidden: isPhoneLayout() || !s.load,
      onTap: function () { openLaneProcesses(s); },
    }),
    {
      dataset: { item: 'session-open-window-btn' }, glyph: 'monitor',
      label: 'Open in new window', ariaLabel: 'Open in a new window',
      hidden: remote || !isDesktopClient(),
      onTap: function () { openWindowFromMenu(s); },
    },
  ];
}

// One shared command with this menu's own hook, gate and action.
function command(name, own) {
  return Object.assign({}, SESSION_COMMANDS[name], own);
}

function inGroup(group, items) {
  return items.map(function (item) { return Object.assign({ group: group }, item); });
}

// A menu's Restart: ask, then quit and resume the same conversation. The view of
// the old session closes; the list is refreshed either way, since a failed start
// still stopped the old one.
export async function restartFromMenu(s) {
  if (await confirmAndRestart(s.session_id, sessionTitle(s))) closeViewOf(s.session_id);
  fetchSessions.fresh().catch(function () {});
}

// A menu's Compact: Claude Code's /compact in one tap, through the same verified
// /input route Chat's Send uses, so the toast says what actually happened.
export function compactSession(s) {
  if (!canCompact(s)) return;
  sendSessionMessage(s.session_id, '/compact').then(
    function (verdict) {
      const outcome = sendOutcome(verdict);
      toast('Compact: ' + outcome.text, outcome.kind, { icon: SESSION_COMMANDS.compact.glyph });
    },
    function (exc) { apiFailToast('Compact failed', exc); }
  );
}

// The row menu's Open in new window. With the server's window mirroring
// off there is no window to open, so the item says so instead of silently
// doing nothing.
async function openWindowFromMenu(s) {
  if (!(await openPcWindow(s))) {
    toast('Window mirroring is off in the server config', 'error');
  }
}

// The row menu's Copy path: the toast names the path, so a phone (with no
// hover) still sees the full path the row's context line now leaves out.
export async function copyProjectPath(path) {
  try {
    await writeClipboard(path);
    toast('Copied ' + path, 'good');
  } catch (exc) {
    apiFailToast('Could not copy the path', exc);
  }
}

// Open (or focus) the session's PC Edge --app window through the mirror
// route. Resolves true when a window is now showing it; false when the server
// has window mirroring disabled, so the caller can fall back to the page. A
// request failure toasts and resolves true: the caller must not then open a
// second view on top of the error.
async function openPcWindow(s) {
  try {
    const r = await jsonApi(
      sessionRoute(s.session_id, '/mirror'),
      { method: 'POST' }
    );
    if (!(r && r.mirrored)) return false;
    toast(
      (r.action === 'focused' ? 'Focused ' : 'Opened ') +
        sessionTitle(s) + ' window',
      'good',
      { icon: 'monitor' }
    );
  } catch (exc) {
    apiFailToast('Open window failed', exc);
  }
  return true;
}

// Open a session when its row (or its kebab's Terminal / Chat item) is
// tapped — the Board drawer's Chat / Terminal button calls this too.
// `mode` forces 'terminal' or 'chat'; without it the session opens
// in the mode it was last viewed in (session-overlay.js), a detached
// session always in Chat, and a first open in Chat unless Settings says
// Terminal. Everything renders in the page. The one exception is the
// "Open sessions in a new window" setting (off by default) on a desktop
// browser: a full-control session's terminal then opens in a dedicated PC
// Edge --app window — the same window a new-session launch opens — so it can
// be closed without fear while the session keeps running headless. A second
// tap focuses that window rather than spawning a duplicate. The kebab's "Open in new
// window" reaches the same window with the setting off.
export async function openSession(s, mode) {
  const resolved = resolveSessionMode(s, mode);
  if (opensInPcWindow() && s.kind !== 'remote' && resolved === 'terminal') {
    // Mirroring disabled server-side falls through to the in-page terminal.
    if (await openPcWindow(s)) return;
  }
  openSessionOverlay(s, resolved);
}

// Resolves true only once the host took the quit. `opts.onSend` runs once every
// guard has passed, before the request.
export async function stopSession(s, opts) {
  // No confirm — one tap quits. The quit is graceful
  // (the agent's own quit, then force-fallback) and a mis-tap is resumable,
  // so a confirmation dialog is just friction. The exceptions are the fleet
  // chief, the one session a mis-tap shouldn't take down, and a Telegram
  // session, whose bot goes offline with it. Every surface quits through here.
  if (isChiefSession(s) && !(await confirmDialog(CHIEF_QUIT_CONFIRM))) return false;
  // While Telegram sessions are hidden nothing may quit one: a caller may pass
  // a stripped {session_id, name} with no label, so resolve the
  // full record first. The refusal names how to get the control back.
  const full = (state.sessions || []).find(function (x) { return x.session_id === s.session_id; });
  if (isHiddenChannel(full || s)) {
    toast('Telegram sessions are protected — turn off "Hide Telegram sessions" in Settings to quit one.', 'error');
    return false;
  }
  if (isChannelSession(s) && !(await confirmDialog(channelQuitConfirm(s)))) return false;
  if (opts && opts.onSend) opts.onSend();
  stopping.add(s.session_id);
  redrawSessions();
  const verdict = await runSensitiveAction({
    key: 'stop:' + s.session_id,
    pending: 'Quitting ' + s.name + '…',
    icon: 'octagon-x',
    run: function () {
      return jsonApi(
        sessionRoute(s.session_id, '/stop'),
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ mode: 'quit' }),
        }
      );
    },
    done: function () { return 'Quit sent to ' + s.name; },
    failPrefix: 'Quit failed',
    unconfirmed: 'Quit of ' + s.name + ' not confirmed — check the session list before trying again.',
  });
  if (verdict.outcome !== SensitiveOutcome.DONE) {
    // A dropped second tap leaves the first quit's mark; a failed or
    // unconfirmed one must not claim the session is closing.
    if (verdict.outcome !== SensitiveOutcome.DROPPED) {
      stopping.delete(s.session_id);
      redrawSessions();
    }
    return false;
  }
  // The overlay showing this session closes whichever pane is up —
  // a detached session viewed in Chat has no state.terminal to key on.
  if (state.sessionView &&
      state.sessionView.session.session_id === s.session_id) {
    closeSessionOverlay();
  }
  setTimeout(fetchSessions.fresh, 1500);
  return true;
}

// The card has something true to show: a live read, or last-known rows.
function sessionsKnown() {
  return state.sessionsReadAt > 0 ||
    state.sessions.some(function (s) { return !isHiddenChannel(s); });
}

function applySessions(body) {
  sessionsApplied = true;
  state.sessions = body.sessions || [];
  // A stopped row has left: forget its mark.
  stopping.forEach(function (id) {
    if (!state.sessions.some(function (x) { return x.session_id === id; })) stopping.delete(id);
  });
  // Unknown (null) unless the server said a number: never read as zero.
  state.chiefQuestions = typeof body.chief_questions === 'number' ? body.chief_questions : null;
  state.ownerChecks = typeof body.owner_checks === 'number' ? body.owner_checks : null;
  if (sessionsKnown()) setAsyncState(els.sessionsState, 'ready');
  renderSessions();
}

// A list (live or last-known) is on screen; before that a redraw would only
// flash the empty state.
let sessionsApplied = false;

// Draw the list again (new config or agents), only once there is one.
export function redrawSessions() {
  if (sessionsApplied) renderSessions();
}

// Resolves true once a live list landed, so boot can retry a failed first read.
// One session-list read in flight per page: the poll, a visit and an open share it.
export const fetchSessions = singleFlight(readSessions);

async function readSessions() {
  try {
    const body = await jsonApi('/api/claude-code/sessions');
    state.sessionsReadAt = Date.now();
    applySessions(body);
    // A live read only: a saved list's failure is old news.
    toastCompactFailures();
    saveSnapshot('sessions', body);
    return true;
  } catch (exc) {
    // Sessions polling is best-effort — don't spam toasts.
    logPollFailure('sessions fetch failed', exc);
    failedFetchState(els.sessionsState, sessionsKnown(), state.sessionsReadAt, 'the sessions', retrySessions);
    return false;
  }
}

// Only a tap says "reading" again: a poll would rebuild the Retry button.
function retrySessions() {
  setAsyncState(els.sessionsState, 'loading', { message: 'Reading sessions…' });
  fetchSessions.fresh();
}

// First paint: the list this device last saw, drawn before any request. A
// live list that already landed wins.
export function paintLastKnownSessions() {
  if (state.sessionsReadAt) return;
  const snap = readSnapshot('sessions');
  if (!snap) return;
  // A saved list's CPU figures say nothing about now.
  applySessions(Object.assign({}, snap.body, {
    cpu: null,
    sessions: (snap.body.sessions || []).map(function (s) { return Object.assign({}, s, { load: null }); }),
  }));
}

// The usage meter's one endpoint: both tabs' meters render from
// this poll, which runs whatever tab is up, so the Coding tab never depends
// on the Board having been opened and the two can never disagree. Both
// heavy agents are always listed, in the same order, whatever the model
// picker says, so there is no selection to race.
const QUOTA_ERROR_LINES = [
  { harness: 'claude', label: 'Claude Code', state: 'error' },
  { harness: 'codex', label: 'Codex', state: 'error' },
];

export async function fetchRateLimits() {
  try {
    const body = await jsonApi('/api/rate-limits');
    renderUsage(body.quota_lines);
  } catch (exc) {
    logPollFailure('rate-limits fetch failed', exc);
    renderUsage(QUOTA_ERROR_LINES);
  }
}

// --------------------------------------------------- rename dialog
//
// One dialog shared by the Coding tab's row rename button and the Board
// tab's drawer rename button (board.js imports openSessionRename), the same
// way #renameDialog is shared across the Apps tab's rename affordances.
// ``onDone`` lets a caller optimistically patch its own view of the session
// instead of always re-fetching (the Board drawer stays open across a
// rename, and patching shows the new title without waiting on a poll).
let renameSessionTarget = null;
let renameSessionOnDone = null;
let sessionLinkFeedbackTimer = null;

// The provider-native session URL, resolved per agent by the server as
// `web_url` (Claude's captured `claude.ai/code/session_…` remote-control
// link, Antigravity's `antigravity.google.com/r/…` Remote Control link,
// Copilot's configured web view plus its task id) — '' when this session has
// none. It is the link that keeps working without this launcher, so every
// copy affordance — this dialog and both ⋮ Copy link items — resolves
// through here and can never hand back two different strings for one session.
export function providerWebUrl(s) {
  return s ? String(s.web_url || '') : '';
}

// The server's reason a session has no provider link (`web_url_note`, set for
// Antigravity) — '' when it has one or the agent states none.
export function providerLinkNote(s) {
  return s && !providerWebUrl(s) ? String(s.web_url_note || '') : '';
}

// ⋮ Copy link, from a list row and from the session bar alike. The
// launcher's own ?session= URL is tailnet-gated by design — the terminal
// endpoints refuse anything that did not arrive from 100.64.0.0/10 — and
// dies with the launcher, so it is the fallback, not the answer. The
// provider's link opens anywhere. The toast names which one went to the
// clipboard: a silent fallback could bring the launcher link back unnoticed.
// Unlike ?terminal=, ?session= never claims PC-mirror ownership.
//
// The list's own row wins over `s`, which may be older than the last poll, or
// the bare {session_id, name} a ?session= deep link opens with.
const PROVIDER_NAMES = { claude: 'Claude', copilot: 'Copilot', antigravity: 'Antigravity' };

export function copySessionLink(s) {
  const row = (state.sessions || []).find(function (x) {
    return x.session_id === s.session_id;
  }) || s;
  const web = providerWebUrl(row);
  const url = web || window.location.origin + window.location.pathname +
    '?session=' + encodeURIComponent(row.session_id);
  const note = providerLinkNote(row);
  const fallback = 'Launcher link copied: works only while the launcher runs, on the tailnet';
  const message = web
    ? (PROVIDER_NAMES[row.agent] || 'Provider') + ' web link copied'
    : (note ? note + '. ' + fallback : fallback);
  // iOS only allows a clipboard write inside the tap gesture: the write
  // starts synchronously from the click handler.
  writeClipboard(url).then(
    function () { toast(message, 'good', { icon: 'link' }); },
    function (exc) { apiFailToast('Copy link failed', exc); }
  );
}

// Whether the open session could still gain a provider link: its card or task
// id is written after launch, and Copy link reads the list's row, so the list
// poll keeps running under the session view until the link is there.
export function openSessionAwaitsLink() {
  const v = state.sessionView;
  if (!v) return false;
  const row = (state.sessions || []).find(function (x) {
    return x.session_id === v.session.session_id;
  });
  if (!row) return true;
  return row.kind === 'pty' && !!PROVIDER_NAMES[row.agent] && !row.web_url;
}

// Agents whose Rename dialog carries the link row: the ones with a web view
// of their sessions (Codex keeps the row to say it has none yet).
const LINK_ROW_AGENTS = ['claude', 'codex', 'copilot', 'antigravity'];

export function openSessionRename(s, onDone) {
  renameSessionTarget = s;
  renameSessionOnDone = onDone || null;
  els.sessionRenameInput.value = sessionTitle(s);
  const supportsLinkRow = s.kind !== 'remote' && LINK_ROW_AGENTS.includes(s.agent);
  const webUrl = providerWebUrl(s);
  els.sessionRenameHeading.textContent = supportsLinkRow ? 'Rename / link' : 'Rename session';
  els.sessionLinkRow.hidden = !supportsLinkRow;
  els.sessionLinkInput.value = webUrl || 'Not available yet';
  els.sessionLinkInput.title = providerLinkNote(s);
  els.sessionLinkCopy.disabled = !webUrl;
  els.sessionLinkCopy.title = webUrl ? 'Copy link' : (providerLinkNote(s) || 'Web link not available yet');
  els.sessionLinkCopy.setAttribute(
    'aria-label', webUrl ? 'Copy session link' : 'Session web link not available yet'
  );
  window.clearTimeout(sessionLinkFeedbackTimer);
  els.sessionLinkCopy.classList.remove('is-copied');
  els.sessionRenameDialog.showModal();
}

// Send from a session's Chat mode. The chat pane's
// composer and the Board drawer's post to the same kind-agnostic /input
// route: a PTY session submits with the host's framing, settle
// and ingest verification; a detached session is typed into
// its PC console by PID and can only ever answer ``delivered: "unconfirmed"``.
// The row's old Send message dialog is gone — the composer covers
// both kinds — so the gate, the request and the outcome wording live here
// once. The row menu that used to open that dialog still exists (it is the
// kebab's menu), but it no longer carries a Send item.

// A detached session whose agent the registry says was never probed for
// console input (``console_input: false`` from /api/agents). Only an explicit
// false refuses: the boot fallback list carries no flag until that fetch
// lands, and "not known yet" must not grey Send out for the whole open — the
// session-host still refuses an unprobed agent with a 502 console_failed.
export function detachedSendRefused(s) {
  if (!s || s.kind !== 'remote') return false;
  const known = (state.agents || []).find(function (a) { return a.id === s.agent; });
  return !!known && known.console_input === false;
}

// Whether /compact applies: a Claude session (a missing agent reads as
// Claude, as session-transcript.js's hasTranscriptReader does) whose input
// route is open — a detached agent never probed for console input is not.
// Shared by the row and session ⋮ menus and the Telegram sessions popup.
export function canCompact(s) {
  return !!s && (s.agent || 'claude') === 'claude' && !detachedSendRefused(s);
}

// /input is passkey-gated (middleware `_TERMINAL_GUARD_RULES`), so the
// request carries the terminal token — without it a phone behind a configured
// passkey gate gets a 401, which api() turns into the sign-in sheet. Loopback
// and an unconfigured gate resolve '' and the header is simply left off.
export async function sendSessionMessage(sid, text) {
  return terminalJsonApi(
    sessionRoute(sid, '/input'),
    { method: 'POST', body: { data: text, submit: true } }
  );
}

// Whether ⋮ Interrupt applies: a full-control session, since a detached one has
// no PTY to press a key in, and never a hidden Telegram session.
export function canInterrupt(s) {
  return !!s && s.kind !== 'remote' && !isHiddenChannel(s);
}

// ⋮ Interrupt: the agent's interrupt key into the session's PTY (the server
// picks it and names it in `key`). Passkey-gated like /input.
export async function interruptSession(sid) {
  return terminalJsonApi(sessionRoute(sid, '/interrupt'), { method: 'POST' });
}

// The toast for one successful /input answer: `{ text, kind }`. Each verdict
// gets its own words, because folding them into "sent" is exactly what
// the delivery bugs came from. The failures never get here — a payload the
// terminal never echoed (502 not_ingested), a console that did not take the
// keystrokes (502 console_failed), an exited session (409) all throw, and
// the caller toasts them as "Send failed" with the text kept.
//
// `opts.watch`: the caller will look for evidence the agent took an
// unconfirmed send (Chat reads the transcript it already polls), so the
// verdict says "Sent" and carries `watch: true`; the warning is that look's to
// raise, as NOT_PICKED_UP. A caller that cannot look keeps the old wording,
// because "Sent" with nothing behind it would pass an unchecked send silently.
export const NOT_PICKED_UP = {
  text: 'Sent, but the agent hasn’t picked it up. Your text is back in the box',
  kind: 'error',
};

export function sendOutcome(verdict, opts) {
  const v = verdict || {};
  // Detached: a console has no output stream, so this is the best a
  // successful send can ever be — not a failure.
  if (v.delivered === 'unconfirmed') {
    return { text: 'Sent, not confirmed: typed into the PC console', kind: '' };
  }
  switch (submitState(v)) {
    case SubmitState.CONFIRMED:
      return { text: 'Sent', kind: 'good' };
    case SubmitState.UNCONFIRMED:
      // A short payload or a bare submit: Enter went in, nothing checked it.
      if (opts && opts.watch) return { text: 'Sent', kind: '', watch: true };
      return { text: 'Sent, not confirmed: nothing verified the agent took it', kind: '' };
    case SubmitState.PENDING:
      // 202: in the agent's composer, Enter still with the watcher.
      return { text: 'Queued: the agent is busy, Enter goes in once it settles', kind: '' };
    case SubmitState.NOT_SUBMITTED:
      return { text: 'Not submitted: the text reached the agent but Enter was never sent', kind: 'error' };
    default:
      break;
  }
  // An older session-host carries no submit_state; only an
  // explicit `delivered: true` reads as a landing.
  if (v.delivered === true) return { text: 'Sent', kind: 'good' };
  return { text: 'Sent, not confirmed', kind: '' };
}

function wireSessionRenameDialog() {
  els.sessionRenameCancel.addEventListener('click', function () {
    els.sessionRenameDialog.close();
  });
  els.sessionLinkCopy.addEventListener('click', async function () {
    try {
      await writeClipboard(els.sessionLinkInput.value, { host: els.sessionLinkCopy });
      els.sessionLinkCopy.classList.add('is-copied');
      window.clearTimeout(sessionLinkFeedbackTimer);
      sessionLinkFeedbackTimer = window.setTimeout(function () {
        els.sessionLinkCopy.classList.remove('is-copied');
      }, 650);
      toast('Session link copied', 'good', { icon: 'link' });
    } catch (exc) {
      apiFailToast('Copy link failed', exc);
    }
  });
  els.sessionRenameForm.addEventListener('submit', async function (ev) {
    ev.preventDefault();
    if (!renameSessionTarget) return;
    const title = els.sessionRenameInput.value.trim();
    try {
      const reply = await jsonApi(
        sessionRoute(renameSessionTarget.session_id, '/rename'),
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ title }),
        }
      );
      els.sessionRenameDialog.close();
      // The session is renamed; its Life OS conversation not following says so.
      if (syncFailed(reply && reply.life_os_sync)) {
        toast(reply.life_os_sync.error, 'error');
      }
      if (renameSessionOnDone) {
        renameSessionOnDone(title);
      } else {
        await fetchSessions.fresh();
      }
    } catch (exc) {
      apiFailToast('Rename failed', exc);
    }
  });
}

export function wireSessions() {
  wireLaneLoad(openSession);
  // No sessions yet: a session starts from a project.
  const sessionsEmptyAction = document.getElementById('sessionsEmptyAction');
  if (sessionsEmptyAction) {
    sessionsEmptyAction.addEventListener('click', function () {
      revealInCard(document.querySelector('details.projects-card'));
    });
  }
  wireSessionRenameDialog();
}
