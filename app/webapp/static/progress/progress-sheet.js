/* The History sheet: what the fleet shipped and the tokens it spent.
 *
 * Opened from the Usage card's ⋮ menu. It reads GET /api/progress, which
 * answers from its cache at once, so the sheet draws the cached figures the
 * moment it opens, however old, and says when they were last refreshed.
 * Opening never refreshes: a refresh makes one read per project, so it starts
 * only when the owner taps Refresh (?refresh=true). While the server
 * recalculates, a neutral toast on the sheet's footer counts the projects and
 * the sheet polls the cache (never while the tab is hidden); the toast ends as
 * a summary that counts a skipped project and turns red only for a read that
 * failed. Changing the bucket or the range re-reads the cache only.
 *
 * A figure that was not measured shows its word (unknown, unavailable, stale,
 * not measured), never zero. The maths is progress-model.js; the figures are drawn
 * by progress-figures.js, which the Coding page shares.
 */

import { AuthRequiredError, jsonApi, logPollFailure, toast } from '../api.js';
import { staleMessage, setAsyncState } from '../widgets/async-state.js';
import { startPoll } from '../_vendored/data/poll/poll.js';
import { progressFigures } from './progress-figures.js';
import {
  DEFAULT_RANGE, progressUrl, rangeDays, rangeText, refreshProgress, refreshSummary, refreshedLine, summary,
} from './progress-model.js';

// How often the cache is re-read while a refresh runs (the count in the toast
// moves at this pace), and how many times before the sheet stops waiting (a
// first backfill can take minutes).
const POLL_MS = 2000;
const MAX_POLLS = 300;
// The progress toast stays until the sheet replaces or hides it; the summary
// that ends a refresh stays long enough to read, and longer when it is red.
const TOAST_HOLD_MS = 10 * 60 * 1000;
const SUMMARY_MS = 8000;
const SUMMARY_ERROR_MS = 15000;

const view = {
  bucket: 'day',
  range: DEFAULT_RANGE,
  custom: { from: '', to: '' },
  sort: 'prs_merged',
  direction: 'in',
  data: null,
  fetchedAt: null,
  seq: 0,
  failed: false,
  follow: null,
  generation: 0,
  refreshing: false,
};
const figures = progressFigures(node, 'progressHatch');

function dialog() { return document.getElementById('progressSheet'); }
function node(id) { return document.getElementById(id); }
function isOpen() { const d = dialog(); return !!(d && d.open); }

// ------------------------------------------------------------- reading

function currentRange() {
  return rangeDays(view.range, view.custom, new Date());
}

async function read(refresh) {
  const range = currentRange();
  return jsonApi(progressUrl(view.bucket, range.from, range.to, refresh));
}

// The generation moves too, so a refresh still waiting on a read gives up.
function stopPolling() {
  view.generation += 1;
  if (view.follow) view.follow.stop();
  view.follow = null;
}

function hideToast() {
  const host = node('progressToast');
  if (host) host.hidden = true;
}

function showToast(message, kind, ms) {
  const host = node('progressToast');
  if (!host) return;
  toast(message, kind || '', { host: host, icon: kind === 'error' ? 'triangle-alert' : 'refresh-cw', ms: ms || TOAST_HOLD_MS });
}

function runOf(data) {
  return data && data.github ? data.github.run || null : null;
}

// One read of the cache, drawn. A failed read leaves the last good figures up
// under the stale line; with nothing yet it is the error block with a Retry.
async function load(refresh) {
  const seq = ++view.seq;
  const host = node('progressState');
  if (!view.data) setAsyncState(host, 'loading', { message: 'Reading the history…', glyph: 'hourglass' });
  try {
    const data = await read(refresh);
    if (seq !== view.seq || !isOpen()) return null;
    view.data = data;
    view.fetchedAt = new Date();
    view.failed = false;
    setAsyncState(host, 'ready');
    render();
    return data;
  } catch (exc) {
    if (seq !== view.seq) return null;
    if (exc instanceof AuthRequiredError) return null;
    logPollFailure('progress read failed', exc);
    view.failed = true;
    if (view.data) setAsyncState(host, 'stale', { message: staleMessage(view.fetchedAt) });
    else {
      setAsyncState(host, 'error', {
        message: 'Could not read the history.',
        retry: function () { load(false); },
      });
      node('progressContent').hidden = true;
    }
    return null;
  }
}

