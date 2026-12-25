/* The Board's morning digest card, "Overnight since 22:00".
 *
 * The server says whether to offer it and lists the night's merged and failed
 * journal entries (GET /api/board's `digest`, src/board/morning_digest.py).
 * Every other number is drawn here from the same payload and the same rules as
 * the list it links to, so a count cannot disagree with its list: red CI rows
 * in PRs and jobs, sessions in Claude's turn, the chief's unanswered questions
 * and the owner checks waiting. A source that could not be read says "?" and
 * why, never zero. A zero that was read is left out.
 *
 * The merged and failed counts open their own groups at the foot of the Done
 * lane: the journal's entries since 22:00 are not the lane's "closed today"
 * rows. Counts are fleet-wide, so a tap clears the project filter first.
 *
 * Dismiss, or a submitted answer sheet, stamps the card read on the server:
 * every device drops it until the next morning.
 */

import { els, state } from '../state.js';
import { apiFailToast, jsonApi } from '../api.js';
import { el } from '../widgets/dom-utils.js';
import { actionRow } from '../widgets/action-rows.js';
import { isOffBoard } from '../sessions/channel-sessions.js';
import { fmtCardStamp, newestDateFirst, plural } from '../shared/format.js';
import { isFinishedCard, renderBoard } from './board.js';
import { AttentionState } from './attention-state.js';
import { allJobs, answeringRefs } from './answer-jobs.js';
import { openChiefAnswers } from './board-answers.js';
import { boardRepoFilter, clearBoardRepoFilter, matchesRepoFilter } from './board-dispatch.js';
import { answeredKeys, itemKey } from './chief-keys.js';
import { chevron, chiefRunState, openOwnerAnswersAt } from './chief-plan.js';
import { waitingOwnerItems } from './owner/owner-checks.js';
import { ownerGroup, ownerSection } from './owner/owner-needs.js';

const NAMED_REPOS = 2;

// The morning read on this page: a poll built before the stamp landed must not
// bring the card back.
let readMorning = null;
// The Done lane's overnight groups open on a count's tap, and stay while the
// card does.
let listOpen = false;
let listSig = '';
// What the last render drew, for the taps.
let view = null;

function card() { return document.getElementById('boardDigest'); }

// ------------------------------------------------------------- counts

function unknown(label, reason) {
  return { text: label + ' ?', tone: 'attention', reasons: [label + ': ' + reason] };
}

function journalCount(journal, kind) {
  if (journal.state !== 'ok') return unknown(kind, journal.reason || 'chief journal not read');
  const n = journal[kind].length;
  return n ? { text: n + ' ' + kind, tone: kind === 'failed' ? 'danger' : '', reasons: [] } : null;
}

// "a, b +2": which repos are red, short enough for one button.
function repoNames(cards) {
  const names = Array.from(new Set(cards.map(function (c) { return c.repo; })));
  const rest = names.length - NAMED_REPOS;
  return names.slice(0, NAMED_REPOS).join(', ') + (rest > 0 ? ' +' + rest : '');
}

// The CI rows PRs and jobs draws: red ones counted, unread repos said.
function ciCount(body) {
  const section = body.ci;
  if (!section || !section.available) {
    return unknown('CI', (section && section.error) || 'not checked yet');
  }
  const rows = ((body.columns && body.columns.other) || []).filter(function (c) { return c.kind === 'ci'; });
  const red = rows.filter(function (c) { return c.state === AttentionState.FAILED; });
  const unread = rows.length - red.length;
  const gaps = [];
  if (section.error) gaps.push('CI: the last check failed');
  if (unread) gaps.push('CI: ' + plural(unread, 'repo', 'repos') + ' not read');
  if (!red.length) {
    return gaps.length ? { text: 'CI ?', tone: 'attention', reasons: gaps } : null;
  }
  const nightly = red.every(function (c) { return /nightly/i.test(c.workflow || ''); });
  return {
    text: red.length + (nightly ? ' nightly' : ' CI') + ' red (' + repoNames(red) + ')',
    tone: 'danger',
    reasons: gaps,
  };
}

// Claude's turn's own count: its sessions less the finished ones.
function sessionCount(body, liveRead) {
  if (!liveRead) return unknown('sessions', 'session-host unreachable');
  const n = ((body.columns && body.columns.claude_turn) || []).filter(function (c) {
    return !isOffBoard(c) && !isFinishedCard(c);
  }).length;
  return n ? { text: plural(n, 'session', 'sessions') + ' running', tone: '', reasons: [] } : null;
}

// ------------------------------------------------------------ waiting

function refRepo(ref) {
  const at = String(ref || '').indexOf('#');
  return at > 0 ? ref.slice(0, at) : '';
}

