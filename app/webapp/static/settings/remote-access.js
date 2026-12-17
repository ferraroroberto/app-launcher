/* Settings › Security › Remote access: a read-only row saying how the server was
 * started to listen, and under the group the sentence that explains it. The server
 * words the sentence (src/remote_bind.py's hint), so the page never decides what
 * "reachable" means: until a password is set the app stays on this PC and says so
 * here. A state the server could not confirm reads as not confirmed, never as this
 * PC only.
 */

// States that leave the phone without access for a reason the owner can act on.
const NEEDS_ATTENTION = new Set(['no-password', 'no-cert', 'unknown']);

const VALUES = {
  off: 'Off',
  'no-password': 'This PC only',
  'no-cert': 'This PC only',
  tailnet: 'On',
  'self-signed': 'On',
  unknown: 'Not confirmed',
};

export function remoteAccessValue(info) {
  return VALUES[info && info.state] || VALUES.unknown;
}

export function renderRemoteAccess(body) {
  const info = body && body.remote_access;
  const hint = document.getElementById('remoteAccessHint');
  if (hint) hint.textContent = (info && info.hint) || 'Not confirmed: the server did not say how it listens.';
  document.querySelectorAll('[data-settings-value="remote-access"]').forEach(function (el) {
    el.textContent = el.title = remoteAccessValue(info);
    if (NEEDS_ATTENTION.has((info && info.state) || 'unknown')) el.dataset.tone = 'attention';
    else delete el.dataset.tone;
  });
}
