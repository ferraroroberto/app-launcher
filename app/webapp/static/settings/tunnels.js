/* Settings › Security › Tunnels: each fleet tunnel's live state and switch.
 *
 * GET /api/security/tunnels reads every tunnel's state from the process
 * list (on, off, or unknown when that list could not be read), so a switch
 * never claims a position it cannot back. Switching on first asks when it
 * switches itself off (default 2 h); switching off goes straight through.
 * Both POST through terminalJsonApi, since opening a public endpoint takes
 * the passkey, and the server waits for the tunnel's process to follow
 * before it answers, so the result toast says what actually happened.
 * Loaded when Settings opens (for the row's count) and each time the sheet
 * opens; nothing polls.
 */

import { state } from '../state.js';
import { apiFailToast, jsonApi, toast } from '../api.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { switchEl } from '../_vendored/controls/switch/switch.js';
import { renderSettingsValues, showPath } from './settings-sheets.js';

const LIST_SHEET = 'tunnelsSheet';
const ON_SHEET = 'tunnelOnSheet';
const LOG_SHEET = 'tunnelLogSheet';
const EVENT_WORDS = { on: 'switched on', off: 'switched off', expired: 'auto-off' };

let pending = null;   // the tunnel the Switch on sheet is for
let busy = false;

function byId(id) { return document.getElementById(id); }

// Local time; the date too once it is not today.
function when(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d)) return '';
  const time = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  return d.toDateString() === new Date().toDateString()
    ? time
    : d.toLocaleDateString([], { day: 'numeric', month: 'short' }) + ' ' + time;
}

function chipFor(t) {
  const chip = document.createElement('span');
  chip.className = 'chip';
  if (t.state === 'on') {
    chip.textContent = t.always_on ? 'Always on' : 'On';
    if (!t.always_on) chip.dataset.tone = 'attention';
  } else if (t.state === 'off') {
    chip.textContent = 'Off';
  } else {
    chip.textContent = 'Unknown';
    chip.dataset.tone = 'danger';
  }
  return chip;
}

function detailFor(t) {
  const parts = [];
  if (t.state === 'on' && t.until) parts.push('switches off at ' + when(t.until));
  if (t.since) parts.push((t.state === 'on' ? 'up since ' : 'off since ') + when(t.since));
  if (t.by) parts.push('by ' + t.by);
  if (t.state !== 'on' && t.switched_on) parts.push('switched on, not running yet');
  return parts.join(' · ');
}

function line(className, text) {
  const el = document.createElement('span');
  el.className = className;
  el.textContent = text;
  return el;
}

function tunnelRow(t) {
  const li = document.createElement('li');
  li.className = 'tunnel-row';
  li.dataset.tunnel = t.id;
  const main = document.createElement('div');
  main.className = 'tunnel-row-main';
  const title = document.createElement('div');
  title.className = 'tunnel-row-title';
  const name = document.createElement('strong');
  name.textContent = t.name;
  title.appendChild(name);
  title.appendChild(chipFor(t));
  main.appendChild(title);
  if (t.hostname) main.appendChild(line('muted small tunnel-row-host', t.hostname));
  const detail = detailFor(t);
  if (detail) main.appendChild(line('muted small', detail));
  li.appendChild(main);

  const actions = document.createElement('div');
  actions.className = 'tunnel-row-actions';
  const logBtn = document.createElement('button');
  logBtn.type = 'button';
  logBtn.className = 'button-ghost';
  logBtn.dataset.track = 'tunnels.cloudflared-log';
  logBtn.textContent = 'Log';
  logBtn.setAttribute('aria-label', 'cloudflared log for ' + t.name);
  logBtn.addEventListener('click', function () { openCloudflaredLog(t); });
  actions.appendChild(logBtn);
  if (!t.always_on) {
    const sw = switchEl(t.state === 'on', {
      label: 'Tunnel ' + t.name,
      onToggle: function (next) {
        if (next) openSwitchOn(t);
        else switchOff(t);
      },
    });
    sw.dataset.track = 'tunnels.switch';
    if (t.state === 'unknown') sw.setAttribute('aria-checked', 'mixed');
    actions.appendChild(sw);
  }
  li.appendChild(actions);
  return li;
}

function renderTunnels(body) {
  const list = byId('tunnelsList');
  const status = byId('tunnelsStatus');
  const tunnels = (body && body.tunnels) || [];
  state.tunnelsOn = tunnels.filter(function (t) { return !t.always_on && t.state === 'on'; }).length;
  state.tunnelsKnown = body && body.process_list === 'ok';
  renderSettingsValues();
  if (!list || !status) return;
  list.innerHTML = '';
  tunnels.forEach(function (t) { list.appendChild(tunnelRow(t)); });
  if (!tunnels.length) {
    status.textContent = 'No app on this PC has a Cloudflare tunnel.';
  } else if (body.process_list !== 'ok') {
    status.textContent = 'The process list could not be read in full, so a tunnel not found shows as Unknown.';
  } else {
    status.textContent = '';
  }
  status.hidden = !status.textContent;
}

