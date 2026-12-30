/* Live now: one row per session running in the Life OS checkout, above the
 * skills, read from the session host so a session shows before Life OS has
 * recorded its conversation. A tap opens its session view; its kebab renames
 * it, the same rename as everywhere else. While the group shows, the
 * conversation list leaves those conversations out. It steps aside during a
 * search, whose results keep every match with its own live mark.
 */

import { els, state } from '../state.js';
import { jsonApi, logPollFailure } from '../api.js';
import { startPoll } from '../_vendored/data/poll/poll.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { actionRow, ACTION_ROW_MENU } from '../widgets/action-rows.js';
import { fmtDuration } from '../shared/format.js';
import { sessionTitle } from '../shared/session-title.js';
import { fetchSessions, openSession, openSessionRename } from '../sessions/sessions.js';
import { liveMark } from './convo-list.js';

const POLL_MS = 5000;
const STATE_WORDS = { running: 'Running', waiting: 'Waiting for you', unknown: 'Status not known' };
// The title an agent shows before it has named the conversation.
const UNNAMED_TITLES = /^[^\p{L}\p{N}]*(claude( code)?|codex)$/iu;

const menu = createRowMenu({ className: 'project-menu lifeos-menu', placement: ACTION_ROW_MENU });

let sessions = [];
// null until the first answer: nothing is drawn, so nothing reads as "none".
let available = null;
let scope = null;
let searching = false;
let membership = '';
let onMembership = function () {};
let onPaint = function () {};
let poll = null;

function shownSessions() {
  return scope
    ? sessions.filter(function (s) { return s.name === scope.name || s.name === scope.id; })
    : sessions;
}

// The conversation ids the group is showing, which the list leaves out.
export function liveConversationIds() {
  const ids = new Set();
  if (searching || !available) return ids;
  shownSessions().forEach(function (s) {
    (s.conversations || []).forEach(function (id) { ids.add(id); });
  });
  return ids;
}

export function setLiveNowView(newScope, isSearching) {
  scope = newScope;
  searching = isSearching;
  paint();
}

function liveTitle(s) {
  return sessionTitle(UNNAMED_TITLES.test(String(s.live_title || '').trim())
    ? Object.assign({}, s, { live_title: '' }) : s);
}

// The sessions list's own row when it has one: it carries the web link too.
function sessionOf(s) {
  const row = (state.sessions || []).find(function (x) { return x.session_id === s.session_id; });
  return Object.assign({}, s, row || {});
}

function openLive(s) {
  fetchSessions().catch(function () {});
  openSession(sessionOf(s));
}

function renameLive(s, title) {
  openSessionRename(Object.assign(sessionOf(s), { manual_title: title }), function () {
    refreshLiveNow();
    onMembership();
  });
}

function liveRow(s) {
  const title = liveTitle(s);
  const open = function () { openLive(s); };
  const mark = liveMark({ live: s.state });
  if (mark) mark.addEventListener('click', open);
  const row = actionRow({
    id: s.session_id,
    className: 'lifeos-live-row',
    title: title,
    metaSplit: true,
    meta: [
      STATE_WORDS[s.state] || STATE_WORDS.unknown,
      fmtDuration(s.age_seconds),
      title === s.name ? '' : s.name,
    ].filter(Boolean).join(' · '),
    label: 'Open ' + title,
    onMain: open,
    trailing: mark,
    kebabClass: 'lifeos-menu-anchor',
    kebabLabel: 'Session actions',
  });
  menu.attach(s.session_id, row.kebab, [
    {
      dataset: { item: 'lifeos-live-open', track: 'life-os.live-open' },
      glyph: 'messages-square', label: 'Open',
      onTap: open,
    },
    {
      dataset: { item: 'lifeos-live-rename', track: 'life-os.live-rename' },
      glyph: 'pencil', label: 'Rename',
      onTap: function () { renameLive(s, title); },
    },
  ]).dataset.surface = 'lifeos.live-menu';
  row.li.querySelector('.action-row-main').dataset.track = 'life-os.live-row';
  return row.li;
}

function paint() {
  const group = els.lifeOsLiveGroup;
  if (!group) return;
  const rows = available ? shownSessions() : [];
  const unknown = available === false;
  group.hidden = searching || (!unknown && !rows.length);
  els.lifeOsLiveUnknown.hidden = !unknown;
  els.lifeOsLiveCount.textContent = rows.length ? '(' + rows.length + ')' : '';
  els.lifeOsLiveList.replaceChildren.apply(els.lifeOsLiveList, rows.map(liveRow));
  menu.endRender();
  onPaint();
}

async function readLive() {
  if (state.tab !== 'lifeos') return;
  try {
    const body = await jsonApi('/api/skill-repo/live');
    available = body.available === true;
    sessions = body.sessions || [];
  } catch (exc) {
    logPollFailure('Life OS live sessions fetch failed', exc);
    available = false;
    sessions = [];
  }
  paint();
  const now = String(available) + '|' + sessions.map(function (s) {
    return s.session_id + ':' + (s.conversations || []).join(',');
  }).join('|');
  if (now !== membership) {
    membership = now;
    onMembership();
  }
}

export function refreshLiveNow() {
  if (poll) poll.kick();
}

// `onChange` runs when a session starts, ends or moves to another
// conversation, so the list under the group can be read again; `onRedraw` after
// each draw of the group.
export function wireLiveNow(onChange, onRedraw) {
  onMembership = onChange;
  onPaint = onRedraw;
  // Idle under the session view, which covers the group on a phone.
  poll = startPoll(readLive, POLL_MS, {
    activeWhile: function () { return state.tab === 'lifeos' && !state.sessionView; },
  });
  poll.kick();
}
