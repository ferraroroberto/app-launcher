/* The Board's Chief's plan card, drawn under Claude's turn on every
 * renderBoard(). board.js fetches the plan beside /api/board and calls
 * renderChiefPlan(); the answer sheet it opens is board-answers.js and the
 * Clear merged control is plan-prune.js.
 */

import { els, state } from '../state.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { chip, stateWord } from '../widgets/glance.js';
import { actionRow } from '../widgets/action-rows.js';
import { swipeInProgress } from '../_vendored/controls/action-row/swipe.js';
import { openChiefAnswers, openOwnerAnswers, syncChiefAnswers } from './board-answers.js';
import { agoText, newestDateFirst, plural, shortDate } from '../shared/format.js';
import { answeredKeys, isRemoving, itemKey, removingIds } from './chief-keys.js';
import { canRemove, removeQuestion } from './questions/question-dismiss.js';
import { boardRepoFilter, isChiefCard, matchesRepoFilter } from './board-dispatch.js';
import { DESKTOP_BOARD, renderBoard, setLaneException } from './board.js';
import { clearMergedButton, mergedCount } from './plan-prune.js';
import { allJobs, jobRows, shownJobs } from './answer-jobs.js';
import { CLOSED, NOT_LOADED, bucketIndex, bucketName, groupPlanRows } from './plan-buckets.js';
import { openPlanNoteSheet } from './plan-note-sheet.js';
import { usage } from '../shell/usage.js';

// The fleet chief records its lanes, its queue and what waits on Roberto in a
// plan file (format v1, fleet-config's `chief_ops.py plan`); the server reads
// it tolerantly (src/chief/plan.py) and this card shows it under Claude's
// turn. No plan, the card stays blank. A plan the server could not trust adds
// one quiet note, never a toast. Whether the chief is running comes from the
// session cards /api/board already carries, and is said on its own line: a
// plan with no chief behind it must not read as current. What waits on
// Roberto carries an "Answer N questions" button into the one-shot answer
// sheet (board-answers.js).

// Status -> chip tone, on the tone map: work in progress is accent,
// waiting on you is attention, merged and anything unlisted (an unknown status
// included) is neutral.
const PLAN_TONES = {
  building: 'accent', gate: 'accent',
  waiting: 'attention', 'waiting-roberto': 'attention',
  merged: 'neutral',
};

function planAge(updatedAt) {
  const ago = agoText(updatedAt);
  return ago ? 'Updated ' + ago : 'Update time unknown';
}

// Running / not running / unknown are three answers: an unreadable
// session-host can't prove the chief is gone.
export function chiefRunState(body, liveRead) {
  const columns = (body && body.columns) || {};
  const running = Object.keys(columns).some(function (key) {
    return (columns[key] || []).some(function (c) {
      return isChiefCard(c) && c.alive !== false;
    });
  });
  if (running) return 'running';
  return liveRead ? 'stopped' : 'unknown';
}

// The card's one line when there is no plan to draw; '' when there is one.
function planStateNote(plan) {
  if (plan.state === 'unreadable') return 'Plan unreadable.';
  if (plan.state === 'unknown') return 'Plan unknown. ' + (plan.note || '');
  if (plan.state === 'empty') return 'No plan yet. The chief writes one when it has work.';
  if (plan.state === 'unavailable') return 'Plan not loaded — the webapp did not answer.';
  return '';
}

function planLine(cls, text) {
  const p = document.createElement('p');
  p.className = 'board-plan-line muted small' + (cls ? ' ' + cls : '');
  p.textContent = text;
  return p;
}

// A foldable group: the section as a <details> whose heading is the summary,
// so a long list does not push the next group off a phone. `defaultOpen` (a
// boolean or a function of nothing) applies until the reader toggles it, after
// which the choice holds across rebuilds. `opts.track` is the usage-log id of the
// summary; `opts.rows` the list's items, `opts.note` an optional muted line under the
// heading, `opts.after` nodes that follow the list inside the fold, `opts.cls` the
// group's extra classes.
const foldOpen = {};
// The Board's collapse-all / expand-all choice (null until used): the open
// state of every group the reader has not toggled since.
let foldAll = null;

export function setAllFolds(open) {
  Object.keys(foldOpen).forEach(function (key) { delete foldOpen[key]; });
  foldAll = open;
}

