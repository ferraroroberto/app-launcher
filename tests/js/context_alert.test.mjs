// Unit pin for the context thresholds: the Telegram sessions' alert and the
// colour tiers every context figure shares. Runs
// under plain Node against the real ES module channel-sessions.js's summary
// line and popup read it from. Invoked by tests/unit/board/test_context_alert.py.

import assert from 'node:assert/strict';
import { CONTEXT_ALERT_PCT, contextAlert, contextTier } from '../../app/webapp/static/shared/format.js';

assert.equal(CONTEXT_ALERT_PCT, 50);

// At the threshold counts (>=), one point under does not.
assert.equal(contextAlert(50), true);
assert.equal(contextAlert(49), false);
assert.equal(contextAlert(49.9), false);
assert.equal(contextAlert(100), true);
assert.equal(contextAlert(0), false);

// "Not known" is never an alert: a missing figure is not a full context.
assert.equal(contextAlert(null), false);
assert.equal(contextAlert(undefined), false);
assert.equal(contextAlert(NaN), false);
assert.equal(contextAlert('80'), false);

// Colour tiers: orange above 30, red above 50; both edges are exclusive.
assert.equal(contextTier(29), 'good');
assert.equal(contextTier(30), 'good');
assert.equal(contextTier(31), 'warn');
assert.equal(contextTier(49), 'warn');
assert.equal(contextTier(50), 'warn');
assert.equal(contextTier(51), 'danger');
assert.equal(contextTier(null), 'muted');
assert.equal(contextTier(NaN), 'muted');

console.log('OK');
