/* Settings › Security › Voice connector: the master switch, the armed
 * window, one switch and URL per assistant, one switch per app that publishes
 * voice actions, one switch per proactive update kind, the memory
 * (./voice-memory.js), the setup fields and the last 20 calls.
 *
 * GET /api/voice-connector reads the switches from the config, whether the
 * connector is listening from its port, what the tray's supervisor last did
 * with it (so a connector that is on but not listening says why), each assistant's URL from the
 * tunnel config, the armed window's time left and the newest calls from the
 * call log. A switch, Arm and Disarm POST through terminalJsonApi, since
 * publishing the endpoint or letting it type into sessions takes the passkey;
 * the master switch waits for the listener to follow, so its toast says what
 * actually happened. A setup field saves on change, through the same passkey
 * path (POST /api/voice-connector/settings), the Show intermediate steps
 * switch too. Read when Settings opens (for the row's value) and when
 * the sheet opens; nothing polls, so the time left is as of that read.
 */

import { state } from '../state.js';
import { apiFailToast, jsonApi, toast, writeClipboard } from '../api.js';
import { terminalJsonApi, terminalTokenAtHand } from '../shell/webauthn.js';
import { switchEl } from '../_vendored/switch/switch.js';
import { renderSettingsValues } from './settings-sheets.js';
import { refreshVoiceMemory, wireVoiceMemory } from './voice-memory.js';

const SHEET = 'voiceConnectorSheet';
const STATE_WORDS = { on: 'On', off: 'Off', unknown: 'Unknown' };

let busy = false;

function byId(id) { return document.getElementById(id); }

function line(className, text) {
  const el = document.createElement('span');
  el.className = className;
  el.textContent = text;
  return el;
}

// Local time; the date too once it is not today.
function when(iso) {
  const d = new Date(iso);
  if (!iso || isNaN(d)) return '';
  const time = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  return d.toDateString() === new Date().toDateString()
    ? time
    : d.toLocaleDateString([], { day: 'numeric', month: 'short' }) + ' ' + time;
}

// Why a switched-on connector is not listening, from the tray's last word on
// it; with none to go on, the generic line.
const NOT_LISTENING = {
  running: 'Switched on, starting.',
  'waiting-for-port': 'Switched on, waiting for its port to free; it starts once it does.',
  exited: 'Switched on but not running: it exited on its own. Switch it off and on to start it again.',
  'launch-failed': 'Switched on but it failed to launch. Switch it off and on to try again.',
};

function notListening(supervisor) {
  return (supervisor && NOT_LISTENING[supervisor.state]) || 'Switched on, not listening yet.';
}

function renderMaster(s) {
  const chip = byId('voiceConnectorChip');
  if (chip) {
    chip.textContent = STATE_WORDS[s.state] || 'Unknown';
    if (s.state === 'on') chip.dataset.tone = 'attention';
    else if (s.state === 'unknown') chip.dataset.tone = 'danger';
    else delete chip.dataset.tone;
  }
  const detail = byId('voiceConnectorDetail');
  if (detail) {
    detail.textContent = s.problems.length
      ? 'Cannot start: ' + s.problems.join('; ') + '.'
      : (s.enabled && s.state !== 'on' ? notListening(s.supervisor) : '');
  }
  const holder = byId('voiceConnectorMaster');
  if (!holder) return;
  holder.innerHTML = '';
  const sw = switchEl(s.enabled, {
    label: 'Voice connector',
    onToggle: function (next) { send('master', next, 'The voice connector'); },
  });
  sw.dataset.track = 'voice-connector.master';
  holder.appendChild(sw);
}

// An address breaks after a '/' on a narrow screen rather than mid-word.
function urlLine(url) {
  const el = line('muted small tunnel-row-host voice-url', '');
  url.split('/').forEach(function (part, i, parts) {
    el.appendChild(document.createTextNode(part + (i < parts.length - 1 ? '/' : '')));
    if (i < parts.length - 1) el.appendChild(document.createElement('wbr'));
  });
  return el;
}

