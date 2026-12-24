/* Settings › Security › Password: the vendored Security group, wired to this
 * app's auth.
 *
 * The component reads whether a password is stored, builds the Set password
 * sheet and words the outcome. This module hands it the two requests (bearer
 * token; the server asks no passkey here) and the build readout's restart
 * sheet, which it offers only when the server says a restart is needed.
 */

import { bindSecuritySettings } from '../_vendored/access/security-settings/security-settings.js';
import { openRestartSheet } from '../_vendored/shell/page-foot/restart-sheet.js';
import { AuthRequiredError, apiRaw, jsonApi } from '../api.js';

async function postPassword(url, body) {
  let res;
  try {
    res = await apiRaw(url, {
      method: 'POST',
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

// boot() runs again after every sign-in, and each bind builds another sheet.
const boundRows = new WeakSet();

export function wireSecurity(row) {
  if (!row || boundRows.has(row)) return Promise.resolve(null);
  boundRows.add(row);
  return bindSecuritySettings(row, {
    fetchJson: jsonApi,
    postJson: postPassword,
    restart: openRestartSheet,
  });
}
