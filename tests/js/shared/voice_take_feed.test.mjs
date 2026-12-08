// Unit pin for shared/voice-take-feed.js: a take's chunks recorded before the
// streamed session opens are held, in order, and sent first once it connects;
// a take whose session never opens takes them back for one upload. Runs under
// plain Node against the real ES module; invoked by
// tests/unit/static_ui/test_voice_take_feed.py.

import assert from 'node:assert/strict';

const { createTakeFeed, createTakeTiming } =
  await import('../../../app/webapp/static/shared/voice-take-feed.js');

// Held while no sink is connected, then flushed in order, then passed through.
{
  const feed = createTakeFeed();
  feed.push('a');
  feed.push('b');
  const sent = [];
  assert.equal(feed.connect((c) => sent.push(c)), 2);
  assert.deepEqual(sent, ['a', 'b']);
  feed.push('c');
  assert.deepEqual(sent, ['a', 'b', 'c']);
  assert.deepEqual(feed.take(), [], 'nothing is held once connected');
}

// Never connected: the held take comes back whole, once.
{
  const feed = createTakeFeed();
  feed.push('a');
  feed.push('b');
  assert.deepEqual(feed.take(), ['a', 'b']);
  assert.deepEqual(feed.take(), []);
}

// Connecting with nothing held flushes nothing.
{
  const feed = createTakeFeed();
  const sent = [];
  assert.equal(feed.connect((c) => sent.push(c)), 0);
  feed.push('x');
  assert.deepEqual(sent, ['x']);
}

// Timing: ms since the tap, first mark wins, unreached steps left out.
{
  let t = 1000;
  const timing = createTakeTiming(() => t);
  t = 1040;
  timing.mark('mic');
  t = 1045;
  timing.mark('recording');
  t = 1500;
  timing.mark('mic');
  t = 3100;
  timing.mark('session', 'streamed');
  assert.equal(timing.ms('mic'), 40);
  assert.equal(timing.ms('first chunk'), null);
  assert.equal(
    timing.line(),
    '[dictation] timing from tap: mic 40 ms, recording 45 ms, session 2100 ms (streamed)',
  );
  assert.equal(createTakeTiming(() => 0).line(), '[dictation] timing from tap: no step reached');
}

console.log('ok');