function questionLine(item) {
  const repo = item.repo || refRepo(item.ref);
  return (repo ? repo + ': ' : '') + (item.text || item.question || item.ref);
}

// The plan's questions, and the positions no device has answered, newest asked
// first, as the Chief's plan card lists them.
function openQuestions(plan, gaps) {
  if (plan.state !== 'ok') {
    if (plan.state !== 'empty') gaps.push('Chief questions unknown: the plan was not read.');
    return { items: [], open: [] };
  }
  const items = plan.waiting_on_roberto || []; // term-name-exempt: the plan format's own field name
  const answered = answeredKeys(plan);
  const open = items.map(function (_item, i) { return i; })
    .filter(function (i) { return answered.indexOf(itemKey(items[i], i)) === -1; })
    .sort(function (a, b) { return newestDateFirst(items[a].asked_at, items[b].asked_at) || a - b; });
  return { items: items, open: open };
}

function openOwnerChecks(body, answering, gaps) {
  const sec = ownerSection(body);
  if (!sec) return [];
  if (!sec.available) {
    gaps.push('Owner checks unknown: the list was not read.');
    return [];
  }
  const unread = (sec.unknown || []).length;
  if (unread) gaps.push('Owner checks: ' + plural(unread, 'repo', 'repos') + ' not read.');
  return waitingOwnerItems(body).filter(function (it) { return answering.indexOf(it.ref) === -1; });
}

// The first waiting decision picks the sheet: the chief's questions, else the
// first owner check's group. `count` is what that sheet will ask.
function answerTarget(body, questions, owner, answering) {
  if (questions.length) return { count: questions.length, questions: questions };
  if (!owner.length) return null;
  const group = ownerGroup(owner[0]);
  const asked = (ownerSection(body).items || []).filter(function (it) {
    return ownerGroup(it) === group && answering.indexOf(it.ref) === -1;
  });
  return { count: asked.length, ref: owner[0].ref, group: group };
}

// Everything the card shows, or null when there is nothing to say.
function digestView(body, liveRead) {
  const digest = body && body.digest;
  if (!digest || !digest.show || digest.morning === readMorning) return null;
  const counts = {
    merged: journalCount(digest.journal, 'merged'),
    failed: journalCount(digest.journal, 'failed'),
    ci: ciCount(body),
    sessions: sessionCount(body, liveRead),
  };
  const plan = state.chiefPlan || { state: 'unavailable' };
  const answering = answeringRefs(allJobs(body.answer_jobs));
  const gaps = [];
  const asked = openQuestions(plan, gaps);
  const questions = asked.open;
  const owner = openOwnerChecks(body, answering, gaps);
  const lines = questions.map(function (i) { return questionLine(asked.items[i]); })
    .concat(owner.map(function (it) { return it.repo + ': ' + (it.title || it.ref); }));
  const anyCount = Object.keys(counts).some(function (key) { return counts[key]; });
  if (!anyCount && !lines.length && !gaps.length) return null;
  return {
    digest: digest, counts: counts, plan: plan, lines: lines, gaps: gaps,
    run: chiefRunState(body, liveRead), answer: answerTarget(body, questions, owner, answering),
  };
}

// ------------------------------------------------------------- render

function paintCounts(root, counts) {
  const reasons = [];
  root.querySelectorAll('.board-digest-count').forEach(function (button) {
    const count = counts[button.dataset.count];
    button.hidden = !count;
    if (!count) return;
    button.querySelector('span').textContent = count.text;
    button.dataset.tone = count.tone;
    button.title = count.reasons.join(' · ');
    // An unread journal has no list to open.
    button.disabled = (button.dataset.count === 'merged' || button.dataset.count === 'failed')
      && view.digest.journal.state !== 'ok';
    count.reasons.forEach(function (r) {
      const same = r.replace(/^(merged|failed): /, 'journal: ');
      if (reasons.indexOf(same) === -1) reasons.push(same);
    });
  });
  // A phone has no hover, so why a count is "?" is also a line.
  const line = root.querySelector('.board-digest-unknown');
  line.textContent = reasons.join(' · ');
  line.hidden = !reasons.length;
}

function paintWaiting(root) {
  const box = root.querySelector('.board-digest-waiting');
  const n = view.lines.length;
  box.hidden = !n && !view.gaps.length;
  box.querySelector('.board-digest-head').textContent =
    'For you (' + (view.gaps.length ? (n ? n + '+' : '?') : n) + ')';
  const rows = view.lines.map(function (text) {
    const li = el('li', 'board-digest-line', text);
    li.title = text;
    return li;
  }).concat(view.gaps.map(function (text) { return el('li', 'board-digest-line is-gap', text); }));
  box.querySelector('.board-digest-list').replaceChildren.apply(box.querySelector('.board-digest-list'), rows);
  const answer = root.querySelector('.board-digest-answer');
  answer.hidden = !view.answer;
  if (view.answer) answer.textContent = 'Answer ' + view.answer.count;
}

