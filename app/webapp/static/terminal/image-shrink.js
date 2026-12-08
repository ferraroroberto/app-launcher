// Shrink a large photo or screenshot before it is uploaded to a session.
//
// A phone photo is 3-5 MB and a retina screenshot a few MB of PNG, yet the
// agent downsamples anything past ~1.6k px on its long edge anyway, so the
// extra bytes only cost upload time. The sizing decision is pure
// (`shrinkPlan`, tests/js/image_shrink.test.mjs); decode and encode are
// injected so the rest runs under plain Node too.
//
// Never makes things worse: an image the browser cannot decode, a type that
// is not a plain raster, a result that is not clearly smaller, or any error
// hands back the original file untouched.

// Below this a file is already quick to send; re-encoding it would only cost
// legibility.
export const SHRINK_MIN_BYTES = 600 * 1024;
// 2048 px keeps small screenshot text legible after the agent's own downscale.
export const MAX_EDGE = 2048;
export const JPEG_QUALITY = 0.85;
// The re-encoded copy must be at least this much smaller to be worth sending.
const MIN_GAIN = 0.9;

const SHRINKABLE = /^image\/(jpeg|png|webp)$/;

// The size to draw at, or null when the file should go up as it is.
export function shrinkPlan(width, height, bytes, type) {
  if (!SHRINKABLE.test(type || '')) return null;
  if (!(width > 0 && height > 0) || bytes <= SHRINK_MIN_BYTES) return null;
  const scale = Math.min(1, MAX_EDGE / Math.max(width, height));
  return { width: Math.round(width * scale), height: Math.round(height * scale) };
}

// "IMG_0412.HEIC" -> "IMG_0412.jpg": the stored name follows the new bytes.
export function jpegName(name) {
  const stem = String(name || 'image').replace(/\.[^./\\]+$/, '');
  return (stem || 'image') + '.jpg';
}

async function browserDecode(file) {
  return createImageBitmap(file, { imageOrientation: 'from-image' });
}

async function browserEncode(bitmap, width, height) {
  const canvas = typeof OffscreenCanvas === 'function'
    ? new OffscreenCanvas(width, height)
    : Object.assign(document.createElement('canvas'), { width: width, height: height });
  const ctx = canvas.getContext('2d');
  // JPEG has no alpha: a transparent PNG would turn black behind its text.
  ctx.fillStyle = '#fff';
  ctx.fillRect(0, 0, width, height);
  ctx.drawImage(bitmap, 0, 0, width, height);
  if (typeof canvas.convertToBlob === 'function') {
    return canvas.convertToBlob({ type: 'image/jpeg', quality: JPEG_QUALITY });
  }
  return new Promise(function (resolve) { canvas.toBlob(resolve, 'image/jpeg', JPEG_QUALITY); });
}

// -> the File to upload (the original when shrinking does not pay).
// `deps` is a test seam: {decode(file) -> {width, height, close?}, encode(bitmap, w, h) -> Blob|null}.
export async function shrinkImage(file, deps) {
  const decode = (deps && deps.decode) || browserDecode;
  const encode = (deps && deps.encode) || browserEncode;
  if (!file || !SHRINKABLE.test(file.type || '') || file.size <= SHRINK_MIN_BYTES) return file;
  let bitmap = null;
  try {
    bitmap = await decode(file);
    const plan = shrinkPlan(bitmap.width, bitmap.height, file.size, file.type);
    if (!plan) return file;
    const blob = await encode(bitmap, plan.width, plan.height);
    if (!blob || !(blob.size > 0) || blob.size > file.size * MIN_GAIN) return file;
    return new File([blob], jpegName(file.name), { type: 'image/jpeg', lastModified: file.lastModified });
  } catch (exc) {
    console.warn('[image-shrink] kept the original', file.name, exc && exc.message);
    return file;
  } finally {
    if (bitmap && typeof bitmap.close === 'function') bitmap.close();
  }
}