export function foldGroup(opts) {
  let open;
  if (Object.prototype.hasOwnProperty.call(foldOpen, opts.key)) open = foldOpen[opts.key];
  else if (foldAll !== null) open = foldAll;
  else open = typeof opts.defaultOpen === 'function' ? opts.defaultOpen() : opts.defaultOpen !== false;
  const wrap = document.createElement('details');
  wrap.className = 'board-plan-group board-plan-fold' + (opts.cls ? ' ' + opts.cls : '');
  wrap.open = open;
  const sum = document.createElement('summary');
  sum.dataset.track = opts.track;
  sum.className = 'board-plan-heading board-plan-fold-summary';
  const label = document.createElement('span');
  label.textContent = opts.heading;
  const mark = document.createElement('span');
  mark.className = 'board-plan-fold-chevron';
  mark.setAttribute('aria-hidden', 'true');
  mark.innerHTML = icon('chevron-right');
  sum.append(label, mark);
  wrap.appendChild(sum);
  (opts.before || []).forEach(function (node) { wrap.appendChild(node); });
  if (opts.note) wrap.appendChild(planLine('board-plan-section-note', opts.note));
  const list = document.createElement('ul');
  list.className = 'card-list board-list';
  opts.rows.forEach(function (row) { list.appendChild(row); });
  wrap.appendChild(list);
  (opts.after || []).forEach(function (node) { wrap.appendChild(node); });
  wrap.addEventListener('toggle', function () { foldOpen[opts.key] = wrap.open; });
  return wrap;
}

// Set-aside groups fold shut on a phone and open on the desktop board.
function onDesktop() {
  return !!(window.matchMedia && window.matchMedia(DESKTOP_BOARD).matches);
}

// One plan group named after its Backlog bucket; nothing when empty.
// `opts.track` is the fold's usage-log id (a builder in .fleet.toml).
function planBucketGroup(opts) {
  if (!opts.rows.length) return null;
  return foldGroup({
    key: 'plan:' + opts.bucket,
    track: opts.track,
    heading: bucketName(opts.bucket) + ' (' + opts.rows.length + ')',
    rows: opts.rows.map(queueRow),
    cls: opts.cls,
    defaultOpen: opts.setAside ? onDesktop : true,
  });
}

// The plan's finished rows; the reader keeps them apart from the queue.
function closedGroup(finished) {
  return planBucketGroup({
    bucket: CLOSED, track: 'board.plan-closed-fold', rows: finished, setAside: true,
  });
}

// The queue's rows under the Backlog's bucket names, one row per issue, so
// each group's count is that bucket's count among planned issues: Queued,
// Blocked and Umbrellas equal the Backlog's, and Waiting on you here is the
// planned part of the Backlog's. Queued shows even when empty, unfiltered.
function bucketedQueue(planned, finished, index, filter) {
  const groups = groupPlanRows(planned, index);
  const rows = function (key) { return groups[key] || []; };
  const nodes = [];
  if (rows('queued').length || !filter) {
    nodes.push(foldGroup({
      key: 'plan:queue',
      track: 'board.plan-queue-fold',
      heading: bucketName('queued') + ' (' + rows('queued').length + ')',
      rows: rows('queued').map(queueRow),
    }));
  }
  const known = ['queued', 'in_progress', 'waiting', 'blocked', 'umbrella', NOT_LOADED];
  const other = [];
  Object.keys(groups).forEach(function (key) {
    if (known.indexOf(key) === -1) other.push.apply(other, groups[key]);
  });
  [
    planBucketGroup({ bucket: 'in_progress', track: 'board.plan-progress-fold', rows: rows('in_progress') }),
    planBucketGroup({ bucket: 'waiting', track: 'board.plan-waiting-fold', rows: rows('waiting') }),
    planBucketGroup({ bucket: 'blocked', track: 'board.plan-blocked-fold', rows: rows('blocked'),
      cls: 'board-plan-parked', setAside: true }),
    planBucketGroup({ bucket: 'umbrella', track: 'board.plan-umbrella-fold', rows: rows('umbrella'),
      cls: 'board-plan-parked', setAside: true }),
    planBucketGroup({ bucket: NOT_LOADED, track: 'board.plan-not-loaded-fold', rows: rows(NOT_LOADED) }),
    planBucketGroup({ bucket: 'other', track: 'board.plan-other-fold', rows: other, setAside: true }),
    closedGroup(finished),
  ].forEach(function (node) { if (node) nodes.push(node); });
  return nodes;
}

