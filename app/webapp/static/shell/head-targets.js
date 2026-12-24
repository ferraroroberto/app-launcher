/* Where a tap on a page header's exception part lands: the place that names
 * what the part counts, and with one item that item itself.
 *
 * The Board and Jobs views load on their first open, so both are reached
 * through loadView().
 */

import { els } from '../state.js';
import { apiFailToast } from '../api.js';
import { openSettingsAt, setTab } from '../tabs.js';
import { loadView } from '../shared/lazy-views.js';
import { revealInCard } from '../widgets/dom-utils.js';

function inView(tab, open) {
  setTab(tab);
  loadView(tab).then(open).catch(function (exc) {
    apiFailToast('Could not open the ' + tab + ' tab', exc);
  });
}

// Sessions in Your turn: the one session's card with its drawer open, or the lane.
export function openWaitingSessions(sessions) {
  inView('board', function (view) {
    return sessions.length === 1
      ? view.board.openBoardCard(sessions[0].session_id)
      : view.board.openBoardCard('yours');
  });
}

// `kind` is a jobs-focus.js key: 'failing' or 'not-firing'.
export function openJobsInTrouble(kind) {
  inView('jobs', function (view) { return view.jobs.showJobsInTrouble(kind); });
}

export function openJobLastRun(jobId) {
  inView('jobs', function (view) { return view.jobs.showJobLastRun(jobId); });
}

export function openDownApp(appId) {
  setTab('apps');
  // A name typed in the filter could be hiding the row.
  if (els.appsFilterInput.value) {
    els.appsFilterInput.value = '';
    els.appsFilterInput.dispatchEvent(new Event('input', { bubbles: true }));
  }
  revealInCard(els.appsList.querySelector('li[data-id="' + CSS.escape(appId) + '"]'));
}

export function openRecap() {
  setTab('lifeos');
  revealInCard(document.getElementById('lifeOsRecap'));
}

export function openTelegramSetup() {
  openSettingsAt('channelsSheet');
}