function entryRow(entry) {
  const open = entry.ref_url
    ? function () { window.open(entry.ref_url, '_blank', 'noopener'); }
    : null;
  const row = actionRow({
    className: 'board-item board-digest-entry' + (open ? ' is-link' : ''),
    title: entry.text || entry.ref,
    meta: entry.ref,
    tail: fmtCardStamp(entry.ts),
    label: 'Open ' + (entry.ref || 'the entry') + ' on GitHub',
    onMain: open,
    inert: !open,
    trailing: open ? chevron('chevron-right', open) : null,
  });
  if (open) row.main.dataset.track = 'board.digest-entry';
  return row.li;
}

function entryGroup(kind, heading, entries) {
  const section = el('section', 'board-day');
  section.dataset.kind = kind;
  section.appendChild(el('h4', 'board-day-head', heading + ' (' + entries.length + ')'));
  const list = el('ul', 'card-list board-list');
  list.append.apply(list, entries.map(entryRow));
  section.appendChild(list);
  return section;
}

// The Done lane's overnight groups, narrowed by the project filter as the
// lane's own rows are.
function paintList() {
  const host = els.boardColumns.querySelector('.board-done-overnight');
  if (!host) return;
  const filter = boardRepoFilter();
  const journal = view && listOpen ? view.digest.journal : null;
  const groups = journal ? [['merged', 'Merged overnight'], ['failed', 'Failed overnight']].map(function (g) {
    return [g[0], g[1], journal[g[0]].filter(function (e) {
      return matchesRepoFilter({ repo: refRepo(e.ref) }, filter);
    })];
  }).filter(function (g) { return g[2].length; }) : [];
  // On the wide grid an empty lane is a strip; with these under it, it is not.
  if (groups.length && els.boardColDone) els.boardColDone.classList.remove('is-empty');
  const sig = JSON.stringify(groups);
  if (sig === listSig) return;
  listSig = sig;
  host.replaceChildren.apply(host, groups.map(function (g) { return entryGroup(g[0], g[1], g[2]); }));
}

// Called by every renderBoard().
export function renderDigest(body, liveRead) {
  const root = card();
  if (!root) return;
  view = digestView(body, liveRead);
  root.hidden = !view;
  if (view) {
    paintCounts(root, view.counts);
    paintWaiting(root);
  } else {
    listOpen = false;
  }
  paintList();
}

// --------------------------------------------------------------- taps

// The list a count belongs to, unfolded and scrolled to.
function showList(kind) {
  clearBoardRepoFilter();
  const journal = kind === 'merged' || kind === 'failed';
  if (journal) listOpen = true;
  renderBoard();
  const section = journal ? els.boardColDone : (kind === 'ci' ? els.boardColOther : els.boardColClaude);
  if (!section) return;
  section.open = true;
  const inside = journal ? section.querySelector('.board-done-overnight [data-kind="' + kind + '"]')
    : (kind === 'ci' ? section.querySelector('.board-item-ci') : null);
  (inside || section).scrollIntoView({ block: 'nearest' });
}

function openAnswers() {
  const target = view && view.answer;
  if (!target) return;
  const plan = view.plan;
  const run = view.run;
  clearBoardRepoFilter();
  renderBoard();
  if (target.questions) openChiefAnswers(plan, run, target.questions, target.questions[0]);
  else openOwnerAnswersAt(target.ref, target.group);
}

// Hidden at once; a stamp that did not land brings it back and says so.
async function markRead(digest) {
  readMorning = digest.morning;
  renderBoard();
  try {
    await jsonApi('/api/board/digest/read', { method: 'POST' });
  } catch (exc) {
    readMorning = null;
    renderBoard();
    apiFailToast('Could not dismiss the overnight card', exc);
  }
}

// A submitted answer sheet reads the card too, when one is being offered.
export function markDigestRead() {
  const digest = state.board && state.board.digest;
  if (digest && digest.show && digest.morning !== readMorning) markRead(digest);
}

export function wireDigest() {
  const root = card();
  if (!root) return;
  root.querySelectorAll('.board-digest-count').forEach(function (button) {
    button.addEventListener('click', function () { showList(button.dataset.count); });
  });
  root.querySelector('.board-digest-answer').addEventListener('click', openAnswers);
  root.querySelector('.board-digest-dismiss').addEventListener('click', markDigestRead);
}
