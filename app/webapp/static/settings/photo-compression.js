/* Settings > Photo compression: how far the composer shrinks a photo or screenshot before it
 * uploads it (terminal/image-shrink.js owns what each level does).
 *
 * The value is GET /api/config's `photo_compression`, so a choice made on the phone holds on
 * the desktop too. A tap marks the segment at once and saves; a failed save repaints the stored one.
 */
import { state } from '../state.js';
import { toast } from '../api.js';
import { shrinkLevel } from '../terminal/image-shrink.js';
import { patchConfig } from './claude-options.js';

const SAVED = {
  off: 'Photos upload as they are.',
  light: 'Photo compression: Light.',
  standard: 'Photo compression: Standard.',
};

function control() {
  return document.getElementById('photoCompressionControl');
}

function paint(level) {
  const group = control();
  if (!group) return;
  group.querySelectorAll('[data-compression]').forEach(function (btn) {
    btn.setAttribute('aria-pressed', String(btn.dataset.compression === level));
  });
}

export function renderPhotoCompression(body) {
  paint(shrinkLevel(body && body.photo_compression));
}

export function wirePhotoCompression() {
  const group = control();
  if (!group) return;
  group.addEventListener('click', async function (ev) {
    const btn = ev.target.closest('[data-compression]');
    if (!btn || !group.contains(btn)) return;
    const level = btn.dataset.compression;
    paint(level);
    if (await patchConfig({ photo_compression: level })) {
      toast(SAVED[level], 'good');
    } else {
      renderPhotoCompression(state.config);
    }
  });
}
