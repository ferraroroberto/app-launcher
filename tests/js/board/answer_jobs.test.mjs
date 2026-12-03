// Unit pin for the sent answers' rows: which jobs show, which owner checks
// the sheet does not ask again, and this page's own jobs before a poll has
// them. Synthetic data only. Plain Node against the real ES module, browser
// globals stubbed first. Invoked by tests/unit/board/test_owner_checks.py.

import assert from 'node:assert/strict';
import '../_browser_stubs.mjs';

const { DONE_SHOWN_MS, allJobs, answeringRefs, rememberJobs, shownJobs } =
  await import('../../../app/webapp/static/board/answer-jobs.js');

const NOW_S = 1000;
const job = (key, state, extra) => Object.assign(
  { key, state, kind: 'owner_check', label: 'demo#' + key, created_at: NOW_S, updated_at: NOW_S }, extra);

// A landed row shows for a while, then leaves; every other state stays.
const jobs = [job('1', 'done'), job('2', 'done', { updated_at: NOW_S - DONE_SHOWN_MS / 1000 - 1 }),
  job('3', 'failed'), job('4', 'unconfirmed'), job('5', 'running'), job('6', 'received')];
assert.deepEqual(shownJobs(jobs, NOW_S * 1000).map((j) => j.key), ['1', '3', '4', '5', '6']);

// The sheet skips an owner check whose answer is with the webapp or may have
// landed; a done one is the owner-check list's to drop, a failed one is asked again.
assert.deepEqual(answeringRefs(jobs.concat([job('7', 'received', { kind: 'chief_send', label: 'chief' })])),
  ['demo#4', 'demo#5', 'demo#6']);

// The page's own job shows before any poll carries it, and a newer copy of
// its own beats the poll's older one; once past the grace, the poll's word is final.
rememberJobs([job('8', 'received'), job('3', 'received', { updated_at: NOW_S + 5 })]);
assert.deepEqual(allJobs([job('3', 'failed')], NOW_S + 1).map((j) => [j.key, j.state]),
  [['3', 'received'], ['8', 'received']]);
assert.deepEqual(allJobs([job('3', 'failed', { updated_at: NOW_S + 9 })], NOW_S + 120).map((j) => [j.key, j.state]),
  [['3', 'failed']]);

console.log('OK answer jobs');
