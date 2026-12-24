// Unit pin for the Coding page's words and rows. Runs under plain Node against the
// real ES module. Invoked by tests/unit/progress/test_progress_model_js.py.

import assert from 'node:assert/strict';
import {
  countPoints, flowTiles, flowUrl, focusVerdict, gatesVerdict, hoursText, issueRow, issuesUrl, orderVerdict,
  parallelVerdict, pct, problemLine, rhythmVerdict, sourceRows,
} from '../../app/webapp/static/coding-flow/flow-model.js';

assert.deepEqual([null, 0.5, 5.25, 47, 60, 400].map(hoursText), ['unknown', '30 min', '5.3 h', '47 h', '2.5 d', '17 d']);
assert.equal(pct(null), 'unknown');

const range = { from: '2026-11-01', to: '2026-11-02' };
assert.equal(flowUrl('day', range, true), '/api/coding-flow?bucket=day&from=2026-11-01&to=2026-11-02&refresh=true');
assert.equal(issuesUrl(range, { outcome: 'open', repo: '' }, 25), '/api/coding-flow/issues?from=2026-11-01&to=2026-11-02&offset=25&outcome=open');

// A source never read is unknown in the tiles and a gap in the series, never 0.
const data = {
  buckets: ['2026-11-01', '2026-11-02'],
  counts: { filed: [1, 2], started: [null, 4], merged: [null, null] },
  pace: { wait: null, work: 1.5, total: 30 },
};
const tile = Object.fromEntries(flowTiles(data).map((t) => [t.key, t]));
assert.equal(tile.filed.value, '3');
assert.equal(tile.started.sub, 'part of the range');
assert.equal(tile.merged.value, 'unknown');
assert.equal(tile.wait.value, 'unknown');
assert.equal(countPoints(data)[0].started, null);

assert.match(orderVerdict({ position: 0.1, age_hours: 5, started: 9 }), /oldest first \(FIFO\).*10%.*5\.0 h/);
assert.match(orderVerdict({ position: 0.9, age_hours: 5, started: 9 }), /newest first \(LIFO\)/);
assert.match(orderVerdict({ position: 0.5, age_hours: 5, started: 9 }), /No clear order/);
assert.match(orderVerdict({ position: null, started: 0 }), /No lane start known/);
assert.equal(gatesVerdict([null, { runs: 4, red: 1 }]), '1 of 4 runs red (25%)');
assert.equal(gatesVerdict([null]), 'Gate runs unknown in this range');
assert.equal(parallelVerdict({ average: null }), 'No running lane known in this range');
assert.match(focusVerdict({ total: 5, top1: 0.6, top2: 1, repos: 2 }), /60%.*100%.*2 repos/);
const rhythm = { kinds: { merged: { total: 3, peak_day: 1, peak_hour: 17 } }, quiet: { from: 23, to: 6 } };
assert.equal(rhythmVerdict(rhythm, 'merged'), 'Busiest on Tuesdays and at 17:00. Quiet 23:00 to 06:00 across all three.');
const flat = { total: 24, peak_day: 0, peak_hour: 0, hours: Array.from({ length: 24 }, (_, h) => (h === 4 ? 1 : 3)) };
assert.match(rhythmVerdict({ kinds: { filed: flat, started: flat, merged: flat }, quiet: null }, 'merged'), /No hour is quiet; the calmest is 04:00/);

const ok = { state: 'ok', reason: null, read_at: '2026-11-04T11:00:00Z', since: null };
const sources = { github: ok, chief_map: ok, lane_events: ok, lane_log: { state: 'unknown', reason: 'lane-log.jsonl is not there', read_at: null } };
assert.equal(problemLine(sources), 'Finished lanes: unknown');
assert.equal(problemLine({ ...sources, lane_log: ok }), '');
const lane = sourceRows(sources, new Date('2026-11-04T12:00:00Z')).find((r) => r.key === 'lane_log');
assert.deepEqual([lane.chip, lane.ok, lane.detail], ['unknown', false, 'lane-log.jsonl is not there']);

const issue = {
  repo: 'atlas', number: 4, title: 'T', url: 'https://example.test/me/atlas/issues/4', outcome: 'merged', pr: 9,
  opened_at: '2026-11-01T00:00:00Z', started_at: '2026-11-01T02:00:00Z', closed_at: '2026-11-01T03:00:00Z',
  hours: { wait: 2, work: 1, total: 3 },
};
const row = issueRow(issue, null);
assert.equal(row.prUrl, 'https://example.test/me/atlas/pull/9');
assert.deepEqual(row.steps.map((s) => [s.label, s.after]), [['Opened', null], ['Lane started', 2], ['Merged', 1]]);
// No lane: unknown before lanes were recorded, "none" after.
const bare = { ...issue, started_at: null, hours: { wait: null, work: null, total: 3 } };
assert.equal(issueRow(bare, '2026-11-02T00:00:00Z').steps[1].label, 'Lane start unknown');
assert.equal(issueRow(bare, '2026-10-01T00:00:00Z').steps[1].label, 'No lane recorded');
assert.equal(issueRow(bare, null).steps[2].after, 3);

console.log('OK');
