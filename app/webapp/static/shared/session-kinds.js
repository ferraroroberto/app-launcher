/* What kind of session a row is (chief, channel, relay, job run), the session
   commands' one set of names, and the confirm wording for quitting one. */

// Every menu that offers a session command takes its words, glyph and tone from
// here, so the Code list, the session view, the Board drawer and Life cannot
// name one action two ways. Interrupt leaves the session open; Quit session
// ends it.
export const SESSION_COMMANDS = {
  interrupt: { glyph: 'square', label: 'Interrupt', ariaLabel: 'Interrupt the current action' },
  compact: { glyph: 'chevrons-down-up', label: 'Compact', ariaLabel: 'Compact conversation' },
  compactQuit: { glyph: 'chevrons-down-up', label: 'Compact and quit', ariaLabel: 'Compact the session, then quit it' },
  restart: { glyph: 'rotate-ccw', label: 'Restart', ariaLabel: 'Restart session' },
  handToChief: { glyph: 'crown', label: 'Hand to chief', ariaLabel: 'Hand session to the chief' },
  releaseFromChief: { glyph: 'crown', label: 'Release from chief', ariaLabel: 'Release session from the chief' },
  rename: { glyph: 'pencil', label: 'Rename', ariaLabel: 'Rename session' },
  copyLink: { glyph: 'link', label: 'Copy link', ariaLabel: 'Copy session link' },
  copyPath: { glyph: 'copy', label: 'Copy path', ariaLabel: 'Copy the project path' },
  brief: { glyph: 'notebook-text', label: 'Brief', ariaLabel: 'Show the brief this session was started with' },
  processes: { glyph: 'gauge', label: 'Processes', ariaLabel: 'Show processes' },
  quit: { glyph: 'octagon-x', label: 'Quit session', ariaLabel: 'Quit session', danger: true },
};
// A row's swipe-right has room for the verb alone.
export const QUIT_SWIPE = { glyph: 'octagon-x', label: 'Quit', tone: 'danger' };

// The standing fleet chief (cross-tab parity): one label="chief"
// PTY session. Same label-first, name-fallback match everywhere a session
// might be the chief — a session-host that predates the label field still
// reports the chief's launch name, so the fallback keeps crown/tint/confirm
// working across that host's last pre-label run. Single source of truth for
// board.js (card rendering), sessions.js (Coding tab rows + stop guard), and
// terminal.js (overlay title) — do not re-derive this check independently.
export function isChiefSession(s) {
  return !!s && (s.label === 'chief' || (s.kind === 'pty' && s.name === 'chief'));
}
// The themed confirm's wording (confirmDialog, never a native
// confirm()). Same words as the native dialogs they replaced.
export const CHIEF_QUIT_CONFIRM = { title: 'Quit the chief session?', action: 'Quit' };

// A Telegram channel session: the session-host label is
// `telegram:<profile id>`, set only by the Life OS channel launch. Its
// "Telegram · Health" name is derived from the id, so the Board and the Coding
// tab need nothing but the label the host already echoes.
const CHANNEL_LABEL_PREFIX = 'telegram:';
export function isChannelSession(s) {
  return !!s && typeof s.label === 'string' && s.label.indexOf(CHANNEL_LABEL_PREFIX) === 0;
}
// A Life OS conversation the Telegram relay opened for a bot: label
// `relay:<profile id>`. The label itself is the chip, so a Board card reads as
// the bot's rather than the owner's own interactive session.
export function isRelaySession(s) {
  return !!s && typeof s.label === 'string' && s.label.indexOf('relay:') === 0;
}
// A scheduled job's own claude session: the session-state hook flags it when
// the job runner's env is present, and the Jobs card already tracks the run.
// Strict `true`, so a card without the field is an ordinary session.
export function isJobRunSession(s) {
  return !!s && s.job_run === true;
}
// A managed session has its conversation somewhere else (a Telegram chat, the
// Board chat bar) or is a job runner's own orchestrator, so it never counts as
// work waiting on the owner. Adding a managed kind is one more clause here.
export function isManagedSession(s) {
  return isChannelSession(s) || isChiefSession(s) || isJobRunSession(s);
}
export function channelSessionName(s) {
  if (!isChannelSession(s)) return '';
  const id = s.label.slice(CHANNEL_LABEL_PREFIX.length);
  return 'Telegram · ' + id.replace(/-/g, ' ').replace(/\b\w/g, function (c) { return c.toUpperCase(); });
}
export function channelQuitConfirm(s) {
  return {
    title: 'Quit the ' + channelSessionName(s) + ' session?',
    message: 'Its bot goes offline until you start it again.',
    action: 'Quit',
  };
}
export const CHIEF_RESTART_CONFIRM = {
  title: 'Restart the chief?',
  message: 'It will stop the current one gracefully and resume the same ' +
    'conversation (falling back to a fresh one only if nothing is resumable).',
  action: 'Restart',
};
