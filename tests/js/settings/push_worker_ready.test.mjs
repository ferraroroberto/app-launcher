// Pin for Settings > Notifications' wait for the push worker (static/settings/
// push-worker.js): a subscribe needs an ACTIVE worker, and register() resolves
// while it is still installing. Invoked by tests/unit/core/test_push_worker_ready.py.

import assert from 'node:assert/strict';

const { activeRegistration, WORKER_START_MESSAGE } =
  await import('../../../app/webapp/static/settings/push-worker.js');

// A worker that activates 20 ms after register() resolved.
const reg = { active: null };
const ready = new Promise((resolve) => setTimeout(() => { reg.active = {}; resolve(reg); }, 20));
const got = await activeRegistration(ready, 1000);
assert.equal(got, reg);
assert.ok(got.active, 'resolved before the worker was active');

// A worker that never activates fails with the distinct message, not a raw PushManager one.
await assert.rejects(
  activeRegistration(new Promise(() => {}), 30),
  (exc) => exc.message === WORKER_START_MESSAGE && /did not start/.test(exc.message),
);

console.log('OK');