// Before the first GitHub fetch the Backlog has no buckets to read, so the
// queue splits by the plan's own status, and says so.
function unbucketedQueue(planned, finished, filter) {
  const queue = planned.filter(function (q) { return !isParked(q); });
  const parked = planned.filter(isParked);
  const nodes = [];
  if (queue.length || !filter) {
    nodes.push(foldGroup({
      key: 'plan:queue',
      track: 'board.plan-queue-fold',
      heading: 'Queue (' + queue.length + ')',
      rows: queue.map(queueRow),
      note: 'Grouped by plan status until the Backlog loads from GitHub.',
    }));
  }
  if (parked.length) {
    nodes.push(foldGroup({
      key: 'plan:parked',
      track: 'board.plan-parked-fold',
      heading: 'Parked (' + parked.length + ')',
      rows: parked.map(queueRow),
      cls: 'board-plan-parked',
      defaultOpen: onDesktop,
    }));
  }
  const closed = closedGroup(finished);
  if (closed) nodes.push(closed);
  return nodes;
}

// `shown` is the plan positions the repo filter keeps that no
// device has answered yet: the button counts and opens only those.
function answerButton(plan, run, shown) {
  const n = shown.length;
  const btn = document.createElement('button');
  btn.dataset.track = 'board.plan-answer';
  btn.type = 'button';
  btn.className = 'button-tint board-plan-answer';
  btn.innerHTML = icon('messages-square') + ' ';
  btn.appendChild(document.createTextNode('Answer ' + n + (n === 1 ? ' question' : ' questions')));
  btn.addEventListener('click', function () { openChiefAnswers(plan, run, shown); });
  return btn;
}

// The Board's repo filter narrows the plan too, so a filtered Board
// is one project's whole picture. A row's repo is its own `repo`, else the
// repo half of a `repo#N` ref. A row with neither is fleet-wide context and
// stays under any filter: hiding it could hide a question that needs an
// answer.
const PLAN_REF_REPO = /^([A-Za-z0-9._-]+)#\d+$/;

function planRowRepo(row) {
  if (row.repo) return row.repo;
  const m = PLAN_REF_REPO.exec(row.ref || '');
  return m ? m[1] : null;
}

function planRowShown(row, filter) {
  const repo = planRowRepo(row);
  return !repo || matchesRepoFilter({ repo: repo }, filter);
}

// What the chief has set aside: shown under Parked, never in the
// queue. Every other status is work in the queue's order.
const PARKED_STATUSES = ['parked', 'waiting-roberto'];

function isParked(q) {
  return PARKED_STATUSES.indexOf(q.status) !== -1;
}

// The event that queued a row without anyone asking (fleet-config's drain
// writes `trigger`); a value this list lacks shows as written.
const TRIGGER_WORDS = { label: 'by label', ci: 'by red CI', schedule: 'by schedule' };

// The reader's `no_brief`: a queued row nothing can start.
const NO_BRIEF_REASON = 'This row cannot start until it has a brief.';

// A queue row: the issue title leads, the meta is `repo#N` (then the model,
// then the trigger that queued it),
// and the chief's note is the row's hover text and, on a tap, its sheet:
// free text with figures in it (PR numbers, short hashes), so no ellipsis on
// the meta line may cut it and a phone, with no hover, must still read it.
function queueRow(q) {
  const ref = q.ref && q.ref.charAt(0) === '#' && q.repo ? q.repo + q.ref : q.ref;
  const label = ref || q.repo;
  const meta = [];
  if (q.title && label) meta.push(label);
  if (q.trigger) meta.push(TRIGGER_WORDS[q.trigger] || q.trigger);
  return planRow({
    title: q.title || label,
    meta: meta,
    note: q.note || '',
    noBrief: !!q.no_brief,
    status: q.status,
    model: q.model,
    url: q.ref_url,
    ref: label,
    // Only a held row: the writer's hold fields say nothing about any other.
    hold: isParked(q) && (q.reason || q.clears || q.live)
      ? { reason: q.reason, clears: q.clears, live: q.live } : null,
  });
}

