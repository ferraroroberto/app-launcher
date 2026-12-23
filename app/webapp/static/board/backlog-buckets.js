/* The Backlog lane, grouped by where each open issue stands.
 *
 * The server stamps every open issue with exactly one `bucket` and its reason
 * chips (src/board/backlog_buckets.py); names and counting are
 * plan-buckets.js's, shared with the Chief's plan card. Every bucket is a fold:
 * In progress, Waiting on you, Queued, Blocked and Not planned start open;
 * Umbrellas, Records and Dormant start shut but are counted like the rest, and a sum line at
 * the top adds every bucket up to the lane's total, so nothing is hidden.
 * `unknown` (a source that could place it could not be read) leads, and is
 * never shown as Not planned. A payload with no buckets (an older server, a
 * stubbed test body) keeps the flat list.
 */

import { chip } from '../widgets/glance.js';
import { foldGroup } from './chief-plan.js';
import { BUCKETS, bucketCounts } from './plan-buckets.js';

// The buckets drawn open, top to bottom, with their chip tone.
const OPEN = [
  { key: 'unknown' },
  { key: 'in_progress', tone: 'accent' },
  { key: 'waiting', tone: 'attention' },
  { key: 'queued', tone: 'neutral' },
  { key: 'blocked', tone: 'neutral' },
  { key: 'not_planned' },
];

const HEADINGS = {};
BUCKETS.forEach(function (b) { HEADINGS[b.key] = b.heading; });

const TONES = {};
OPEN.forEach(function (b) { TONES[b.key] = b.tone || 'neutral'; });

export function hasBuckets(cards) {
  return cards.some(function (card) { return typeof card.bucket === 'string'; });
}

export function notPlannedCount(cards) {
  return cards.filter(function (card) { return card.bucket === 'not_planned'; }).length;
}

// A card's bucket reasons as one chip in that bucket's tone. It is the one chip
// that ellipsizes (board.css), so a long reason never pushes the repo, number
// and date off a phone row; `title` carries the whole text.
export function bucketChipEls(card) {
  const reasons = (card.bucket_chips || []).map(String).filter(Boolean);
  if (!reasons.length) return [];
  const el = chip(reasons.join(' · '), TONES[card.bucket] || 'neutral', 'board-bucket-chip');
  el.title = el.textContent;
  return [el];
}

// One open bucket as a fold on the plan card's heading, open until the reader
// folds it; an empty bucket keeps its heading and count. `opts.track` is the
// fold's usage-log id (a builder in .fleet.toml).
function bucketGroup(opts, rows) {
  const li = document.createElement('li');
  li.className = 'board-bucket ' + (opts.cls || '');
  li.dataset.bucket = opts.key;
  li.appendChild(foldGroup({
    key: 'backlog:' + opts.key,
    track: opts.track,
    heading: HEADINGS[opts.key] + ' (' + rows.length + ')' + (opts.note ? ' · ' + opts.note : ''),
    rows: rows,
    cls: 'board-bucket-fold',
  }));
  return li;
}

// One folded bucket, shut until opened; nothing when it is empty.
// `opts.track` is the fold's usage-log id (a builder in .fleet.toml).
function foldedBucket(opts) {
  if (!opts.rows.length) return null;
  const li = document.createElement('li');
  li.className = 'board-bucket is-folded';
  li.dataset.bucket = opts.key;
  li.appendChild(foldGroup({
    key: 'backlog:' + opts.key,
    track: opts.track,
    heading: HEADINGS[opts.key] + ' (' + opts.rows.length + ')',
    rows: opts.rows,
    defaultOpen: false,
    cls: 'board-bucket-fold',
  }));
  return li;
}

// "105 open issues: 2 in progress · 7 waiting on you · …": every non-empty
// bucket, so the parts visibly add up to the lane's count.
export function sumLine(cards) {
  const tally = bucketCounts(cards);
  const parts = [];
  BUCKETS.forEach(function (b) {
    const n = tally.counts[b.key];
    if (n) parts.push(n + ' ' + b.heading.toLowerCase());
  });
  const head = tally.total + (tally.total === 1 ? ' open issue' : ' open issues');
  return parts.length ? head + ': ' + parts.join(' · ') : head;
}

// What the total cannot promise: a fetch that hit GitHub's ceiling, and a
// fleet scope that could not be read (dormant repos then sit in the open
// buckets).
function sumNotes(body) {
  const notes = [];
  if (body && body.github && body.github.truncated) notes.push('GitHub returned its first 1000 open issues; more exist');
  const health = (body && body.backlog_buckets) || {};
  if (health.scope === 'unknown') notes.push('fleet scope unknown, so dormant repos are not set aside');
  return notes;
}

function sumItem(cards, body) {
  const li = document.createElement('li');
  li.className = 'board-bucket board-bucket-sum';
  const p = document.createElement('p');
  p.className = 'board-plan-line muted small board-bucket-sum-line';
  p.textContent = [sumLine(cards)].concat(sumNotes(body)).join(' · ');
  li.appendChild(p);
  return li;
}

// The lane's children: the sum line, one group per open bucket, then the
// folded buckets. `renderRow` draws one issue card (board.js's renderIssueCard).
export function bucketNodes(cards, body, renderRow) {
  const byBucket = {};
  cards.forEach(function (card) {
    (byBucket[card.bucket] = byBucket[card.bucket] || []).push(card);
  });
  const health = (body && body.backlog_buckets) || {};
  const nodes = [sumItem(cards, body)];
  const rowsOf = function (key) { return (byBucket[key] || []).map(renderRow); };
  const unknownRows = rowsOf('unknown');
  [
    unknownRows.length ? bucketGroup({ key: 'unknown', track: 'board.backlog-unknown-fold',
      cls: 'is-unknown', note: health.unknown_reason }, unknownRows) : null,
    bucketGroup({ key: 'in_progress', track: 'board.backlog-progress-fold' }, rowsOf('in_progress')),
    bucketGroup({ key: 'waiting', track: 'board.backlog-waiting-fold', cls: 'is-waiting' }, rowsOf('waiting')),
    bucketGroup({ key: 'queued', track: 'board.backlog-queued-fold' }, rowsOf('queued')),
    bucketGroup({ key: 'blocked', track: 'board.backlog-blocked-fold', cls: 'is-blocked' }, rowsOf('blocked')),
    bucketGroup({ key: 'not_planned', track: 'board.backlog-not-planned-fold',
      cls: 'is-not-planned' }, rowsOf('not_planned')),
  ].forEach(function (node) { if (node) nodes.push(node); });
  [
    foldedBucket({ key: 'umbrella', track: 'board.backlog-umbrella-fold', rows: rowsOf('umbrella') }),
    foldedBucket({ key: 'record', track: 'board.backlog-record-fold', rows: rowsOf('record') }),
    foldedBucket({ key: 'dormant', track: 'board.backlog-dormant-fold', rows: rowsOf('dormant') }),
  ].forEach(function (node) { if (node) nodes.push(node); });
  return nodes;
}
