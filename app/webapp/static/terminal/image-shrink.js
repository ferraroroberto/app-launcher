// Shrink a large photo or screenshot before it is uploaded to a session.
//
// A phone photo is 3-5 MB and a retina screenshot a few MB of PNG, so the
// extra bytes cost upload time, but shrinking too far loses small text: how
// much to shrink is the Settings > Photo compression level. The sizing decision
// is pure (`shrinkPlan`, tests/js/session/image_shrink.test.mjs); decode and
// encode are injected so the rest runs under plain Node too.
//
// Never makes things worse: an image the browser cannot decode, a type that
// is not a plain raster, a result that is not clearly smaller, or any error
// hands back the original file untouched.

// Below this a file is already quick to send; re-encoding it would only cost
// legibility.
export const SHRINK_MIN_BYTES = 600 * 1024;
// `off` sends every file as picked. `keepPng` leaves a screenshot lossless: it is
// redrawn only past `maxEdge`, since a canvas re-encode of one at its own size,
// as PNG or JPEG, tends to come out larger than the phone's file.
export const LEVELS = {
  off: null,
  light: { maxEdge: 3072, quality: 0.92, keepPng: true },
  standard: { maxEdge: 2048, quality: 0.85, keepPng: false },
};
export const DEFAULT_LEVEL = 'light';
// The re-encoded copy must be at least this much smaller to be worth sending.
const MIN_GAIN = 0.9;

const SHRINKABLE = /^image\/(jpeg|png|webp)$/;

// A level the Settings control can send; anything else (config not read yet)
// is the default.
export function shrinkLevel(level) {
  return Object.prototype.hasOwnProperty.call(LEVELS, level) ? level : DEFAULT_LEVEL;
}

// Whether a file is worth decoding at all.
function candidate(bytes, type, spec) {
  return !!spec && SHRINKABLE.test(type || '') && bytes > SHRINK_MIN_BYTES;
}

// What to draw and how to encode it, or null when the file should go up as it is.
export function shrinkPlan(width, height, bytes, type, level) {
  const spec = LEVELS[shrinkLevel(level)];
  if (!candidate(bytes, type, spec) || !(width > 0 && height > 0)) return null;
  const scale = Math.min(1, spec.maxEdge / Math.max(width, height));
  const png = spec.keepPng && type === 'image/png';
  if (png && scale === 1) return null;
  return {
    width: Math.round(width * scale),
    height: Math.round(height * scale),
    type: png ? 'image/png' : 'image/jpeg',
    quality: spec.quality,
  };
}

// "IMG_0412.HEIC" -> "IMG_0412.jpg": the stored name follows the new bytes.
export function jpegName(name) {
  const stem = String(name || 'image').replace(/\.[^./\\]+$/, '');
  return (stem || 'image') + '.jpg';
}

async function browserDecode(file) {
  return createImageBitmap(file, { imageOrientation: 'from-image' });
}

async function browserEncode(bitmap, plan) {
  const width = plan.width;
  const height = plan.height;
  const canvas = typeof OffscreenCanvas === 'function'
    ? new OffscreenCanvas(width, height)
    : Object.assign(document.createElement('canvas'), { width: width, height: height });
  const ctx = canvas.getContext('2d');
  // JPEG has no alpha: a transparent PNG would turn black behind its text. White
  // is part of the saved picture, not an app colour, so it follows no token.
  if (plan.type === 'image/jpeg') {
    ctx.fillStyle = '#fff'; // js-color-literal-exempt: part of the saved picture, not an app colour
    ctx.fillRect(0, 0, width, height);
  }
  ctx.drawImage(bitmap, 0, 0, width, height);
  if (typeof canvas.convertToBlob === 'function') {
    return canvas.convertToBlob({ type: plan.type, quality: plan.quality });
  }
  return new Promise(function (resolve) { canvas.toBlob(resolve, plan.type, plan.quality); });
}

// -> the File to upload (the original when the level or the result says so).
// `deps` is a test seam: {decode(file) -> {width, height, close?}, encode(bitmap, plan) -> Blob|null}.
export async function shrinkImage(file, level, deps) {
  const decode = (deps && deps.decode) || browserDecode;
  const encode = (deps && deps.encode) || browserEncode;
  if (!file || !candidate(file.size, file.type, LEVELS[shrinkLevel(level)])) return file;
  let bitmap = null;
  try {
    bitmap = await decode(file);
    const plan = shrinkPlan(bitmap.width, bitmap.height, file.size, file.type, level);
    if (!plan) return file;
    const blob = await encode(bitmap, plan);
    if (!blob || !(blob.size > 0) || blob.size > file.size * MIN_GAIN) return file;
    const name = plan.type === 'image/jpeg' ? jpegName(file.name) : file.name;
    return new File([blob], name, { type: plan.type, lastModified: file.lastModified });
  } catch (exc) {
    console.warn('[image-shrink] kept the original', file.name, exc && exc.message);
    return file;
  } finally {
    if (bitmap && typeof bitmap.close === 'function') bitmap.close();
  }
}