// A lane: the repo is its title, the item (`#N`) its meta.
function planLaneRow(l) {
  return planRow({
    title: l.repo || 'lane',
    meta: l.item ? [l.item] : [],
    status: l.status,
    model: l.model,
    url: l.ref_url,
    ref: l.item ? (l.repo || '') + l.item : '',
  });
}

// A lane, queue or parked row (on the shared action-row as the Backlog
// card's rows are): line 1 the title, on its own so it reads in full; line 2
// the meta pieces joined by " · " with the chief's optional model word
// among them, the status chip at the right end of that line. A held row adds
// a third line, why it is held right now. A row with no brief adds a "No brief" chip. A row with a note, a hold or no brief opens the note's sheet on a tap, which offers the link; a row with only
// a link (`url`, resolved by the reader from its `repo#N`) opens it. Either
// carries the trailing chevron that says so; a row with neither reports and
// does nothing.
// A lane building or an item waiting its turn is the normal case, already named
// by the group it sits in: a plain word. Any other status is a chip.
const NORMAL_STATUS = ['building', 'queued', 'parked'];

function statusMark(status) {
  return NORMAL_STATUS.indexOf(status) !== -1 ? stateWord(status, 'board-plan-chip')
    : chip(status, PLAN_TONES[status] || 'neutral', 'board-plan-chip');
}

function planRow(o) {
  const pieces = o.meta.slice();
  if (o.model) {
    const tag = document.createElement('span');
    tag.className = 'board-plan-model';
    tag.textContent = o.model.charAt(0).toUpperCase() + o.model.slice(1);
    pieces.splice(Math.min(1, pieces.length), 0, tag);
  }
  const name = o.ref || o.title;
  const hold = o.hold || null;
  const noBrief = o.noBrief ? NO_BRIEF_REASON : '';
  const detail = o.note || hold || noBrief;
  let open = null;
  if (detail) {
    open = function () {
      openPlanNoteSheet({
        title: o.title, ref: o.ref, model: o.model, status: o.status,
        tone: PLAN_TONES[o.status], note: o.note, noBrief: noBrief, hold: hold,
        url: o.url,
      });
    };
  } else if (o.url) {
    open = function () { window.open(o.url, '_blank', 'noopener'); };
  }
  const chips = o.status ? [statusMark(o.status)] : [];
  if (noBrief) {
    const mark = chip('No brief', 'attention', 'board-plan-no-brief');
    mark.title = noBrief;
    chips.push(mark);
  }
  const row = actionRow({
    className: 'board-item board-plan-row' + (open ? ' is-link' : ''),
    title: o.title,
    meta: pieces.length ? ' ' : '',
    chips: chips,
    label: hold ? 'Why ' + name + ' is held: ' + (hold.live || hold.reason || hold.clears)
      : noBrief ? 'No brief on ' + name + ': ' + noBrief + (o.note ? ' Note: ' + o.note : '')
      : o.note ? 'Read the note on ' + name + ': ' + o.note : 'Open ' + name + ' on GitHub',
    onMain: open,
    inert: !open,
    trailing: open ? chevron('chevron-right', open) : null,
  });
  if (detail) row.main.title = o.note || (hold ? hold.reason || hold.live : noBrief);
  // The pieces take the place of the meta text, so the line still
  // ellipsizes as one and the chip never does.
  const text = row.meta && row.meta.querySelector('.action-row-meta-text');
  if (text) {
    text.textContent = '';
    pieces.forEach(function (p, i) {
      if (i) text.appendChild(document.createTextNode(' · '));
      text.appendChild(typeof p === 'string' ? document.createTextNode(p) : p);
    });
    if (o.note || hold) {
      const glyph = document.createElement('span');
      glyph.className = 'board-plan-note-glyph';
      glyph.setAttribute('aria-hidden', 'true');
      glyph.innerHTML = icon('file-text');
      // After the words, before a chip: a plain status stays with its reference.
      row.meta.insertBefore(glyph, row.meta.querySelector('.chip'));
    }
  }
  // The reader's `unknown` leads the text, so the ellipsis never cuts it.
  if (hold && hold.live) {
    const live = document.createElement('span');
    live.className = 'board-plan-live';
    live.textContent = hold.live;
    row.title.parentNode.appendChild(live);
  }
  return row.li;
}

