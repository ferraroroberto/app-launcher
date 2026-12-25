/* Settings › Security › Remote access: a read-only row whose line says how the
 * server was started to listen. The server words the sentence
 * (src/remote_bind.py's hint), so the page never decides what "reachable" means:
 * until a password is set the app stays on this PC and says so here. A state the
 * server could not confirm reads as not confirmed, never as this PC only.
 */

export function renderRemoteAccess(body) {
  const info = body && body.remote_access;
  const hint = document.getElementById('remoteAccessHint');
  if (hint) hint.textContent = (info && info.hint) || 'Not confirmed: the server did not say how it listens.';
}
