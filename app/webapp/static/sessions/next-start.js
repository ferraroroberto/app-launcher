/* "Waiting to start", the fold under the Sessions card's live rows: the queued
 * lanes the chief's drain would start next and what holds each one, from GET
 * /api/board/next-to-start. Read-only. The server decides every row and writes
 * every reason; nothing about the rules is worked out here.
 */

import { jsonApi, logPollFailure } from '../api.js';
import { singleFlight } from '../_vendored/data/poll/poll.js';
import { actionRow } from '../widgets/action-rows.js';

export const NEXT_START_POLL_MS = 30000;

const byId = function (id) { return document.getElementById(id); };

export const fetchNextStart = singleFlight(async function () {
  try {
    render(await jsonApi('/api/board/next-to-start'));
  } catch (exc) {
    logPollFailure('next lanes to start fetch failed', exc);
    // An old list would claim a hold that may be gone.
    render({ state: 'unknown', rows: [], summary: 'not known right now', empty: 'Could not read what starts next.' });
  }
});

function render(body) {
  const rows = document.createDocumentFragment();
  body.rows.forEach(function (r) { rows.appendChild(waitingRow(r)); });
  byId('nextStartList').replaceChildren(rows);
  byId('nextStartSummary').textContent = body.summary;
  byId('nextStartEmpty').textContent = body.empty;
  byId('nextStartEmpty').hidden = body.rows.length > 0;
  // No fleet-config on this PC: there is no queue to show.
  byId('nextStart').hidden = body.state === 'off';
}

function waitingRow(r) {
  return actionRow({
    className: 'next-start-row',
    title: r.title,
    userTitle: true,
    metaNode: waitingMeta(r),
    inert: true,
  }).li;
}

// "repo#N · reason" on one line: only the repo's name gives way on a phone.
function waitingMeta(r) {
  const meta = document.createElement('span');
  meta.className = 'action-row-meta next-start-meta';
  const repo = document.createElement('span');
  repo.className = 'action-row-meta-text';
  repo.textContent = r.repo;
  const rest = document.createElement('span');
  rest.className = 'next-start-reason';
  rest.textContent = '#' + r.number + ' · ' + r.reason;
  meta.append(repo, rest);
  return meta;
}