// A row's trailing chevron (design.md action-row: a row that opens a sheet
// carries one). It sits outside the main button, so it takes the same tap.
export function chevron(glyph, onTap) {
  const el = document.createElement('span');
  el.className = 'board-plan-chevron';
  el.setAttribute('aria-hidden', 'true');
  el.innerHTML = icon(glyph);
  el.addEventListener('click', onTap);
  return el;
}

// The questions still waiting on you that the repo filter shows, unanswered:
// the folded plan card's "N questions for you".
function pendingQuestions(plan, answered, filter) {
  if (plan.state !== 'ok') return 0;
  return (plan.waiting_on_roberto || []).filter(function (w, i) {
    return planRowShown(w, filter) && answered.indexOf(itemKey(w, i)) === -1 && !isRemoving(w);
  }).length;
}

// One waiting question: its text as a one-line title (the sheet asks the full
// question), its ref and date on the meta line under it, so a long title never
// squeezes the issue number out of the ref; a tap opens the answer sheet on
// it. One already answered says so and does nothing on tap: the sheet skips
// it. An open one with the chief's id swipes either way to Remove (the
// sheet's Remove question is the route for a mouse and assistive tech).
function questionRow(plan, run, open, i, answered) {
  const w = plan.waiting_on_roberto[i];
  const sent = answered.indexOf(itemKey(w, i)) !== -1;
  const title = w.text || w.question || w.ref;
  const ref = (w.text || w.question) ? (w.ref || w.repo) : '';
  const openSheet = function () { openChiefAnswers(plan, run, open, i); };
  return actionRow({
    className: 'board-item board-plan-row board-plan-waiting' + (sent ? ' is-answered' : ''),
    title: title,
    meta: [ref, sent ? 'answered, waiting for the chief' : ''].filter(Boolean).join(' · '),
    tail: shortDate(w.asked_at),
    label: 'Answer: ' + title,
    onMain: openSheet,
    inert: sent,
    trailing: sent ? null : chevron('chevron-right', openSheet),
    swipe: !sent && canRemove(w) ? removeSwipe(plan, w) : null,
  }).li;
}

// Both sides remove: the question is moot whichever way the thumb goes, and
// the Undo toast covers a slip. A swipe has no click, so it counts itself.
function removeSwipe(plan, w) {
  const side = {
    label: 'Remove', glyph: 'trash-2', tone: 'neutral',
    onCommit: function () {
      usage.track('board.question-swipe-remove');
      removeQuestion(plan, w);
    },
  };
  return { leading: side, trailing: side };
}

// The owner-check sheet from an owner-check row or its group's button
// (owner-checks.js): one group's owner checks (`kind`), never the chief's
// questions or the other group's; `ownerRef` is the item to scroll to.
export function openOwnerAnswersAt(ownerRef, kind) {
  const body = state.board;
  const liveRead = !(body && body.live_sessions && body.live_sessions.available === false);
  openOwnerAnswers(state.chiefPlan, chiefRunState(body, liveRead), ownerRef, kind);
}

// The answers sent from the Board, until they land: here as well as in the
// sheet, so a reload or another device sees them with no sheet open.
function sentGroup(sent) {
  return sent.length ? [foldGroup({
    key: 'plan:sent',
    track: 'board.plan-sent-fold',
    heading: 'Sent answers (' + sent.length + ')',
    rows: jobRows(sent, renderBoard),
    cls: 'board-plan-group-sent',
  })] : [];
}

// The header's count of queued rows with no brief, folded or open.
function setBriefless(n) {
  const el = els.boardChiefPlan && els.boardChiefPlan.querySelector('.board-plan-briefless');
  if (!el) return;
  el.textContent = n ? n + ' without a brief' : '';
  el.hidden = !n;
}

