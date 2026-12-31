/* The session menu's Compact and quit: its item, the row's waiting state and
 * the toast for a failure. The server sends /compact, waits for it to finish
 * and stops the session; the page follows `compact_quit` on the session list. */

import { apiFailToast, sessionRoute, toast } from '../api.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { state } from '../state.js';
import { isChannelSession } from '../shared/session-kinds.js';
import { sessionTitle } from '../shared/session-title.js';
import { canCompact, fetchSessions } from './sessions.js';

export function isCompactQuitting(s) {
  return !!s.compact_quit && s.compact_quit.state !== 'failed'; // state-literal-exempt: compact_quit.py's own vocabulary
}

// Full-control Claude rows only: a detached row's Stop is a force kill, and the
// chief and the Telegram sessions are not quit from here (the server refuses
// the same ones).
export function compactQuitItem(s, isChief, remote) {
  return {
    dataset: { item: 'session-compact-quit-btn', track: 'sessions.compact-quit' },
    glyph: 'chevrons-down-up', label: 'Compact and quit',
    ariaLabel: 'Compact the session, then quit it',
    hidden: remote || isChief || isChannelSession(s) || !canCompact(s),
    disabled: isCompactQuitting(s), hint: 'Already compacting',
    onTap: function () { compactAndQuit(s); },
  };
}

async function compactAndQuit(s) {
  try {
    await terminalJsonApi(sessionRoute(s.session_id, '/compact-and-quit'), { method: 'POST' });
    toast('Compacting ' + sessionTitle(s) + ', then quitting', 'good', { icon: 'chevrons-down-up' });
  } catch (exc) {
    apiFailToast('Compact and quit failed', exc);
  }
  fetchSessions.fresh().catch(function () {});
}

// One toast per failure, however many polls still carry it.
const told = new Set();
export function toastCompactFailures() {
  state.sessions.forEach(function (s) {
    const c = s.compact_quit;
    if (!c || c.state !== 'failed') return; // state-literal-exempt: compact_quit.py's own vocabulary
    const key = s.session_id + ':' + c.at;
    if (told.has(key)) return;
    told.add(key);
    toast(sessionTitle(s) + ' left running: ' + c.reason, 'error');
  });
}
