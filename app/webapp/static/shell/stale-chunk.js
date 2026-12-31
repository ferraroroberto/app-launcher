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

function button(className, html, onClick) {
  const el = document.createElement('button');
  el.type = 'button';
  el.className = className;
  el.innerHTML = html;
  el.addEventListener('click', onClick);
  return el;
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
  const text = document.createElement('span');
  text.className = 'build-prompt-text';
  text.textContent = 'New version available';
  const reload = button('button-primary build-prompt-reload', 'Reload', function () { location.reload(); });
  reload.dataset.track = 'build.reload';
  const close = button('icon-button build-prompt-dismiss', icon('x'), function () { root.hidden = true; });
  close.dataset.track = 'build.dismiss';
  close.setAttribute('aria-label', 'Dismiss');
  root.append(text, reload, close);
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
