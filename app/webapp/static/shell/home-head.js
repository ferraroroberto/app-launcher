/* Page-header context lines (one per tab): the one-line
 * status in each pane's vendored home-head. Pure render over shared state;
 * callers (sessions, apps, jobs and skills refreshes) invoke it whenever
 * their slice changes, and the .status slot ellipsizes on overflow by
 * contract.
 *
 * The header rule (every tab): the line
 * holds only the exceptions, each in its tone colour ("1 stalled · 1
 * needs you"), worst first, and falls back to the plain count when nothing is wrong. At
 * 390px that leaves about 22 characters, so at most two parts. Code, the
 * Board, Apps, Jobs, Life and Settings
 * are on it, all through the vendored renderHeadStatus
 * (_vendored/shell/home-head/home-head.js), which sorts exceptions by
 * severity: "stalled" (danger) shows before "needs you" (attention).
 * Each exception is a button to what it counts (head-targets.js); the plain
 * count is text.
 */

import { BOARD_POLL_MS, els, state } from '../state.js';
import { renderHeadStatus } from '../_vendored/shell/home-head/home-head.js';
import { isHiddenChannel, isOffBoard } from '../sessions/channel-sessions.js';
import { openQuestionCount } from '../board/chief-keys.js';
import { ownerNeedsCount } from '../board/owner/owner-needs.js';
import { sessionAttention } from '../widgets/glance.js';
import { setTabBadge } from '../tabs.js';
import { profileNeedsSetup } from '../settings/telegram-setup.js';
import { plural } from '../shared/format.js';
import { jobFailing, jobNotFiring } from '../shared/job-exceptions.js';
import {
  openDownApp, openJobsInTrouble, openRecap, openTelegramSetup, openWaitingSessions,
} from './head-targets.js';

// The CPU reading never hides, so a line that no longer fits beside it gets
// shorter instead: each part may carry a `short` form that still reads whole
// ("1 you" for "1 needs you"), worn only when the full line, measured at its
// natural width, would be cut by the slot's ellipsis (design.md page-header).
const fitted = new WeakSet();

// The health light's tap area reaches this far left of its mark, for a 44px
// target. Two tappable parts shorten to leave it that room; whatever is left
// decides the reach, so it stops where the last part starts.
const LIGHT_REACH = 34;

function healthLight(el) {
  return el.parentElement.querySelector(':scope > .health-light');
}

function fitLightReach(el) {
  const light = healthLight(el);
  if (!light) return;
  const last = el.querySelector('button.head-exception:last-of-type');
  const room = last
    ? Math.floor(light.getBoundingClientRect().left - last.getBoundingClientRect().right) : LIGHT_REACH;
  light.style.setProperty('--light-reach', Math.max(0, Math.min(LIGHT_REACH, room)) + 'px');
}

function fitHeadStatus(el) {
  const parts = el.querySelectorAll('.head-exception[data-short]');
  const wear = function (compact) {
    parts.forEach(function (p) { p.textContent = compact ? p.dataset.short : p.dataset.full; });
  };
  wear(false);
  // A hidden pane measures nothing; its observer refits once it is shown.
  if (!el.clientWidth) return;
  const text = document.createRange();
  text.selectNodeContents(el);
  const kept = healthLight(el) && el.querySelectorAll('button.head-exception').length > 1 ? LIGHT_REACH : 0;
  if (text.getBoundingClientRect().width > el.clientWidth - kept + 0.5) wear(true);
  fitLightReach(el);
}

// renderHeadStatus plus the compact forms. The slot's own size depends on its
// siblings, never on its text, so refitting on a resize cannot loop.
export function renderFittedHeadStatus(el, exceptions, fallback) {
  renderHeadStatus(el, exceptions, fallback);
  if (!el) return;
  const shorts = new Map();
  (exceptions || []).forEach(function (x) { if (x && x.short) shorts.set(x.text, x.short); });
  el.querySelectorAll('.head-exception').forEach(function (part) {
    const short = shorts.get(part.textContent);
    if (!short) return;
    part.dataset.full = part.textContent;
    part.dataset.short = short;
  });
  fitHeadStatus(el);
  if (!fitted.has(el)) {
    fitted.add(el);
    new ResizeObserver(function () { fitHeadStatus(el); }).observe(el);
  }
}

// Code: "N needs you" / "N stalled" from the Board's own column routing
// (glance.js sessionAttention), else "N sessions". The running-apps count
// is the Apps tab's, and git lives in the Projects card.
export function renderHomeHead() {
  const shown = state.sessions.filter(function (s) { return !isHiddenChannel(s); });
  const needsYou = [];
  const stalled = [];
  // The chief is listed but never waits on the owner (its chat bar is the way in).
  shown.filter(function (s) { return !isOffBoard(s); }).forEach(function (s) {
    const att = sessionAttention(s);
    if (att === 'stalled') stalled.push(s);
    else if (att === 'needs-you') needsYou.push(s);
  });
  const exceptions = [];
  if (needsYou.length) {
    exceptions.push({ text: needsYou.length + ' needs you', short: needsYou.length + ' you', tone: 'attention',
      target: function () { openWaitingSessions(needsYou); }, track: 'code.head-needs-you',
      label: 'Open ' + needsYou.length + ' needs you on the Board' });
  }
  if (stalled.length) {
    exceptions.push({ text: stalled.length + ' stalled', tone: 'danger',
      target: function () { openWaitingSessions(stalled); }, track: 'code.head-stalled',
      label: 'Open ' + stalled.length + ' stalled on the Board' });
  }
  // No count before there is one: "0 sessions" is a live read's answer.
  const counted = state.sessionsReadAt || shown.length;
  renderFittedHeadStatus(els.homeHeadStatus, exceptions,
    counted ? plural(shown.length, 'session', 'sessions') : '');
  renderOtherHeads();
  renderBoardBadge();
}

