/* The #resume/<conversation-id> deep link: another fleet app opens one
 * Claude conversation in this launcher's session view.
 *
 * Shape: `#resume/<id>`, or `#resume/<id>?project=<coding project id>` where
 * the linking app knows the project (the server then reads one folder instead
 * of scanning). One server call resolves it
 * (`GET /api/claude-code/resolve-conversation/<id>`): a live session on that
 * conversation is opened as it is, and only a conversation with no live
 * session is launched resumed. The server re-checks under a per-conversation
 * lock at launch, so two clicks never start two sessions on one
 * conversation. The link carries the id only, never a token: the routes keep
 * the passkey gate of every session open.
 *
 * The hash is cleared as soon as it is read, so a reload or a Back press
 * never re-runs it, and the browser's Back returns to the linking app.
 */

import { apiFailToast, toast } from '../api.js';
import { state } from '../state.js';
import { forgetSessionOrigin, openSessionOverlay } from '../sessions/session-overlay.js';
import { fetchSessions } from '../sessions/sessions.js';
import { usage } from '../shell/usage.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { estimateTermSize } from './launch-size.js';

const ID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const PROJECT_RE = /^[A-Za-z0-9_.-]{1,128}$/;

// `{id, project}` from a location hash, or null when it is not a resume link.
// A malformed id is still a link (`id: ''`), so it gets a toast, not silence.
export function parseResumeHash(hash) {
  const m = /^#resume\/([^?]*)(?:\?(.*))?$/.exec(String(hash || ''));
  if (!m) return null;
  const id = decodeURIComponent(m[1]).trim().toLowerCase();
  const project = new URLSearchParams(m[2] || '').get('project') || '';
  return { id: ID_RE.test(id) ? id : '', project: PROJECT_RE.test(project) ? project : '' };
}

function clearHash() {
  window.history.replaceState({}, '', window.location.pathname + window.location.search);
}

function elapsed(t0) {
  return Math.round(performance.now() - t0);
}

// The list's own row when it has one (it carries the fields the overlay's
// mode pick reads, decorated); else the session-host row the server sent.
function listedSession(sid, fallback) {
  return (state.sessions || []).find(function (s) { return s.session_id === sid; }) || fallback;
}

async function launchResumed(link, found, t0) {
  const size = estimateTermSize();
  // Always the page's own session view, whatever the PC-window setting: the
  // link's promise is "show it here".
  const payload = {
    agent: 'claude', mode: 'pty', resume_id: link.id,
    in_page: true, rows: size.rows, cols: size.cols,
  };
  toast('Resuming ' + (found.name || 'conversation') + '…', 'ok');
  const body = await terminalJsonApi('/api/apps/' + encodeURIComponent(found.app_id) + '/launch', {
    method: 'POST', body: payload,
  });
  if (!body || !body.session) throw new Error('The launch returned no session');
  openSessionOverlay(body.session);
  forgetSessionOrigin();
  fetchSessions().catch(function () {});
  usage.track('resume-link.launched');
  console.info('[resume-link] launched ' + link.id.slice(0, 8) + ': overlay open in ' + elapsed(t0) + ' ms');
}

let inFlight = '';

// Open the conversation a resume link names. Resolves once the overlay is
// open or a toast has said why not; never rejects.
export async function openResumeLink(link) {
  if (!link) return;
  clearHash();
  if (!link.id) {
    toast('That link does not name a Claude conversation', 'warn');
    return;
  }
  if (inFlight === link.id) return;
  inFlight = link.id;
  const t0 = performance.now();
  try {
    const q = link.project ? '?project=' + encodeURIComponent(link.project) : '';
    const found = await terminalJsonApi('/api/claude-code/resolve-conversation/' + link.id + q);
    if (found.live_sid) {
      openSessionOverlay(listedSession(found.live_sid, found.session));
      forgetSessionOrigin();
      usage.track('resume-link.live');
      console.info('[resume-link] live ' + link.id.slice(0, 8) + ': overlay open in ' + elapsed(t0) + ' ms');
    } else if (found.busy) {
      toast('That conversation is already running in a Claude session on this PC: open it from the Code tab', 'warn');
    } else if (!found.app_id) {
      toast('That conversation ran in a folder that is not a Coding project here', 'warn');
    } else if (!found.resumable) {
      toast('That conversation cannot be resumed (it has no prompt of its own)', 'warn');
    } else {
      await launchResumed(link, found, t0);
    }
  } catch (exc) {
    // The id's first 8 characters, as the logs show it: a whole one wraps mid-id on a phone.
    if (exc && exc.status === 404) toast('This PC has no conversation ' + link.id.slice(0, 8) + '…', 'warn');
    else apiFailToast('Could not open the conversation', exc);
  } finally {
    inFlight = '';
  }
}

// The link in the page's own URL, for boot to open once it is ready.
export function pendingResumeLink() {
  return parseResumeHash(window.location.hash);
}

// A link followed while the page is already open (same tab, new hash).
export function wireResumeLink() {
  window.addEventListener('hashchange', function () {
    const link = parseResumeHash(window.location.hash);
    if (link) openResumeLink(link);
  });
}
