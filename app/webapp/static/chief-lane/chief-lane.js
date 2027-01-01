/* Hand a session to the chief, or release it: the two actions of the session
 * menus (the Code list's row and the open session's bar), one path for both.
 *
 * The server says which one applies in the row's `chief_lane`: false offers
 * Hand to chief, true offers Release from chief, null offers neither (the chief
 * itself, a Telegram session, or a lane list that can't be read).
 *
 * A hand reads the issue off the session. When nothing names one, the server
 * answers `needs_issue` and the small dialog asks for the number. */

import { els } from '../state.js';
import { readNumberRow, showNumberRow } from '../_vendored/controls/row-control/number-row.js';
import { apiFailToast, sessionRoute, toast } from '../api.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { fetchSessions } from '../sessions/sessions.js';

export function canHandToChief(s) {
  return !!s && s.chief_lane === false;
}

export function canReleaseFromChief(s) {
  return !!s && s.chief_lane === true;
}

// The session the dialog asks about.
let asking = null;

function resultToast(r) {
  const where = r.managed
    ? 'Handed to the chief: ' + r.repo + '#' + r.number
    : 'Released from the chief';
  if (r.event !== 'sent') {
    toast(where + ', but its mailbox was not written, so tell it yourself', 'error');
  } else if (r.managed && !r.chief_live) {
    toast(where + '. No chief is running; it reads this when it starts', '', { icon: 'crown' });
  } else {
    toast(where, 'good', { icon: 'crown' });
  }
}

// Post the action; whether it is settled (done, or the dialog now asks).
async function post(s, body) {
  let r;
  try {
    r = await terminalJsonApi(sessionRoute(s.session_id, '/chief-lane'), { method: 'POST', body: body });
  } catch (exc) {
    apiFailToast(body.action === 'hand' ? 'Hand to chief failed' : 'Release failed', exc);
    fetchSessions.fresh();
    return false;
  }
  if (r.needs_issue) {
    askIssue(s, r.repo);
    return true;
  }
  // The open session's menu reads this row before the next poll lands.
  s.chief_lane = r.managed;
  resultToast(r);
  fetchSessions.fresh();
  return true;
}

export function handToChief(s) {
  return post(s, { action: 'hand' });
}

export function releaseFromChief(s) {
  return post(s, { action: 'release' });
}

function askIssue(s, repo) {
  asking = s;
  els.chiefLaneRepo.textContent = repo;
  showNumberRow(els.chiefLaneNumber, '');
  els.chiefLaneDialog.showModal();
}

export function wireChiefLane() {
  els.chiefLaneClose.addEventListener('click', function () { els.chiefLaneDialog.close(); });
  els.chiefLaneForm.addEventListener('submit', async function (ev) {
    ev.preventDefault();
    const number = readNumberRow(els.chiefLaneNumber);
    if (!asking || number === undefined) return;
    els.chiefLaneSubmit.disabled = true;
    const settled = await post(asking, { action: 'hand', number: number });
    els.chiefLaneSubmit.disabled = false;
    if (settled) els.chiefLaneDialog.close();
  });
}