function vendorRow(v) {
  const li = document.createElement('li');
  li.className = 'tunnel-row';
  li.dataset.vendor = v.id;
  const main = document.createElement('div');
  main.className = 'tunnel-row-main';
  const title = document.createElement('div');
  title.className = 'tunnel-row-title';
  const name = document.createElement('strong');
  name.textContent = v.label;
  title.appendChild(name);
  main.appendChild(title);
  main.appendChild(v.url
    ? urlLine(v.url)
    : line('muted small tunnel-row-host', 'No address: the tunnel has no hostname for the connector.'));
  li.appendChild(main);

  const actions = document.createElement('div');
  actions.className = 'tunnel-row-actions';
  if (v.url) {
    const copy = document.createElement('button');
    copy.type = 'button';
    copy.className = 'icon-button';
    copy.dataset.track = 'voice-connector.copy-url';
    copy.setAttribute('aria-label', 'Copy the ' + v.label + ' address');
    copy.title = 'Copy the ' + v.label + ' address';
    copy.innerHTML = '<svg class="icon" aria-hidden="true" focusable="false"><use href="#i-copy"></use></svg>';
    copy.addEventListener('click', function () { copyUrl(v, copy); });
    actions.appendChild(copy);
  }
  const sw = switchEl(v.on, {
    label: v.label,
    onToggle: function (next) { send(v.id, next, v.label); },
  });
  sw.dataset.track = 'voice-connector.vendor';
  actions.appendChild(sw);
  li.appendChild(actions);
  return li;
}

function domainRow(d) {
  const li = document.createElement('li');
  li.className = 'tunnel-row';
  li.dataset.domain = d.id;
  const main = document.createElement('div');
  main.className = 'tunnel-row-main';
  const title = document.createElement('div');
  title.className = 'tunnel-row-title';
  const name = document.createElement('strong');
  name.textContent = d.id;
  title.appendChild(name);
  main.appendChild(title);
  main.appendChild(line('muted small', d.summary + ' (' + d.app + ')'));
  li.appendChild(main);
  const actions = document.createElement('div');
  actions.className = 'tunnel-row-actions';
  const sw = switchEl(d.on, {
    label: d.id,
    onToggle: function (next) { send('domain:' + d.id, next, d.id); },
  });
  sw.dataset.track = 'voice-connector.domain';
  actions.appendChild(sw);
  li.appendChild(actions);
  return li;
}

function renderDomains(s) {
  const list = byId('voiceConnectorDomains');
  if (!list) return;
  list.innerHTML = '';
  const found = s.domains || [];
  if (!found.length) {
    const empty = document.createElement('li');
    empty.className = 'tunnel-row';
    empty.appendChild(line('muted small', 'No app publishes voice actions yet.'));
    list.appendChild(empty);
    return;
  }
  found.forEach(function (d) { list.appendChild(domainRow(d)); });
}

// One switch per update kind a voice session hears about before it asks.
function renderNotify(s) {
  const list = byId('voiceConnectorNotify');
  if (!list) return;
  list.innerHTML = '';
  (s.notify || []).forEach(function (n) {
    const li = document.createElement('li');
    li.className = 'tunnel-row';
    li.dataset.notify = n.id;
    const main = document.createElement('div');
    main.className = 'tunnel-row-main';
    const title = document.createElement('div');
    title.className = 'tunnel-row-title';
    const name = document.createElement('strong');
    name.textContent = n.label;
    title.appendChild(name);
    main.appendChild(title);
    li.appendChild(main);
    const actions = document.createElement('div');
    actions.className = 'tunnel-row-actions';
    const sw = switchEl(n.on, {
      label: n.label,
      onToggle: function (next) { send('notify:' + n.id, next, n.label); },
    });
    sw.dataset.track = 'voice-connector.notify';
    actions.appendChild(sw);
    li.appendChild(actions);
    list.appendChild(li);
  });
}

// "11 h 40 min", "5 min", "under a minute".
function leftWords(seconds) {
  const minutes = Math.floor(seconds / 60);
  if (minutes < 1) return 'under a minute';
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return [h ? h + ' h' : '', m ? m + ' min' : ''].filter(Boolean).join(' ');
}

