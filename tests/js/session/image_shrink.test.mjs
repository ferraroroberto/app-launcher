// Unit pin for the pre-upload image shrink. Plain Node against the DOM-free
// decision logic; decode/encode are injected. Invoked by
// tests/unit/static_ui/test_image_shrink.py.

import assert from 'node:assert/strict';
import {
  LEVELS, SHRINK_MIN_BYTES, jpegName, shrinkImage, shrinkLevel, shrinkPlan,
} from '../../../app/webapp/static/terminal/image-shrink.js';

const KB = 1024;
const MB = KB * KB;

// ---- the sizing decision ----------------------------------------------------
const jpg = (width, height, quality) => ({ width, height, type: 'image/jpeg', quality });
const plan = (w, h, type, level, bytes = 4 * MB) => shrinkPlan(w, h, bytes, type, level);

// Light: 3072 px, q0.92.
assert.deepEqual(plan(4032, 3024, 'image/jpeg', 'light'), jpg(3072, 2304, 0.92), 'light photo');
assert.deepEqual(plan(3024, 4032, 'image/jpeg', 'light'), jpg(2304, 3072, 0.92), 'light portrait');
assert.deepEqual(plan(1600, 1000, 'image/jpeg', 'light'), jpg(1600, 1000, 0.92), 'never upscaled');
assert.equal(plan(1290, 2796, 'image/png', 'light'), null, 'a screenshot inside the cap goes up lossless');
assert.deepEqual(plan(3840, 2160, 'image/png', 'light'),
  { width: 3072, height: 1728, type: 'image/png', quality: 0.92 }, 'a larger one is scaled, still PNG');

// Standard: 2048 px, q0.85, screenshots included.
assert.deepEqual(plan(4032, 3024, 'image/jpeg', 'standard'), jpg(2048, 1536, 0.85), 'standard photo');
assert.deepEqual(plan(3024, 4032, 'image/jpeg', 'standard'), jpg(1536, 2048, 0.85), 'standard portrait');
assert.deepEqual(plan(1600, 1000, 'image/png', 'standard'), jpg(1600, 1000, 0.85), 'standard screenshot');

// Off: nothing is ever planned.
assert.equal(plan(4032, 3024, 'image/jpeg', 'off'), null);
assert.equal(plan(3840, 2160, 'image/png', 'off'), null);

// The default, also for a level not read yet.
assert.equal(shrinkLevel(undefined), 'light');
assert.equal(shrinkLevel('toString'), 'light');
assert.equal(shrinkLevel('off'), 'off');
assert.deepEqual(plan(4032, 3024, 'image/jpeg', undefined), jpg(3072, 2304, LEVELS.light.quality));

assert.equal(plan(4032, 3024, 'image/jpeg', 'light', SHRINK_MIN_BYTES), null, 'small file is left alone');
assert.equal(plan(4032, 3024, 'image/gif', 'light'), null, 'gif');
assert.equal(plan(4032, 3024, 'image/svg+xml', 'light'), null, 'svg');
assert.equal(plan(4032, 3024, '', 'light'), null, 'no type');
assert.equal(plan(0, 0, 'image/jpeg', 'light'), null, 'no size');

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
  const out = await shrinkImage(bigFile(), 'standard', {
    decode: decodeOf(4032, 3024, log),
    encode: async (_b, p) => { log.size = [p.width, p.height]; return new Blob([new Uint8Array(300 * KB)]); },
  });
  assert.equal(out.size, 300 * KB);
  assert.equal(out.type, 'image/jpeg');
  assert.equal(out.name, 'IMG_1.jpg');
  assert.deepEqual(log.size, [2048, 1536]);
  assert.ok(log.closed, 'bitmap released');
}
{ // an encode that does not pay keeps the original
  const f = bigFile();
  const out = await shrinkImage(f, 'light', {
    decode: decodeOf(4032, 3024, {}),
    encode: async () => new Blob([new Uint8Array(4 * MB - 10)]),
  });
  assert.equal(out, f);
}
{ // a decode failure keeps the original
  const f = bigFile();
  const out = await shrinkImage(f, 'light', { decode: async () => { throw new Error('bad'); }, encode: async () => null });
  assert.equal(out, f);
}
{ // a null encode keeps the original
  const f = bigFile();
  assert.equal(await shrinkImage(f, 'light', { decode: decodeOf(4000, 3000, {}), encode: async () => null }), f);
}
{ // small and non-raster files never reach the decoder
  const never = { decode: async () => { throw new Error('should not decode'); }, encode: async () => null };
  const small = bigFile('image/jpeg', 100 * KB);
  assert.equal(await shrinkImage(small, 'light', never), small);
  const gif = bigFile('image/gif');
  assert.equal(await shrinkImage(gif, 'light', never), gif);
  assert.equal(await shrinkImage(null, 'light', never), null);
}

{ // Off hands back the very file picked, without decoding it
  const never = { decode: async () => { throw new Error('should not decode'); }, encode: async () => null };
  const f = bigFile();
  assert.equal(await shrinkImage(f, 'off', never), f);
}
{ // a scaled screenshot stays a PNG under its own name
  const out = await shrinkImage(new File([new Uint8Array(4 * MB)], 'shot.png', { type: 'image/png' }), 'light', {
    decode: decodeOf(3840, 2160, {}),
    encode: async (_b, p) => new Blob([new Uint8Array(MB)], { type: p.type }),
  });
  assert.equal(out.type, 'image/png');
  assert.equal(out.name, 'shot.png');
}

console.log('OK');
