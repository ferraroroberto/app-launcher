/* Usage: what was opened and used over the last 30 days, in Settings ›
 * Activity.
 *
 * One read (GET /api/usage/origins) answers all three tabs. Each tab shows
 * only its own origin's figures (src/usage/origin.py decides the origin), so
 * a scripted sweep never moves yours, and no figure adds two tabs together.
 * Events and sessions with no known origin are in none of them; the note says
 * how many. No poll: it reads on open.
 */

import { jsonApi, logPollFailure } from '../api.js';
import { setAsyncState } from '../widgets/async-state.js';
import { plural } from '../shared/format.js';

const DAYS = 30;

const TABS = {
  you: { sessions: 'Your sessions', more: 'Most used', empty: 'Nothing from you' },
  lanes: {
    sessions: 'Sessions opened', more: 'Opened by', empty: 'Nothing from the chief or lanes',
    origins: [['chief', 'The chief'], ['lane', 'Lanes']],
  },
  scripted: {
    sessions: 'Sessions opened', more: 'Page activity', empty: 'Nothing from Jobs or tests',
    origins: [['job', 'Opened by Jobs'], ['test', 'Opened by tests']],
  },
};

// src/usage/origin_report.py's MOST_USED ids.
const MOST_USED = {
  'board-answers': 'Board answers sent',
  chat: 'Chat messages sent',
  apps: 'Apps tab opened',
};

let scope = 'you';
let report = null;
let request = 0;

function hourText(hour) {
  return String(hour).padStart(2, '0') + ':00';
}

function figure(label, value) {
  const li = document.createElement('li');
  li.className = 'activity-usage-figure';
  const name = document.createElement('span');
  name.className = 'activity-usage-figure-label';
  name.textContent = label;
  const out = document.createElement('span');
  out.className = 'activity-usage-figure-value';
  out.textContent = String(value);
  li.append(name, out);
  return li;
}

function sessionRows(mine) {
  const s = mine.sessions;
  const rows = [figure('Sessions', s.total), figure('A day on average', s.per_day)];
  if (scope === 'you') {
    rows.push(figure('On the phone', s.phone_share == null ? 'None yet' : Math.round(s.phone_share * 100) + '%'));
  }
  rows.push(figure('Busiest hours', s.peak_hours.length ? s.peak_hours.map(hourText).join(', ') : 'None yet'));
  return rows;
}

function moreRows(mine) {
  if (scope === 'you') {
    return mine.most_used.map(function (m) {
      return figure(MOST_USED[m.id] || m.id, m.per_day + ' a day');
    });
  }
  const rows = TABS[scope].origins.map(function (pair) {
    return figure(pair[1], mine.sessions.by_origin[pair[0]] || 0);
  });
  if (scope === 'scripted') {
    rows.push(
      figure('Page visits', mine.activity.visits),
      figure('Views', mine.activity.views),
      figure('Taps', mine.activity.taps),
    );
  }
  return rows;
}

function noteText() {
  const parts = [];
  if (report.counting_since) {
    parts.push('Origins recorded since ' + new Date(report.counting_since + 'T12:00:00')
      .toLocaleDateString('en-GB', { day: 'numeric', month: 'short' }) + '.');
  }
  const unknown = report.unknown;
  if (unknown.events || unknown.sessions_opened) {
    parts.push('Not counted on any tab, origin unknown: ' + plural(unknown.events, 'event', 'events')
      + ' and ' + plural(unknown.sessions_opened, 'session', 'sessions') + '.');
  }
  return parts.join(' ');
}

function caption() {
  const covered = report && report.covered_days;
  if (!covered || covered >= DAYS) return 'Last ' + DAYS + ' days';
  return 'Last ' + DAYS + ' days · averages over ' + plural(covered, 'day', 'days');
}

function render() {
  const host = document.getElementById('activityUsageState');
  const body = document.getElementById('activityUsageReport');
  const note = document.getElementById('activityUsageNote');
  const mine = report.scopes[scope];
  document.getElementById('activityUsageCaption').textContent = caption();
  note.textContent = noteText();
  note.hidden = !note.textContent;
  if (!mine.sessions.total && !mine.activity.events) {
    body.hidden = true;
    setAsyncState(host, 'empty', { message: TABS[scope].empty + ' in the last ' + DAYS + ' days.' });
    return;
  }
  document.getElementById('activityUsageSessionsTitle').textContent = TABS[scope].sessions;
  document.getElementById('activityUsageMoreTitle').textContent = TABS[scope].more;
  document.getElementById('activityUsageSessions').replaceChildren(...sessionRows(mine));
  document.getElementById('activityUsageMore').replaceChildren(...moreRows(mine));
  setAsyncState(host, 'ready');
  body.hidden = false;
}

async function load() {
  const ticket = ++request;
  const host = document.getElementById('activityUsageState');
  report = null;
  document.getElementById('activityUsageReport').hidden = true;
  document.getElementById('activityUsageNote').hidden = true;
  setAsyncState(host, 'loading', { message: 'Reading usage…' });
  let answer;
  try {
    answer = await jsonApi('/api/usage/origins?days=' + DAYS);
  } catch (exc) {
    logPollFailure('usage origins', exc);
    if (ticket !== request) return;
    setAsyncState(host, 'error', { message: 'Could not load usage.', retry: load });
    return;
  }
  // A reopen has asked again: its answer wins.
  if (ticket !== request) return;
  report = answer;
  render();
}

function press(next) {
  scope = next;
  document.querySelectorAll('#activityUsageScope [data-scope]').forEach(function (btn) {
    btn.setAttribute('aria-pressed', String(btn.dataset.scope === next));
  });
}

export function wireActivityUsage() {
  const row = document.querySelector('#paneSettings [data-sheet="activityUsageSheet"]');
  if (row) {
    // Every open starts on your own figures.
    row.addEventListener('click', function () { press('you'); load(); });
  }
  document.querySelectorAll('#activityUsageScope [data-scope]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      press(btn.dataset.scope);
      if (report) render();
    });
  });
}
