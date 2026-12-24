/* Settings > This PC > Diagnostics.
 *
 * The sheet lists the last times the tray had to force-restart the webapp
 * (GET /api/diagnostics/incidents), each led by its likely cause and short
 * enough for one phone screenshot. The evidence is only in the saved log. Save log fetches every log's lines in the chosen window
 * (GET /api/diagnostics/log) and saves them on this device as one text file.
 * Both carry the passkey token: the logs name sessions and paths. The lane wake
 * trail (lane-trail.js) is read after the incidents, and again when the window changes.
 */
import { els } from '../state.js';
import { apiRaw } from '../api.js';
import { el, saveFile } from '../widgets/dom-utils.js';
import { runBusy } from '../_vendored/controls/button/busy.js';
import { ensureTerminalToken, terminalJsonApi } from '../shell/webauthn.js';
import { loadLaneTrail } from './lane-trail.js';

export const OUTCOMES = {
  'came-back': ['Came back', ''],
  'not-back': ['Did not come back', 'danger'],
  'restart-failed': ['Restart failed', 'danger'],
  pending: ['Not confirmed', 'attention'],
};

function reasonText(incident) {
  const saw = incident.failed_probes + ' failed checks' + (incident.health === 'down' ? ', nothing listening' : '');
  // A non-breaking space before the dot, so no wrapped line starts with one.
  const why = incident.still ? 'still failing: ' + incident.still : incident.error || incident.trigger;
  return [why, saw].filter(Boolean).join('\u00a0· ');
}

function incidentRow(incident) {
  const row = el('li', 'settings-row');
  const reason = el('span', 'settings-row-hint', reasonText(incident));
  reason.title = reason.textContent;
  const [label, tone] = OUTCOMES[incident.outcome] || OUTCOMES.pending;
  const outcome = el('span', 'settings-row-value', label);
  if (tone) outcome.dataset.tone = tone;
  // Stamped like the log's own lines, so a row can be matched to them.
  const at = el('span', 'diagnostics-at', incident.at.slice(0, 16).replace('T', ' '));
  row.append(el('span', 'settings-row-label', incident.cause), at, outcome, reason);
  return row;
}

function paint(incidents, note) {
  els.diagnosticsIncidents.replaceChildren(...incidents.map(incidentRow));
  els.diagnosticsIncidents.hidden = !incidents.length;
  els.diagnosticsNote.textContent = note;
  els.diagnosticsNote.hidden = !note;
}

async function readIncidents() {
  paint([], 'Loading…');
  try {
    const body = await terminalJsonApi('/api/diagnostics/incidents');
    if (body.error) paint([], 'The list could not be read (' + body.error + ').');
    else paint(body.incidents, body.incidents.length ? '' : 'No forced restarts recorded.');
  } catch (exc) {
    paint([], 'The list could not be read (' + exc.message + ').');
  }
}

function saveLog() {
  const minutes = els.diagnosticsWindow.value;
  return runBusy(els.diagnosticsSave, async function () {
    const res = await apiRaw('/api/diagnostics/log?minutes=' + encodeURIComponent(minutes), {
      terminalToken: await ensureTerminalToken(),
    });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    saveFile('app-launcher-diagnostics-' + minutes + 'min.txt', await res.text());
  }, { done: 'Log saved.', fail: 'Save log failed' });
}

// What the sheet shows, read each time it opens.
export async function readDiagnostics() {
  els.laneTrail.replaceChildren();
  await readIncidents();
  loadLaneTrail({ ask: false });
}

export function wireDiagnostics() {
  document.querySelector('[data-sheet="diagnosticsSheet"]').addEventListener('click', readDiagnostics);
  els.diagnosticsWindow.addEventListener('change', function () { loadLaneTrail({ ask: true }); });
  els.diagnosticsSave.addEventListener('click', saveLog);
}