function renderLog(body) {
  const list = byId('tunnelsLog');
  const empty = byId('tunnelsLogEmpty');
  if (!list) return;
  const rows = (body && body.events) || [];
  list.innerHTML = '';
  if (empty) empty.hidden = rows.length > 0;
  rows.slice(0, 50).forEach(function (e) {
    const li = document.createElement('li');
    li.className = 'tunnel-log-row';
    li.appendChild(line('tunnel-log-when muted small', when(e.at)));
    const what = (e.tunnel || '?') + ' ' + (EVENT_WORDS[e.event] || e.event) +
      (e.until ? ' until ' + when(e.until) : '') + (e.actor ? ' · ' + e.actor : '');
    li.appendChild(line('tunnel-log-what small', what));
    list.appendChild(li);
  });
}

export async function fetchTunnels() {
  try {
    renderTunnels(await jsonApi('/api/security/tunnels'));
  } catch (exc) {
    const status = byId('tunnelsStatus');
    if (status) {
      status.textContent = 'Could not read the tunnels.';
      status.hidden = false;
    }
    state.tunnelsOn = null;
    renderSettingsValues();
    throw exc;
  }
}

async function fetchLog() {
  renderLog(await jsonApi('/api/security/tunnels/log'));
}

async function refreshSheet() {
  try {
    await Promise.all([fetchTunnels(), fetchLog()]);
  } catch (exc) {
    apiFailToast('Tunnels could not be read', exc);
  }
}

function selectedMinutes() {
  const on = document.querySelector('#tunnelOnMinutes .segmented-item[aria-pressed="true"]');
  return on ? Number(on.dataset.minutes) : 120;
}

function openSwitchOn(t) {
  pending = t;
  const lead = byId('tunnelOnLead');
  if (lead) {
    lead.textContent = 'Opens ' + t.name + (t.hostname ? ' (' + t.hostname + ')' : '') +
      ' to the internet. Pick when it switches itself off.';
  }
  document.querySelectorAll('#tunnelOnMinutes .segmented-item').forEach(function (b) {
    b.setAttribute('aria-pressed', b.dataset.minutes === '120' ? 'true' : 'false');
  });
  // The row's switch stays off: it moves only once the server confirms.
  showPath([LIST_SHEET, ON_SHEET]);
}

function outcomeToast(t, on, res) {
  if (res && res.confirmed) {
    toast(on ? t.name + ' tunnel is on until ' + when(res.until) + '.' : t.name + ' tunnel is off.', 'good');
  } else {
    const seen = res ? res.state : 'unknown';
    toast(t.name + ' was switched ' + (on ? 'on' : 'off') + ', but its tunnel reads ' + seen +
      ': its app may not be running.', 'error');
  }
}

async function send(t, on, minutes) {
  if (busy) return;
  busy = true;
  const status = byId('tunnelsStatus');
  if (status) {
    status.textContent = (on ? 'Switching on ' : 'Switching off ') + t.name + '…';
    status.hidden = false;
  }
  try {
    const body = on ? { on: true, minutes: minutes } : { on: false };
    const res = await terminalJsonApi('/api/security/tunnels/' + encodeURIComponent(t.id), {
      method: 'POST', body: body,
    });
    outcomeToast(t, on, res);
  } catch (exc) {
    apiFailToast('Switch failed', exc);
  } finally {
    busy = false;
    await refreshSheet();
  }
}

async function confirmSwitchOn() {
  const t = pending;
  if (!t) return;
  pending = null;
  showPath([LIST_SHEET]);
  await send(t, true, selectedMinutes());
}

function switchOff(t) {
  send(t, false);
}

async function openCloudflaredLog(t) {
  const lead = byId('tunnelLogLead');
  const text = byId('tunnelLogText');
  if (lead) lead.textContent = t.name + ': the last lines cloudflared wrote.';
  if (text) text.textContent = 'Loading…';
  showPath([LIST_SHEET, LOG_SHEET]);
  try {
    const body = await jsonApi('/api/security/tunnels/' + encodeURIComponent(t.id) + '/cloudflared-log');
    if (!text) return;
    text.textContent = body.found
      ? ((body.lines || []).join('\n') || '(empty)')
      : 'No cloudflared log yet: it starts the first time this tunnel is switched on.';
  } catch (exc) {
    if (text) text.textContent = 'Could not read the log.';
    apiFailToast('Log failed', exc);
  }
}

export function wireTunnels() {
  if (!byId(LIST_SHEET)) return;
  document.querySelectorAll('[data-sheet="' + LIST_SHEET + '"]').forEach(function (btn) {
    btn.addEventListener('click', refreshSheet);
  });
  document.querySelectorAll('#tunnelOnMinutes .segmented-item').forEach(function (b) {
    b.addEventListener('click', function () {
      document.querySelectorAll('#tunnelOnMinutes .segmented-item').forEach(function (o) {
        o.setAttribute('aria-pressed', o === b ? 'true' : 'false');
      });
    });
  });
  const confirm = byId('tunnelOnConfirm');
  if (confirm) confirm.addEventListener('click', confirmSwitchOn);
  document.addEventListener('launcher:tab', function (e) {
    if (e.detail && e.detail.tab === 'settings') fetchTunnels().catch(function () {});
  });
}
