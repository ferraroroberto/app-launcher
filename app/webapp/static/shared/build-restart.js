/* The build readout's restart sheet, wired to this app's auth.
 *
 * The sheet itself is the vendored page-foot restart sheet; this module hands
 * it the two requests it makes. Reads go through jsonApi (the bearer token).
 * The POST also carries the passkey terminal token, because the server gates
 * a restart like the routes that write into a live PTY.
 *
 * The session-host target's warning names how many live sessions the restart
 * ends. The vendored sheet re-reads the target list each time it opens, so the
 * count it shows is the one read then, not the one from page load.
 *
 * The startup toast and the "Update automatically" row ride the same two
 * requests, so a pull, a restart and the setting all take the same passkey
 * gate. The toast restarts only the target the server names (the app, never
 * the session-host).
 */

import { bindAutoUpdate } from '../_vendored/shell/auto-update/auto-update.js';
import { initRestartSheet } from '../_vendored/shell/page-foot/restart-sheet.js';
import { initStartupUpdate } from '../_vendored/shell/page-foot/startup-update.js';
import { AuthRequiredError, apiRaw, jsonApi } from '../api.js';
import { ensureTerminalToken } from '../shell/webauthn.js';

async function postRestart(url, body) {
  let terminalToken;
  try {
    terminalToken = await ensureTerminalToken();
  } catch (_) {
    // A cancelled or failed passkey unlock: the sheet says "not allowed".
    return { status: 401, body: null };
  }
  let res;
  try {
    res = await apiRaw(url, {
      method: 'POST',
      terminalToken,
      contentType: 'application/json',
      body: JSON.stringify(body),
    });
  } catch (exc) {
    if (exc instanceof AuthRequiredError) return { status: 401, body: null };
    throw exc;
  }
  let data = null;
  try { data = await res.json(); } catch (_) { data = null; }
  return { status: res.status, body: data };
}

// boot() runs again after every sign-in, and each initRestartSheet() call appends
// its own sheet and listeners, so one wiring is kept. A call that offered no
// restart (a refused read) is forgotten, so a later boot can still wire it.
let wiring = null;

export function wireBuildRestart(readout) {
  wiring = wiring || initRestartSheet({
    readout,
    fetchJson: jsonApi,
    postJson: postRestart,
  }).then(function (wired) {
    if (!wired) wiring = null;
  });
  return wiring;
}

// boot() runs again after every sign-in, and a toast shown twice would stack. A boot
// that showed nothing (up to date, a refused read) is forgotten so a later boot asks again.
let startupWiring = null;

export function wireStartupUpdate() {
  startupWiring = startupWiring || initStartupUpdate({
    fetchJson: jsonApi,
    postJson: postRestart,
  }).then(function (prompt) {
    if (!prompt) startupWiring = null;
  });
  return startupWiring;
}

// The row binds its switch once; a second boot would add a second click handler.
const boundRows = new WeakSet();

export function wireAutoUpdate(row) {
  if (!row || boundRows.has(row)) return Promise.resolve(false);
  return bindAutoUpdate(row, { fetchJson: jsonApi, postJson: postRestart }).then(function (shown) {
    if (shown) boundRows.add(row);
    return shown;
  });
}
