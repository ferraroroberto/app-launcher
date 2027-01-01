/* Which rows are in a package update and why the rest are not, as plain functions
 * of the listing and the run's progress, so the card and the sheet always agree.
 *
 * A "move" is one package in one repo that the update changes, or tried to. A run
 * also walks the pins already on their release (to close the update bot's stale
 * pull requests); those are not moves and are never counted.
 */

import { fmtDuration } from '../shared/format.js';

// What a run says its current item is doing, with how long that step has run.
export function stepWords(run) {
  if (!run || !run.step) return '';
  const since = Date.parse(run.step_at) / 1000;
  return since ? run.step + ', ' + fmtDuration(since, { fromEpoch: true, granular: true }) : run.step;
}

// The separator of the server's `current` label (src/package_sync/run.py).
export const SEP = '\u00a0· ';

export function keyOf(x) {
  return x.id + ':' + x.package;
}

// Whether a finished result is a move that was made or tried: a skip, an up-to-date
// pin and an unknown that never cut a branch changed nothing.
export function tried(x) {
  return x.outcome === 'merged' || x.outcome === 'open' || x.outcome === 'failed' ||
    (x.outcome === 'unknown' && !!x.branch);
}

export function movable(row) {
  return row.state === 'behind' && !row.settings_error;
}

// Why a listed pin would not be moved: the chip's outcome and one line. Null for a move.
export function idleWhy(row) {
  if (row.settings_error) return { outcome: 'skipped', why: 'will be skipped: ' + row.settings_error };
  if (row.state === 'current') return { outcome: 'current', why: 'already on ' + row.pinned };
  if (row.state === 'stale') {
    return { outcome: 'current', why: 'already on ' + row.pinned + ' at origin; this checkout is behind' };
  }
  if (row.state === 'unknown') {
    return { outcome: 'unknown', why: 'version unknown: ' + (row.source_error || 'it is newer than every release') };
  }
  return null;
}

// Judged from where the run found the pin, not from the listing's: a move in flight
// has already written the new pin into the checkout.
function isMove(item, row) {
  if (item.to || !row) return true;
  return !row.settings_error && row.state !== 'unknown' && row.state !== 'stale' && !!row.latest && item.from !== row.latest;
}

// Before a run: what pressing Update would move, and what it would not.
export function planSections(repos) {
  return {
    moves: repos.filter(movable),
    out: repos.filter(function (row) { return !movable(row); })
      .map(function (row) { return { row: row, ...idleWhy(row) }; }),
  };
}

/* During and after a run. `moves` are the settled ones, `current` the one in flight and
 * `waiting` the rest, in run order; `out` holds everything else with its reason. `total`
 * counts exactly the moves, so the progress line and the section never disagree. */
export function runSections(repos, run) {
  const results = (run && run.results) || [];
  const items = (run && run.items) || [];
  const finished = !!(run && run.finished_at);
  const rows = new Map(repos.map(function (row) { return [keyOf(row), row]; }));
  const settled = new Set(results.map(keyOf));
  const moves = results.filter(tried);
  const out = results.filter(function (x) { return !tried(x); }).map(function (x) { return { result: x }; });
  const waiting = [];
  let current = null;
  items.forEach(function (item) {
    if (settled.has(keyOf(item))) return;
    const row = rows.get(keyOf(item));
    const label = (!finished && run.current) || '';
    const inFlight = label.startsWith(item.name + SEP + item.package + SEP);
    if (inFlight && (label.includes('\u2192') || isMove(item, row))) current = item;
    else if (!isMove(item, row)) {
      out.push({ item: item, ...((row && idleWhy(row)) || { outcome: 'current', why: 'already on ' + item.from }) });
    } else if (finished) out.push({ item: item, outcome: 'unknown', why: 'not run: the run stopped early' });
    else waiting.push(item);
  });
  const seen = new Set([...settled, ...items.map(keyOf)]);
  repos.forEach(function (row) {
    if (seen.has(keyOf(row))) return;
    out.push({ row: row, outcome: 'out', why: 'not part of this run' });
  });
  const total = moves.length + waiting.length + (current ? 1 : 0);
  return { moves, current, waiting, out, total, step: Math.min(moves.length + 1, total) };
}
