// Unit pin for the pre-upload image shrink. Plain Node against the DOM-free
// decision logic; decode/encode are injected. Invoked by
// tests/unit/static_ui/test_image_shrink.py.

import assert from 'node:assert/strict';
import {
  MAX_EDGE, SHRINK_MIN_BYTES, jpegName, shrinkImage, shrinkPlan,
} from '../../../app/webapp/static/terminal/image-shrink.js';

const KB = 1024;
const MB = KB * KB;

// ---- the sizing decision ----------------------------------------------------
assert.deepEqual(shrinkPlan(4032, 3024, 4 * MB, 'image/jpeg'), { width: 2048, height: 1536 }, 'phone photo');
assert.deepEqual(shrinkPlan(3024, 4032, 4 * MB, 'image/jpeg'), { width: 1536, height: 2048 }, 'portrait');
assert.deepEqual(shrinkPlan(1600, 1000, 2 * MB, 'image/png'), { width: 1600, height: 1000 }, 'never upscaled, still re-encoded');
assert.equal(shrinkPlan(4032, 3024, SHRINK_MIN_BYTES, 'image/jpeg'), null, 'small file is left alone');
assert.equal(shrinkPlan(4032, 3024, 4 * MB, 'image/gif'), null, 'gif');
assert.equal(shrinkPlan(4032, 3024, 4 * MB, 'image/svg+xml'), null, 'svg');
assert.equal(shrinkPlan(4032, 3024, 4 * MB, ''), null, 'no type');
assert.equal(shrinkPlan(0, 0, 4 * MB, 'image/jpeg'), null, 'no size');

assert.equal(jpegName('IMG_0412.PNG'), 'IMG_0412.jpg');
assert.equal(jpegName('a.b.webp'), 'a.b.jpg');
assert.equal(jpegName('noext'), 'noext.jpg');
assert.equal(jpegName(''), 'image.jpg');

// ---- shrinkImage with injected decode/encode --------------------------------
const bigFile = (type = 'image/jpeg', size = 4 * MB) =>
  new File([new Uint8Array(size)], 'IMG_1.jpg', { type });
const decodeOf = (w, h, log) => async () => ({ width: w, height: h, close() { log.closed = true; } });

{ // shrinks and keeps a .jpg name
  const log = {};
  const out = await shrinkImage(bigFile(), {
    decode: decodeOf(4032, 3024, log),
    encode: async (_b, w, h) => { log.size = [w, h]; return new Blob([new Uint8Array(300 * KB)]); },
  });
  assert.equal(out.size, 300 * KB);
  assert.equal(out.type, 'image/jpeg');
  assert.equal(out.name, 'IMG_1.jpg');
  assert.deepEqual(log.size, [MAX_EDGE, 1536]);
  assert.ok(log.closed, 'bitmap released');
}
{ // an encode that does not pay keeps the original
  const f = bigFile();
  const out = await shrinkImage(f, {
    decode: decodeOf(4032, 3024, {}),
    encode: async () => new Blob([new Uint8Array(4 * MB - 10)]),
  });
  assert.equal(out, f);
}
{ // a decode failure keeps the original
  const f = bigFile();
  const out = await shrinkImage(f, { decode: async () => { throw new Error('bad'); }, encode: async () => null });
  assert.equal(out, f);
}
{ // a null encode keeps the original
  const f = bigFile();
  assert.equal(await shrinkImage(f, { decode: decodeOf(4000, 3000, {}), encode: async () => null }), f);
}
{ // small and non-raster files never reach the decoder
  const never = { decode: async () => { throw new Error('should not decode'); }, encode: async () => null };
  const small = bigFile('image/jpeg', 100 * KB);
  assert.equal(await shrinkImage(small, never), small);
  const gif = bigFile('image/gif');
  assert.equal(await shrinkImage(gif, never), gif);
  assert.equal(await shrinkImage(null, never), null);
}

console.log('OK');
