// Unit pin for a message's time label (#3083): time-stamp.js stampLabel.
// Today is the clock, yesterday says so, anything older is its date, by the
// viewer's local day. Runs under plain Node; invoked by
// tests/unit/static_ui/test_time_stamp.py.

import assert from 'node:assert/strict';

const { stampLabel, fullStamp } = await import('../../../app/webapp/static/shared/time-stamp.js');

const clock = (d) => new Intl.DateTimeFormat([], { hour: '2-digit', minute: '2-digit' }).format(d);
const check = (d, now, want) => assert.equal(stampLabel(d.toISOString(), now), want);

const now = new Date(2026, 11, 11, 0, 0, 30);          // local 11 Dec 2026, just past midnight

// Either side of midnight: a minute apart, two different days.
const first = new Date(2026, 11, 11, 0, 0);
const last = new Date(2026, 11, 10, 23, 59);
check(first, now, clock(first));
check(last, now, 'Yesterday · ' + clock(last));
// The same message read a minute earlier was today's.
check(last, new Date(2026, 11, 10, 23, 59, 30), clock(last));
// Yesterday reaches back to its own midnight and no further.
check(new Date(2026, 11, 10, 0, 0), now, 'Yesterday · ' + clock(new Date(2026, 11, 10, 0, 0)));
const older = new Date(2026, 11, 9, 23, 59);
check(older, now, 'Dec 9');
// Another year carries it; yesterday across the new year does not need it.
const lastYear = new Date(2025, 11, 9, 19, 36);
check(lastYear, now, 'Dec 9, 2025');
assert.equal(fullStamp(older.toISOString()), 'Wed, Dec 9, 2026 · ' + clock(older));
const eve = new Date(2025, 11, 31, 19, 36);
check(eve, new Date(2026, 0, 1, 9, 0), 'Yesterday · ' + clock(eve));
// Unreadable values give nothing, so the caller drops the part.
for (const bad of [null, undefined, '', 'not a date']) assert.equal(stampLabel(bad, now), '');

console.log('OK');
