// Unit pin for the "Live now" poll after Back (#3580): it pauses under the
// session view and must read again once the view closes, though Back to the
// tab that never moved fires no tab event. Real live-now.js, poll.js and
// session-overlay.js under plain Node. Run by
// tests/unit/life_os/test_live_now_poll.py.

import assert from 'node:assert/strict';
import './_browser_stubs.mjs';

// A document that delivers events, and timers the test fires by hand.
const events = new EventTarget();
const anything = globalThis.document;
globalThis.document = new Proxy(function () {}, {
  get: (_, prop) => {
    if (prop === 'hidden') return false;
    if (/EventListener$|^dispatchEvent$/.test(String(prop))) return events[prop].bind(events);
    return anything[prop];
  },
});
let armed = null;
const windowStub = globalThis.window;
globalThis.window = new Proxy(function () {}, {
  get: (_, prop) => {
    if (prop === 'setTimeout') return (fn) => { armed = fn; return 1; };
    if (prop === 'clearTimeout') return () => { armed = null; };
    return windowStub[prop];
  },
});
globalThis.sessionStorage = { getItem: () => '{"tab":"lifeos"}', setItem: () => {}, removeItem: () => {} };
globalThis.MutationObserver = globalThis.ResizeObserver = class { observe() {} };
let reads = 0;
globalThis.fetch = async (url) => {
  if (String(url).includes('/api/skill-repo/live')) reads += 1;
  return new Response('{"available": true, "sessions": []}', {
    headers: { 'content-type': 'application/json' },
  });
};

const root = '../../app/webapp/static/';
const { state } = await import(root + 'state.js');
const { wireLiveNow } = await import(root + 'skill-repo/live-now.js');
const { backFromSessionOverlay } = await import(root + 'sessions/session-overlay.js');
const { wireTerminal } = await import(root + 'terminal/terminal.js');
const settle = () => new Promise((resolve) => setImmediate(resolve));

wireTerminal();
state.tab = 'lifeos';
wireLiveNow(() => {}, () => {});
await settle();
assert.equal(reads, 1, 'wiring reads once');

state.sessionView = { session: { session_id: 's1' }, mode: 'chat' };
armed();
await settle();
assert.equal(reads, 1, 'no read while the session view is open');

backFromSessionOverlay();
await settle();
assert.equal(reads, 2, 'Back reads at once');
assert.ok(armed, 'and the next tick is armed');

console.log('OK');
process.exit(0);