function renderArmed(s) {
  const a = s.armed || { armed: false, seconds_left: 0 };
  const chip = byId('voiceConnectorArmChip');
  if (chip) {
    chip.textContent = a.armed ? 'Armed' : 'Not armed';
    if (a.armed) chip.dataset.tone = 'attention';
    else delete chip.dataset.tone;
  }
  const detail = byId('voiceConnectorArmDetail');
  if (detail) {
    detail.textContent = a.armed
      ? leftWords(a.seconds_left) + ' left to act.'
      : 'Reading only. Arm to let it act for 12 hours.';
  }
  const button = byId('voiceConnectorArm');
  if (button) {
    button.textContent = a.armed ? 'Disarm' : 'Arm for 12 hours';
    button.className = a.armed ? 'button-ghost' : 'button-tint';
    button.dataset.armed = a.armed ? 'true' : 'false';
  }
}

function callText(c) {
  const tool = c.action && c.action !== '-' && c.action !== c.tool ? c.tool + ' (' + c.action + ')' : c.tool;
  const parts = [c.vendor, c.tool === '-' ? 'refused request' : tool, c.verdict];
  if (c.session && c.session !== '-') parts.push(c.session);
  // A no-break space keeps the unit on the number's line.
  if (typeof c.duration_ms === 'number') parts.push(Math.round(c.duration_ms) + '\u00a0ms');
  return parts.join(' · ');
}

function renderCalls(s) {
  const list = byId('voiceConnectorCalls');
  const empty = byId('voiceConnectorCallsEmpty');
  if (!list) return;
  list.innerHTML = '';
  const calls = s.calls || [];
  if (empty) {
    empty.textContent = s.calls_readable ? 'No calls yet.' : 'The call log could not be read.';
    empty.hidden = calls.length > 0;
  }
  calls.forEach(function (c) {
    const li = document.createElement('li');
    li.className = 'tunnel-log-row';
    li.appendChild(line('tunnel-log-when muted small', when(c.time)));
    li.appendChild(line('tunnel-log-what small', callText(c)));
    list.appendChild(li);
  });
}

// A field being typed in keeps what is typed; the rest show the saved value.
function renderSetup(s) {
  const values = s.settings || {};
  const limits = s.limits || {};
  document.querySelectorAll('[data-voice-setting]').forEach(function (input) {
    const key = input.dataset.voiceSetting;
    if (limits[key]) {
      input.min = String(limits[key].min);
      input.max = String(limits[key].max);
    }
    if (document.activeElement === input) return;
    const value = values[key];
    input.value = value === null || value === undefined ? '' : String(value);
  });
  renderShowSteps(values.show_steps === true);
  const hint = byId('voiceConnectorCallsHint');
  if (hint && values.log_retention_days) {
    hint.textContent = 'The last 20 calls and refusals. The full text of each call stays in the log on this PC for '
      + values.log_retention_days + ' days.';
  }
}

function renderShowSteps(on) {
  const holder = byId('voiceConnectorShowSteps');
  if (!holder) return;
  holder.innerHTML = '';
  const sw = switchEl(on, {
    label: 'Show intermediate steps',
    onToggle: function (next) { saveValue('show_steps', next, 'Show intermediate steps'); },
  });
  sw.dataset.track = 'voice-connector.show-steps';
  holder.appendChild(sw);
}

function render(s) {
  state.voiceConnector = s;
  renderSettingsValues();
  renderMaster(s);
  renderArmed(s);
  renderSetup(s);
  const vendors = byId('voiceConnectorVendors');
  if (vendors) {
    vendors.innerHTML = '';
    s.vendors.forEach(function (v) { vendors.appendChild(vendorRow(v)); });
  }
  renderDomains(s);
  renderNotify(s);
  renderCalls(s);
  const status = byId('voiceConnectorStatus');
  if (status) {
    status.textContent = '';
    status.hidden = true;
  }
}

export async function fetchVoiceConnector() {
  try {
    // The passkey token rides along when one is held, so the account and
    // audience read back unmasked; with none held the read never prompts.
    render(await (terminalTokenAtHand() ? terminalJsonApi : jsonApi)('/api/voice-connector'));
  } catch (exc) {
    state.voiceConnector = null;
    renderSettingsValues();
    const status = byId('voiceConnectorStatus');
    if (status) {
      status.textContent = 'Could not read the voice connector.';
      status.hidden = false;
    }
    throw exc;
  }
}

