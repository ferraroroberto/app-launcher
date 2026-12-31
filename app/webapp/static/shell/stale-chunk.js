/* A lazy import that failed: offer the reload instead of a module error.
 *
 * The server keeps one earlier build, so a page further behind than that gets
 * a 404 for a chunk it has not loaded yet. The prompt is the vendored build
 * watch's (same markup, so build-watch.css styles it); the watch exposes no way
 * to raise it between its own reads. It goes up only once the server confirms
 * a newer build: unknown is not stale.
 */

import { icon } from '../_vendored/shell/icons/icons.js';
import { stampOf, verdict } from '../_vendored/shell/build-watch/build-watch.js';

async function serverMovedOn() {
  try {
    const res = await fetch('/api/version', { cache: 'no-store', credentials: 'same-origin' });
    const body = res.ok ? await res.json() : null;
    return verdict(stampOf(import.meta.url), body && body.asset_hash) === 'stale';
  } catch (_) {
    return false;
  }
}

function showPrompt() {
  const shown = document.getElementById('buildPrompt');
  if (shown) {
    shown.hidden = false;
    return;
  }
  const root = document.createElement('div');
  root.id = 'buildPrompt';
  // `from-chunk` hides the watch's own copy if it raises one later.
  root.className = 'toast build-prompt from-chunk';
  root.dataset.surface = 'app.update-banner';
  root.setAttribute('role', 'status');
  root.innerHTML =
    '<span class="build-prompt-text">New version available</span>' +
    '<button data-track="build.reload" type="button" class="button-primary build-prompt-reload">Reload</button>' +
    '<button data-track="build.dismiss" type="button" class="icon-button build-prompt-dismiss" aria-label="Dismiss">' +
    icon('x') + '</button>';
  root.querySelector('.build-prompt-reload').addEventListener('click', function () { location.reload(); });
  root.querySelector('.build-prompt-dismiss').addEventListener('click', function () { root.hidden = true; });
  document.body.appendChild(root);
}

// The `.catch` of a lazy `import()`: always rejects, so the caller's own
// failure path still runs. api.js::apiFailToast stays quiet once the prompt is up.
export async function offerReload(exc) {
  if (await serverMovedOn()) {
    showPrompt();
    exc.reloadOffered = true;
    throw exc;
  }
  throw new Error('part of the page did not load; reload and try again');
}
