/* The health light's sheet: when the launcher last answered, whether the
 * session host answers, the last forced restart with its likely cause, and the
 * chief doorbell. launcher-light.js owns the state and redraws the open sheet
 * on every poll. A fact that could not be read says Unknown. */

import { el, sheetRow } from '../widgets/dom-utils.js';
import { OUTCOMES, readDiagnostics } from '../settings/diagnostics.js';
import { openSettingsAt } from '../tabs.js';
import { stamp } from './launcher-light.js';

const dialog = document.getElementById('launcherSheet');
const body = document.getElementById('launcherSheetBody');

function add(label, value, key, tone, note) {
  const row = sheetRow(label, value, key);
  if (tone) row.lastChild.dataset.tone = tone;
  body.appendChild(row);
  if (note) body.appendChild(el('p', 'cpu-sheet-note', note));
}

function addWebapp(view) {
  const offline = navigator.onLine === false ? 'This device is offline.' : '';
  add('Webapp', view.down ? 'Not answering' : view.answeredAt ? 'Answering' : 'Unknown', 'webapp',
    view.down ? 'danger' : '', view.down ? offline || 'Everything else is unknown until it answers.' : '');
  add('Last answer', view.answeredAt ? stamp(view.answeredAt) : 'None yet', 'answer');
}

function addHost(host) {
  if (host && host.state === 'ok') add('Session host', 'Answering', 'host');
  else if (host && host.state === 'down') add('Session host', 'Not answering', 'host', 'danger', host.detail);
  else add('Session host', 'Unknown', 'host', '', host && host.detail);
}

function addRestart(restart) {
  const state = restart ? restart.state : 'unknown';
  const value = state === 'none' ? 'None recorded'
    : state === 'unknown' ? 'Unknown' : stamp(restart.at);
  const note = restart ? [restart.cause, (OUTCOMES[restart.outcome] || [''])[0]].filter(Boolean).join(' · ') : '';
  add('Last forced restart', value, 'restart', state === 'recent' ? 'attention' : '', note);
}

function addDoorbell(bell) {
  const state = bell ? bell.state : 'unknown';
  if (state === 'failing') {
    add('Chief doorbell', bell.failed + ' of ' + bell.rings + (bell.rings === 1 ? ' ring failed' : ' rings failed'), 'doorbell', 'attention',
      'In the last hour. The last one failed at ' + stamp(bell.last_failed_at)
        + (bell.last_why ? ': ' + bell.last_why : '') + '.');
  } else if (state === 'ok') {
    add('Chief doorbell', bell.rings ? bell.rings + (bell.rings === 1 ? ' ring' : ' rings') + ', none failed' : 'No rings', 'doorbell', '',
      bell.rings ? 'In the last hour.' : 'Nothing to ring for in the last hour.');
  } else {
    add('Chief doorbell', state === 'off' ? 'Off' : 'Unknown', 'doorbell');
  }
}

export function renderLauncherSheet(view) {
  if (!dialog.open) return;
  const facts = view.facts || {};
  body.replaceChildren();
  addWebapp(view);
  addHost(facts.session_host);
  addRestart(facts.restart);
  addDoorbell(facts.doorbell);
}

export function openLauncherSheet(view) {
  if (!dialog.open) dialog.showModal();
  renderLauncherSheet(view);
}

function close() {
  dialog.close();
}

document.getElementById('launcherSheetClose').addEventListener('click', close);
document.getElementById('launcherSheetDone').addEventListener('click', close);
document.getElementById('launcherSheetDiagnostics').addEventListener('click', function () {
  close();
  openSettingsAt('diagnosticsSheet');
  readDiagnostics();
});