// How long a Board payload stays the badge's source: two polls, so a late
// response never hands the count back and forth between the two sources.
const BOARD_BADGE_FRESH_MS = 2 * BOARD_POLL_MS;

// The Board tab's badge: everything pending on the owner, visible from every
// tab, the same sum the Board's own "needs you" line adds up: the sessions in
// Your turn, the chief's unanswered questions, fleet-wide, and the owner
// checks still waiting (both kinds; one answered Later or Problem is out).
// While the Board is up its own payload is every part, so the badge matches
// the lanes, external sessions included. Everywhere else the sessions poll,
// which runs on every tab, carries each session's Board column and the
// question and owner-check counts, from the server's same routing and the
// same rules (chief-keys.js, owner-needs.js), so the badge stays live without
// polling /api/board off the Board. A count that could not be read adds
// nothing, never a made-up zero, so the badge is then a lower bound.
export function renderBoardBadge() {
  let sessions;
  let questions;
  let ownerChecks;
  if (state.board && Date.now() - state.boardFetchedAt < BOARD_BADGE_FRESH_MS) {
    sessions = ((state.board.columns || {}).your_turn || [])
      .filter(function (c) { return !isOffBoard(c); }).length;
    questions = openQuestionCount(state.chiefPlan);
    ownerChecks = ownerNeedsCount(state.board);
  } else {
    sessions = state.sessions.filter(function (s) {
      return !isOffBoard(s) && s.board_column === 'your_turn';
    }).length;
    questions = state.chiefQuestions;
    ownerChecks = state.ownerChecks;
  }
  setTabBadge('board', sessions + (questions || 0) + (ownerChecks || 0), 'waiting');
}

// Apps: "N down" while a tunnel's probe says down, else "N apps ·
// M running", where N is the Apps card's rows (trays and Code's projects
// are not apps here).
function renderAppsHead() {
  const apps = state.apps.filter(function (a) {
    return a.kind !== 'claude-code' && a.kind !== 'tray' && a.kind !== 'mini';
  });
  const down = apps.filter(function (a) {
    return a.kind === 'tunnel' && a.health === 'down';
  });
  const running = state.runningApps.length;
  renderFittedHeadStatus(
    els.appsHeadStatus,
    down.length ? [{ text: down.length + ' down', tone: 'danger',
      target: function () { openDownApp(down[0].id); }, track: 'apps.head-down',
      label: 'Open ' + down.length + ' down in the Apps list' }] : [],
    plural(apps.length, 'app', 'apps') + (running ? ' · ' + running + ' running' : '')
  );
}

// Jobs: "N failing" (a failed last run, or stuck, as the Board
// counts them) and "N not firing" (a schedule with no runs), else "N jobs".
function renderJobsHead() {
  const failing = state.jobs.filter(jobFailing).length;
  const notFiring = state.jobs.filter(jobNotFiring).length;
  const exceptions = [];
  if (failing) exceptions.push({ text: failing + ' failing', short: failing + ' fail', tone: 'danger',
    target: function () { openJobsInTrouble('failing'); }, track: 'jobs.head-failing',
    label: 'Open ' + failing + ' failing ' + (failing === 1 ? 'job' : 'jobs') });
  if (notFiring) exceptions.push({ text: notFiring + ' not firing', short: notFiring + ' idle', tone: 'attention',
    target: function () { openJobsInTrouble('not-firing'); }, track: 'jobs.head-not-firing',
    label: 'Open ' + notFiring + ' not firing ' + (notFiring === 1 ? 'job' : 'jobs') });
  renderFittedHeadStatus(els.jobsHeadStatus, exceptions, plural(state.jobs.length, 'job', 'jobs'));
}

// Life: "Recap overdue" / "Recap due" while the weekly recap wants a
// review, else "N skills". Only a recap Life OS can actually read counts.
function renderLifeHead() {
  const r = state.lifeOsRecap;
  const status = r && r.available ? r.staleness : '';
  renderFittedHeadStatus(
    els.lifeHeadStatus,
    status === 'due' || status === 'overdue'
      ? [{ text: 'Recap ' + status, tone: 'attention',
        target: openRecap, track: 'lifeos.head-recap', label: 'Open recap ' + status }] : [],
    plural(state.lifeOsSkills.length, 'skill', 'skills')
  );
}

// Settings: only what the pane itself shows as
// a problem — a Telegram profile that needs setup, or a setup status that
// could not be read. Otherwise the line is empty and takes no room.
export function renderSettingsHead() {
  const ch = state.lifeOsChannels;
  const exceptions = [];
  const missing = (ch.profiles || []).filter(profileNeedsSetup).length;
  if (missing) exceptions.push({ text: 'Telegram: ' + missing + ' missing', short: missing + ' missing', tone: 'attention',
    target: openTelegramSetup, track: 'settings.head-telegram', label: 'Open Telegram: ' + missing + ' missing' });
  if (!ch.setup && state.lifeOsChannelsFailed) {
    exceptions.push({ text: 'Telegram unreadable', short: 'no data', tone: 'neutral',
      target: openTelegramSetup, track: 'settings.head-telegram', label: 'Open Telegram unreadable' });
  }
  renderFittedHeadStatus(els.settingsHeadStatus, exceptions, '');
}

function renderOtherHeads() {
  renderAppsHead();
  renderJobsHead();
  renderLifeHead();
  // The Board's line is live: board.js writes it on every render.
  renderSettingsHead();
}