export function renderChiefPlan(body, liveRead) {
  const host = els.boardColumns && els.boardColumns.querySelector('.board-plan-body');
  if (!host) return;
  const plan = state.chiefPlan || { state: 'empty' };
  const run = plan.state === 'ok' ? chiefRunState(body, liveRead) : '';
  const age = plan.state === 'ok' ? planAge(plan.updated_at) : '';
  // An open answer sheet follows whether the chief runs, every poll — read
  // from the sessions, whatever state the plan itself is in.
  syncChiefAnswers(chiefRunState(body, liveRead));
  const answered = plan.state === 'ok' ? answeredKeys(plan) : [];
  const filter = boardRepoFilter();
  const pending = pendingQuestions(plan, answered, filter);
  setLaneException(els.boardChiefPlan,
    pending ? plural(pending, 'question', 'questions') + ' for you' : '',
    'attention');
  const planned = plan.state === 'ok'
    ? (plan.queue || []).filter(function (q) { return planRowShown(q, filter); }) : [];
  setBriefless(planned.filter(function (q) { return q.no_brief; }).length);
  // Each queue row is grouped by its issue's Backlog bucket; null before the
  // Backlog has any.
  const backlog = (body && body.columns && body.columns.backlog) || [];
  const index = backlog.some(function (c) { return typeof c.bucket === 'string'; })
    ? bucketIndex(backlog) : null;
  const sent = shownJobs(allJobs(body && body.answer_jobs));
  // Rebuilt only when what it shows changes, not on every 5 s poll.
  const sig = JSON.stringify([plan, run, age, answered, filter, index, sent, removingIds()]);
  // A question row under a finger, or resting open, stays; the next poll draws.
  if (host.dataset.sig === sig || swipeInProgress(host)) return;
  host.dataset.sig = sig;
  host.dataset.state = plan.state;
  const nodes = sentGroup(sent);
  const note = planStateNote(plan);
  if (note) {
    nodes.push(planLine('board-plan-note', note));
  } else if (plan.state === 'ok') {
    if (run === 'stopped') {
      nodes.push(planLine('board-plan-chief', 'Chief not running — this plan may be out of date.'));
    } else if (run === 'unknown') {
      nodes.push(planLine('board-plan-chief', 'Chief status unknown — session-host unreachable.'));
    }
    nodes.push(planLine('board-plan-age', age));
    const waiting = plan.waiting_on_roberto || [];
    // Positions, not items: an answer's key is its place in the whole list.
    const shown = [];
    // A question this page is removing is gone already, Undo aside.
    waiting.forEach(function (w, i) { if (planRowShown(w, filter) && !isRemoving(w)) shown.push(i); });
    // Newest asked first, an undated one last; the plan order breaks a tie.
    shown.sort(function (a, b) {
      return newestDateFirst(waiting[a].asked_at, waiting[b].asked_at) || a - b;
    });
    const hidden = waiting.filter(function (w) { return !isRemoving(w); }).length - shown.length;
    if (shown.length) {
      // Answered from any device: not counted, not asked again.
      const open = shown.filter(function (i) {
        return answered.indexOf(itemKey(waiting[i], i)) === -1;
      });
      const rows = shown.map(function (i) { return questionRow(plan, run, open, i, answered); });
      nodes.push(foldGroup({
        key: 'plan:questions',
        track: 'board.plan-questions-fold',
        heading: 'Questions',
        rows: rows,
        after: open.length ? [answerButton(plan, run, open)] : [],
        cls: 'board-plan-group-waiting',
      }));
    }
    // A pending decision is never invisible: say what the filter hides.
    if (hidden) {
      nodes.push(planLine('board-plan-hidden', hidden + ' more question'
        + (hidden === 1 ? '' : 's') + ' in other projects'));
    }
    const lanes = (plan.lanes || []).filter(function (l) { return planRowShown(l, filter); });
    if (lanes.length) {
      nodes.push(foldGroup({
        key: 'plan:lanes',
        track: 'board.plan-lanes-fold',
        heading: 'Lanes (' + lanes.length + ')',
        rows: lanes.map(planLaneRow),
      }));
    }
    // Unfiltered, the Queued heading shows even when empty, as it always has;
    // a filter that empties it hides it, as the columns do.
    const finished = (plan.history || []).filter(function (q) { return planRowShown(q, filter); });
    nodes.push.apply(nodes, index ? bucketedQueue(planned, finished, index, filter)
      : unbucketedQueue(planned, finished, filter));
    const merged = mergedCount(plan);
    if (merged) nodes.push(clearMergedButton(merged));
  }
  host.replaceChildren.apply(host, nodes);
}
