// Unit pin for the answer sheet's picks toggle: clear every pick, or pick all the
// recommended ones again, over the shown questions only. Synthetic text only.
// Plain Node against the real ES modules, browser globals stubbed first.
// Invoked by tests/unit/board/test_owner_checks.py.

import assert from 'node:assert/strict';
import '../_browser_stubs.mjs';

const { composeAnswers, picksAction, togglePicks } =
  await import('../../../app/webapp/static/board/board-answers.js');

const rec = (label) => ({ label, recommended: true });
const items = [
  { question: 'One?', ref: 'demo#1', options: [{ label: 'A' }, rec('B')] },
  { question: 'Several?', multi: true, options: [rec('A'), { label: 'B' }, rec('C')] },
  { question: 'Open?', options: [{ label: 'A' }] },
  { question: 'Hidden?', options: [rec('A')] },
];
const file = { name: 'shot.png', path: '/tmp/demo/shot.png' };
const prePicks = [[1], [0, 2], [], [0]];
const drafts = prePicks.map((picks) => ({ picks: picks.slice(), other: '', files: [] }));
drafts[1].other = 'not Friday';
drafts[2].files = [file];
const shown = [0, 1, 2];
const picks = () => drafts.map((d) => d.picks);

// --- clear all: picks only, and only on the shown questions ---
assert.equal(picksAction(drafts, shown), 'clear');
togglePicks(items, drafts, shown);
assert.deepEqual(picks(), [[], [], [], [0]], 'a question the filter hid keeps its pick');
assert.equal(drafts[1].other, 'not Friday');
assert.deepEqual(drafts[2].files, [file]);
assert.equal(picksAction(drafts, shown), 'recommend');

// --- pick all recommended: the original pre-picks ---
togglePicks(items, drafts, shown);
assert.deepEqual(picks(), prePicks);

// --- any one pick offers the clear ---
togglePicks(items, drafts, shown);
drafts[2].picks = [0];
assert.equal(picksAction(drafts, shown), 'clear');

// --- after a clear, one pick sends that answer alone ---
togglePicks(items, drafts, shown);
drafts[1].other = '';
drafts[2].files = [];
drafts[0].picks = [0];
assert.equal(
  composeAnswers(items, drafts, '', shown, []),
  'Answers from the Board (1 of 3):\n1. [demo#1] One? → A\nSkipped: 2, 3');

// --- typed words are a single-select's answer; a multi-select keeps both ---
drafts[0] = { picks: [], other: 'neither', files: [] };
drafts[1] = { picks: [], other: 'and Sunday', files: [] };
togglePicks(items, drafts, shown);
assert.deepEqual(picks(), [[], [0, 2], [], [0]]);

console.log('OK answer picks');