async function refreshSheet() {
  try {
    await fetchVoiceConnector();
  } catch (exc) {
    apiFailToast('Voice connector could not be read', exc);
  }
}

async function copyUrl(v, button) {
  try {
    await writeClipboard(v.url, { host: button });
    toast(v.label + ' address copied.', 'good');
  } catch (exc) {
    apiFailToast('Copy failed', exc);
  }
}

function outcomeToast(target, name, on, res) {
  if (target !== 'master') {
    toast(name + (on ? ' switched on.' : ' switched off.'), 'good');
  } else if (res && res.problems && res.problems.length) {
    toast('Switched on, but it cannot start: ' + res.problems.join('; ') + '.', 'error');
  } else if (res && res.confirmed) {
    toast(on ? 'The voice connector is listening.' : 'The voice connector is off.', 'good');
  } else {
    toast('Switched ' + (on ? 'on' : 'off') + ', but the connector has not followed yet: the launcher tray may need a restart.', 'error');
  }
}

async function send(target, on, name) {
  if (busy) return;
  busy = true;
  const status = byId('voiceConnectorStatus');
  if (status) {
    status.textContent = (on ? 'Switching on ' : 'Switching off ') + name + '…';
    status.hidden = false;
  }
  try {
    const res = await terminalJsonApi('/api/voice-connector/switch', {
      method: 'POST', body: { target: target, on: on },
    });
    outcomeToast(target, name, on, res);
  } catch (exc) {
    apiFailToast('Switch failed', exc);
  } finally {
    busy = false;
    await refreshSheet();
  }
}

async function toggleArmed() {
  if (busy) return;
  const button = byId('voiceConnectorArm');
  const arming = !(button && button.dataset.armed === 'true');
  busy = true;
  try {
    await terminalJsonApi(arming ? '/api/voice-connector/arm' : '/api/voice-connector/disarm', { method: 'POST' });
    toast(arming ? 'Armed for 12 hours.' : 'Disarmed: the voice connector can only read.', 'good');
  } catch (exc) {
    apiFailToast(arming ? 'Arm failed' : 'Disarm failed', exc);
  } finally {
    busy = false;
    await refreshSheet();
  }
}

async function saveSetting(input) {
  const key = input.dataset.voiceSetting;
  const label = input.closest('label') ? input.closest('label').querySelector('span').textContent : key;
  let value = input.value.trim();
  if (input.type === 'number') {
    value = Number(value);
    if (!Number.isInteger(value)) {
      toast(label + ' must be a whole number.', 'error');
      await refreshSheet();
      return;
    }
  }
  await saveValue(key, value, label);
}

async function saveValue(key, value, label) {
  try {
    const res = await terminalJsonApi('/api/voice-connector/settings', {
      method: 'POST', body: { key: key, value: value },
    });
    if (res && res.problems && res.problems.length) {
      toast(label + ' saved, but the connector cannot start: ' + res.problems.join('; ') + '.', 'error');
    } else {
      toast(label + ' saved.', 'good');
    }
  } catch (exc) {
    apiFailToast(label + ' was not saved', exc);
  } finally {
    await refreshSheet();
  }
}

export function wireVoiceConnector() {
  if (!byId(SHEET)) return;
  const arm = byId('voiceConnectorArm');
  if (arm) arm.addEventListener('click', toggleArmed);
  document.querySelectorAll('[data-voice-setting]').forEach(function (input) {
    input.addEventListener('change', function () { saveSetting(input); });
  });
  document.querySelectorAll('[data-sheet="' + SHEET + '"]').forEach(function (btn) {
    btn.addEventListener('click', refreshSheet);
    btn.addEventListener('click', refreshVoiceMemory);
  });
  wireVoiceMemory();
  document.addEventListener('launcher:tab', function (e) {
    if (e.detail && e.detail.tab === 'settings') fetchVoiceConnector().catch(function () {});
  });
}