// Ask the server to recalculate, then follow the cache until it says it is
// done. The answer to the ask is still the cache, so nothing waits on it.
// `before` is the run the sheet held when the owner tapped Refresh, so the
// toast never counts or sums up an earlier run.
async function refresh() {
  if (view.refreshing) return;
  view.refreshing = true;
  syncRefreshButton();
  const before = (runOf(view.data) || {}).started_at || null;
  showToast(refreshProgress(null, before));
  stopPolling();
  const generation = view.generation;
  await load(true);
  // Closed meanwhile: the close handler has already reset the sheet.
  if (generation !== view.generation) return;
  let polls = 0;
  // Counts the projects, or ends the refresh. A read the user's own change
  // superseded still updates view.data, so this follows the sheet's latest
  // answer, not one call's return value.
  const report = function () {
    if (view.data && view.data.refreshing && !view.failed && polls < MAX_POLLS && isOpen()) {
      showToast(refreshProgress(runOf(view.data), before));
      return true;
    }
    endRefresh(before);
    return false;
  };
  if (!report()) return;
  // No activeWhile on view.data: a bucket change can read the finished refresh
  // between ticks, and the next tick must still run to sum it up.
  view.follow = startPoll(async function () {
    await load(false);
    polls += 1;
    if (generation === view.generation) report();
  }, POLL_MS);
}

function endRefresh(before) {
  stopPolling();
  view.refreshing = false;
  syncRefreshButton();
  if (!isOpen()) return;
  if (view.failed || !view.data) {
    showToast('Could not refresh. Showing the last figures.', 'error', SUMMARY_ERROR_MS);
    return;
  }
  if (view.data.refreshing) {
    showToast('Still refreshing. The figures update when it finishes.');
    return;
  }
  const done = refreshSummary(runOf(view.data), before);
  if (!done) hideToast();
  else showToast(done.text, done.kind, done.kind === 'error' ? SUMMARY_ERROR_MS : SUMMARY_MS);
}

function syncRefreshButton() {
  const button = node('progressRefresh');
  if (button) button.disabled = view.refreshing;
}

// -------------------------------------------------------------- render

function render() {
  const data = view.data;
  if (!data) return;
  const sum = summary(data);
  node('progressContent').hidden = false;
  const range = currentRange();
  node('progressSheetSub').textContent = rangeText(data.from || range.from, data.to || range.to) +
    (sum.stale ? ' · some figures are stale' : '');
  node('progressRefreshed').textContent = refreshedLine(data.github);
  figures.render(data, { direction: view.direction, sort: view.sort });
}

// ------------------------------------------------------------ controls

function press(group, attr, value) {
  node('progressSheet').querySelectorAll('[' + attr + ']').forEach(function (button) {
    if (group.contains(button)) button.setAttribute('aria-pressed', String(button.getAttribute(attr) === value));
  });
}

function syncCustomInputs() {
  const custom = view.range === 'custom';
  node('progressCustom').hidden = !custom;
  if (custom && !view.custom.from) {
    const range = rangeDays('30', null, new Date());
    view.custom = { from: range.from, to: range.to };
  }
  node('progressFrom').value = view.custom.from;
  node('progressTo').value = view.custom.to;
}

function onControl(ev) {
  const button = ev.target.closest('button');
  if (!button) return;
  if (button.dataset.bucket) {
    view.bucket = button.dataset.bucket;
    press(button.parentElement, 'data-bucket', view.bucket);
    load(false);
  } else if (button.dataset.range) {
    view.range = button.dataset.range;
    press(button.parentElement, 'data-range', view.range);
    syncCustomInputs();
    load(false);
  } else if (button.dataset.direction) {
    view.direction = button.dataset.direction;
    press(button.parentElement, 'data-direction', view.direction);
    if (view.data) figures.renderTokens(view.data, view.direction);
  } else if (button.dataset.sort) {
    view.sort = button.dataset.sort;
    if (view.data) figures.renderRepos(view.data, view.sort);
  }
}

function onCustomChange() {
  view.custom = { from: node('progressFrom').value, to: node('progressTo').value };
  if (rangeDays('custom', view.custom, new Date()).valid) load(false);
}

function close() {
  const d = dialog();
  if (d && d.open) d.close();
}

export function openProgressSheet() {
  const d = dialog();
  if (!d) return;
  if (!d.open) d.showModal();
  syncCustomInputs();
  load(false);
}

export function wireProgressSheet() {
  const d = dialog();
  if (!d) return;
  d.addEventListener('click', onControl);
  node('progressFrom').addEventListener('change', onCustomChange);
  node('progressTo').addEventListener('change', onCustomChange);
  node('progressRefresh').addEventListener('click', refresh);
  node('progressSheetClose').addEventListener('click', close);
  node('progressSheetDone').addEventListener('click', close);
  d.addEventListener('close', function () {
    stopPolling();
    view.seq += 1;
    view.refreshing = false;
    syncRefreshButton();
    hideToast();
    figures.dispose();
  });
}
