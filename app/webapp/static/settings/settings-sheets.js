/* Settings as inset groups.
 *
 * The Settings pane is a stack of rows: a lead icon, a label, the current
 * value in muted text and a chevron. Each row opens a sheet, a <dialog> on
 * the vendored modal shell with a header back + ✕ and one full-width Done
 * Text size and Start at log on stay inline on their rows.
 *
 * This module owns three things:
 * - the sheets' navigation: Launch defaults opens one agent's sheet on top
 *   of itself, so the open sheets are a stack. Back pops one level, ✕ and
 *   Done close them all, Escape goes back. Only the top sheet is shown;
 *   its parent reopens on Back.
 * - the rows' values, recomputed from state whenever the data behind them
 *   lands (config, passkeys, Telegram, tokens, screen time) and whenever a
 *   sheet closes.
 * - the fields that used to wait for a Save button: every one saves as it
 *   changes (a text or number field on blur), with a toast, and an inline
 *   error under the field when it is out of range or the server refuses it.
 *
 * The sheets' other controls keep their own modules: claude-options.js and
 * apps-coding.js (Launch defaults), telegram-setup.js / skill-repo.js
 * (Telegram), context-filter.js, tokens.js and webauthn.js (Passkeys).
 */

import { els, state } from '../state.js';
import { apiFailToast, jsonApi, toast } from '../api.js';
import { revealInCard } from '../widgets/dom-utils.js';
import { wireModelCombo } from '../shared/model-combo.js';
import { fetchConfig, patchConfig, USAGE_PROVIDER_LABELS, wireConfigSwitch } from './claude-options.js';
import { refreshChiefExplainer } from './chief-explainer.js';
import { wireDictationAutoStop } from './dictation-autostop.js';
import { wirePhotoCompression } from './photo-compression.js';
import { wireHubUrl } from './hub-url.js';
import { wireMirrorBrowser } from './mirror-browser.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { setSwitch } from '../_vendored/controls/switch/switch.js';
import { fetchApps } from '../apps/apps.js';
import { fetchSkills } from '../skill-repo/skill-repo.js';
import { profileNeedsSetup } from './telegram-setup.js';
import { formatMinutes } from '../screen/screen-time.js';
import { plural } from '../shared/format.js';
import { ACTION_ROW_MENU } from '../widgets/action-rows.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { renderSkillSources, wireSkillSources } from './skill-sources-settings.js';
import { renderGateHosts, wireGateHosts } from './gate-hosts-settings.js';

// ------------------------------------------------------------ navigation
// The open sheets, the shown one last.
const stack = [];

function sheet(id) {
  return document.getElementById(id);
}

function closeTop() {
  const top = sheet(stack[stack.length - 1]);
  if (top && top.open) top.close();
}

// Show the sheet path `ids` (a top-level sheet, or Launch defaults then the
// agent sheet): the current top closes and the path's last sheet opens.
export function showPath(ids) {
  const target = ids[ids.length - 1];
  if (stack[stack.length - 1] !== target) closeTop();
  stack.splice(0, stack.length, ...ids);
  const d = sheet(target);
  if (d && !d.open) d.showModal();
  if (target === 'chiefSheet') refreshChiefExplainer();
}

// A sheet with steps of its own (the document reader's followed links) takes
// them first: `step` returns false once it has none left.
const innerBack = new Map();
export function setInnerBack(id, step) {
  innerBack.set(id, step);
}

function back() {
  const step = innerBack.get(stack[stack.length - 1]);
  if (step && step()) return;
  closeTop();
  stack.pop();
  const parent = sheet(stack[stack.length - 1]);
  if (parent) {
    parent.showModal();
  } else {
    renderSettingsValues();
  }
}

function closeSheets() {
  closeTop();
  stack.length = 0;
  renderSettingsValues();
}

// Launch defaults' per-agent rows share one sheet: only the chosen agent's
// group shows, under that agent's name.
function selectAgent(agentId) {
  document.querySelectorAll('#agentSheet [data-agent-group]').forEach(function (group) {
    group.hidden = group.dataset.agentGroup !== agentId;
  });
  const label = document.querySelector('[data-agent-label="' + agentId + '"]');
  const title = document.getElementById('agentSheetTitle');
  if (title) title.textContent = label ? label.textContent : agentId;
}

function openAgentSheet(agentId) {
  selectAgent(agentId);
  showPath(['launchDefaultsSheet', 'agentSheet']);
}

// Land on one Settings field or sheet (via tabs.js's
// openSettingsAt): open the sheet that holds it, then scroll to and focus
// the field. A sheet id opens just that sheet.
export function revealSettingsField(el) {
  if (!el) return;
  const host = el.matches('dialog.settings-sheet') ? el : el.closest('dialog.settings-sheet');
  if (!host) {
    revealInCard(el);
    return;
  }
  const group = el.closest('[data-agent-group]');
  if (host.id === 'agentSheet' && group) {
    openAgentSheet(group.dataset.agentGroup);
  } else {
    showPath([host.id]);
  }
  if (el !== host) revealInCard(el);
}

// ----------------------------------------------------------------- values
function capitalise(text) {
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : '';
}

function effortWord(effort) {
  if (!effort || effort === 'off') return '';
  return effort === 'xhigh' ? 'extra high' : effort;
}

function permissionWord(mode) {
  return mode === 'skip' ? 'skip' : 'auto';
}

// A catalog entry is a bare id or {value, label}; show its label.
function modelLabel(models, value) {
  const hit = (models || []).find(function (m) {
    return (typeof m === 'string' ? m : m.value) === value;
  });
  if (hit && typeof hit === 'object') return hit.label || hit.value;
  return capitalise(value || '');
}

function joined(parts) {
  return parts.filter(Boolean).join(' · ');
}

// One line per agent row ("Sonnet · high · auto"), the model first so
// Launch defaults' own value can reuse it.
const AGENT_MODEL = {
  claude: function (c) { return capitalise(c.model); },
  codex: function (c) { return modelLabel(c.models_available, c.model); },
  pi: function (c) { return modelLabel(c.models_available, c.model); },
};
const AGENT_SUMMARY = {
  claude: function (c) {
    return joined([AGENT_MODEL.claude(c), effortWord(c.effort), permissionWord(c.permission_mode)]);
  },
  codex: function (c) {
    return joined([AGENT_MODEL.codex(c), effortWord(c.effort), permissionWord(c.permission_mode)]);
  },
  antigravity: function (c) {
    return joined([c.skip_permissions ? 'skip prompts' : 'asks', c.sandbox ? 'sandbox' : '']);
  },
  copilot: function (c) { return c.skip_permissions ? 'skip prompts' : 'asks'; },
  pi: function (c) {
    return joined([AGENT_MODEL.pi(c), effortWord(c.effort), c.trust_mode === 'trust' ? 'trust' : 'ask']);
  },
  grok: function (c) {
    return joined([effortWord(c.effort), permissionWord(c.permission_mode)]);
  },
};

// `tone` (optional) colours an exception, e.g. 'attention'; a plain value
// clears it. The row ellipsizes a long value, so the title carries it whole.
function setValue(key, text, tone) {
  document.querySelectorAll('[data-settings-value="' + key + '"]').forEach(function (el) {
    el.textContent = text;
    el.title = text;
    if (tone) el.dataset.tone = tone;
    else delete el.dataset.tone;
  });
}

function launchValue(cfg) {
  const fav = String(cfg.coding_favorite_agent || 'claude');
  const label = document.querySelector('[data-agent-label="' + fav + '"]');
  const model = AGENT_MODEL[fav] && cfg[fav] ? AGENT_MODEL[fav](cfg[fav]) : '';
  return joined([label ? label.textContent : fav, model]);
}

// "3 profiles", or "1 needs setup" in attention while one does: a
// healthy state is a plain count, never a "ready" word.
function renderTelegramValue() {
  const ch = state.lifeOsChannels;
  if (!ch || (!ch.setup && !(ch.profiles || []).length)) {
    setValue('telegram', '');
    return;
  }
  const profiles = ch.profiles || [];
  if (!profiles.length) {
    setValue('telegram', 'Not set up');
    return;
  }
  const needs = profiles.filter(profileNeedsSetup).length;
  if (needs) setValue('telegram', needs + ' needs setup', 'attention');
  else setValue('telegram', plural(profiles.length, 'profile', 'profiles'));
}

function passkeysValue() {
  const w = state.webauthn || {};
  if (!w.configured) return 'Off';
  const n = (w.devices || []).length;
  return n ? plural(n, 'device', 'devices') : 'None';
}

function tokensValue() {
  const n = state.apiTokenCount;
  if (n == null) return '';
  return n ? plural(n, 'token', 'tokens') : 'None';
}

// The tunnels' count comes from settings/tunnels.js's read of the process
// list: a non-always-on tunnel that is up is worth a glance.
function renderTunnelsValue() {
  const n = state.tunnelsOn;
  if (n == null) setValue('tunnels', '');
  else if (n) setValue('tunnels', n + ' on', 'attention');
  else setValue('tunnels', state.tunnelsKnown ? 'All off' : 'Unknown');
}

// Why a switched-on connector is not listening, in a row value's few words,
// from the tray supervisor's last state; the sheet's detail line says more.
const VOICE_NOT_LISTENING = {
  running: 'Starting',
  'waiting-for-port': 'Waiting for port',
  exited: 'Stopped',
  'launch-failed': 'Failed to start',
};

// The voice connector's value comes from settings/voice-connector.js's read:
// listening is worth a glance; unknown when the read failed.
function renderVoiceConnectorValue() {
  const s = state.voiceConnector;
  if (s === undefined) setValue('voice-connector', '');
  else if (s === null) setValue('voice-connector', 'Unknown');
  else if (s.state === 'on') setValue('voice-connector', 'On', 'attention');
  else if (!s.enabled) setValue('voice-connector', 'Off');
  else setValue('voice-connector', (s.supervisor && VOICE_NOT_LISTENING[s.supervisor.state]) || 'Not listening');
}

// The context filter's sheet is context-filter.js's: read the mode it shows.
function contextFilterValue() {
  const active = document.querySelector('#contextFilterMode .segmented-item[aria-pressed="true"]');
  return active ? active.textContent : '';
}

export function renderSettingsValues() {
  const cfg = state.config;
  setValue('screen-time', state.screenTimeToday == null ? '' : formatMinutes(state.screenTimeToday));
  renderTelegramValue();
  setValue('context-filter', contextFilterValue());
  setValue('tokens', tokensValue());
  setValue('passkeys', passkeysValue());
  renderTunnelsValue();
  renderVoiceConnectorValue();
  if (!cfg) return;
  const providers = Array.isArray(cfg.usage_providers) ? cfg.usage_providers : [];
  setValue('usage', providers.length
    ? joined(providers.map(function (p) { return USAGE_PROVIDER_LABELS[p] || p; }))
    : 'None');
  setValue('launch', launchValue(cfg));
  const calendars = (cfg.life_os_calendar_write_ids || []).length;
  setValue('skill-repo-calendars', calendars ? plural(calendars, 'calendar', 'calendars') : 'None');
  Object.keys(AGENT_SUMMARY).forEach(function (id) {
    setValue('agent-' + id, cfg[id] ? AGENT_SUMMARY[id](cfg[id]) : '');
  });
  // 0 is a real cap, so only a missing value leaves the count out.
  const cap = cfg.chief_worker_cap;
  setValue('chief', joined([capitalise(cfg.chief_model), cap != null ? plural(cap, 'worker', 'workers') : '']));
  const folders = [cfg.projects_dir, cfg.apps_scan_root, cfg.life_os_dir, cfg.fleet_config_dir]
    .filter(function (v) { return v && String(v).trim(); }).length;
  setValue('folders', folders + ' set');
  renderOutboxRoots(cfg.outbox_scratch_roots || []);
  const anywhere = openAnywhereSwitch();
  if (anywhere) setSwitch(anywhere, !!cfg.outbox_allow_any_local_path);
  renderSkillSources();
  setValue('pc-load', cfg.process_auto_restart
    ? 'Night restart ' + cfg.process_auto_restart_start + '–' + cfg.process_auto_restart_end
    : 'Manual');
  setValue('terminal', joined([
    cfg.terminal_history_lines ? cfg.terminal_history_lines + ' lines' : '',
    cfg.large_upload_max_mb ? cfg.large_upload_max_mb + ' MB' : '',
  ]));
  renderChiefFields(cfg);
}

// --------------------------------------------------------- saving fields
// An inline error line under a field: created on first use, after the
// field's help line, and named by the field's aria-describedby.
function setFieldError(input, message) {
  const id = input.id + 'Error';
  let err = document.getElementById(id);
  if (!err && message) {
    err = document.createElement('p');
    err.id = id;
    err.className = 'field-error';
    err.setAttribute('role', 'alert');
    const helpId = (input.getAttribute('aria-describedby') || '').split(' ')[0];
    const anchor = document.getElementById(helpId) || input.closest('label') || input;
    anchor.after(err);
    input.setAttribute('aria-describedby',
      ((input.getAttribute('aria-describedby') || '') + ' ' + id).trim());
  }
  if (err) {
    err.textContent = message || '';
    err.hidden = !message;
  }
  if (message) {
    input.setAttribute('aria-invalid', 'true');
  } else {
    input.removeAttribute('aria-invalid');
  }
}

// A whole number inside the field's own min/max (the server enforces the
// same range); null after saying what is wrong.
function wholeNumberIn(input, name) {
  const min = Number(input.min);
  const max = Number(input.max);
  const value = Number(input.value);
  if (input.value.trim() === '' || !Number.isInteger(value) || value < min || value > max) {
    const message = name + ' must be a whole number between ' + min + ' and ' + max + '.';
    setFieldError(input, message);
    toast(message, 'error');
    return null;
  }
  return value;
}

async function saveConfigField(input, patch, message, after) {
  setFieldError(input, '');
  if (!(await patchConfig(patch))) {
    // patchConfig already toasted the server's reason.
    setFieldError(input, 'Not saved. Check the value and try again.');
    return;
  }
  toast(message, 'good');
  if (after) await after().catch(function () {});
}

// ---------------------------------------------------- chat file folders
// The folders an agent may send Chat files from, one row each. Every
// add or remove posts the whole new list and the rows are redrawn from the
// server's answer (fetchConfig), so a refused entry never lingers on screen.
// The last row cannot be removed: an empty list would read as unset on the
// server and bring the default back, a state this editor must not offer.
// Remove sits in the row's menu, never as a visible control on the row.
const outboxMenu = createRowMenu({ className: 'project-menu', placement: ACTION_ROW_MENU });

function renderOutboxRoots(roots) {
  const list = els.outboxRootsList;
  if (!list) return;
  list.textContent = '';
  roots.forEach(function (root) {
    const li = document.createElement('li');
    const path = document.createElement('span');
    path.className = 'outbox-root-path';
    path.textContent = root;
    const kebab = document.createElement('button');
    kebab.dataset.track = 'folders.outbox-menu';
    kebab.type = 'button';
    kebab.className = 'icon-button action-row-kebab';
    kebab.title = 'Folder actions';
    kebab.setAttribute('aria-label', 'Folder actions');
    kebab.innerHTML = icon('ellipsis-vertical');
    outboxMenu.attach(root, kebab, [{
      dataset: { item: 'outbox-remove-item' }, glyph: 'trash-2', danger: true,
      label: 'Remove', ariaLabel: 'Remove ' + root,
      disabled: roots.length < 2,
      hint: roots.length < 2 ? 'Keep at least one folder' : '',
      onTap: function () {
        saveOutboxRoots(roots.filter(function (r) { return r !== root; }), 'Chat file folder removed.');
      },
    }]).dataset.surface = 'settings.outbox-menu';
    li.append(path, kebab);
    list.appendChild(li);
  });
  outboxMenu.endRender();
}

async function saveOutboxRoots(roots, message) {
  const input = els.outboxRootInput;
  setFieldError(input, '');
  try {
    await jsonApi('/api/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ outbox_scratch_roots: roots }),
    });
  } catch (exc) {
    // The server words each refusal (network path, drive root, missing,
    // duplicate...): show it under the field as well as in the toast.
    setFieldError(input, (exc && exc.message) || 'Not saved. Check the folder and try again.');
    apiFailToast('Folder not saved', exc);
    return;
  }
  input.value = '';
  await fetchConfig().catch(function () {});
  toast(message, 'good');
}

// The "open files anywhere" switch, built on first use rather than in the
// sheet's markup: that markup is part of the first paint, which has no bytes to
// spare, and this module loads only when a sheet opens.
let openAnywhereToggle = null;

function openAnywhereSwitch() {
  const anchor = document.getElementById('outboxRootsHelp');
  if (openAnywhereToggle || !anchor) return openAnywhereToggle;
  const row = document.createElement('div');
  row.className = 'toggles';
  row.innerHTML = '<span class="switch-row"><span>Open files anywhere on this computer</span>'
    + '<button data-track="folders.open-anywhere" type="button" id="openAnywhereToggle" class="toggle"'
    + ' role="switch" aria-checked="false" aria-label="Open files anywhere on this computer"'
    + ' aria-describedby="openAnywhereHelp"><span class="knob"></span>'
    + '<span class="toggle-label">OFF</span></button></span>';
  const help = document.createElement('p');
  help.id = 'openAnywhereHelp';
  help.className = 'field-help';
  help.textContent = 'On, a session’s files open from any folder on this PC’s own drives. Never opened: '
    + '.env files, SSH and cloud credentials, browser profiles, password and key stores, this app’s own '
    + 'secrets, and network paths.';
  anchor.after(row, help);
  openAnywhereToggle = row.querySelector('button');
  wireConfigSwitch(openAnywhereToggle, 'outbox_allow_any_local_path', { label: 'Open files anywhere' });
  return openAnywhereToggle;
}

function wireOutboxRoots() {
  const input = els.outboxRootInput;
  const add = els.outboxRootAdd;
  if (!input || !add) return;
  function submit() {
    const value = input.value.trim();
    if (!value) {
      setFieldError(input, 'Enter a folder path.');
      return;
    }
    const current = (state.config && state.config.outbox_scratch_roots) || [];
    saveOutboxRoots(current.concat(value), 'Chat file folder added.');
  }
  add.addEventListener('click', submit);
  input.addEventListener('keydown', function (e) {
    if (e.key === 'Enter') { e.preventDefault(); submit(); }
  });
}

// [field id, config key, name for the toast, refresh after a save]
const TEXT_FIELDS = [
  ['projectsDir', 'projects_dir', 'Projects folder', function () { return fetchApps(); }],
  ['appsScanRoot', 'apps_scan_root', 'Apps folder', null],
  ['lifeOsDir', 'life_os_dir', 'Life OS folder', function () { return fetchSkills(); }],
  ['fleetConfigDir', 'fleet_config_dir', 'fleet-config folder', null],
];
// Settings › Chief › Timings: input id, config key, label. The ranges live on
// the inputs and in src/webapp_settings/chief_timings.py, which refuses the rest.
export const CHIEF_TIMING_FIELDS = [
  ['chiefReringSeconds', 'chief_rering_seconds', 'Re-ring after'],
  ['chiefReofferMinutes', 'chief_reoffer_minutes', 'Re-offer mail after'],
  ['chiefHoldMinutes', 'chief_hold_minutes', 'Hold turn end'],
  ['chiefStallMinutes', 'chief_stall_minutes', 'Stall watchdog'],
];
// Settings › Chief › Admission: fleet-config's admission rule reads these keys
// from GET /api/board/chief/settings; ranges in src/webapp_settings/chief_admission.py.
export const CHIEF_ADMISSION_FIELDS = [
  ['admissionHeavyMax', 'admission_heavy_max', 'Heavy lanes max'],
  ['admissionCpuMaxPct', 'admission_cpu_max_pct', 'CPU busy above'],
  ['admissionFreeMemMinGb', 'admission_free_mem_min_gb', 'Free memory needed'],
];
const NUMBER_FIELDS = [
  ['terminalHistoryLines', 'terminal_history_lines', 'Terminal history'],
  ['largeUploadMaxMb', 'large_upload_max_mb', 'Large file limit'],
  ['chiefFallbackMinutes', 'chief_fallback_minutes', 'Fallback check'],
  ...CHIEF_TIMING_FIELDS,
  ...CHIEF_ADMISSION_FIELDS,
];

// `change` fires once an edited field loses focus (or on Enter), never per
// keystroke, so a half-typed path is never saved.
function wireFields() {
  TEXT_FIELDS.forEach(function (f) {
    const input = document.getElementById(f[0]);
    if (!input) return;
    input.addEventListener('change', function () {
      saveConfigField(input, { [f[1]]: input.value.trim() }, f[2] + ' saved.', f[3]);
    });
  });
  if (els.projectsIgnore) {
    els.projectsIgnore.addEventListener('change', function () {
      const ignore = els.projectsIgnore.value
        .split('\n')
        .map(function (s) { return s.trim(); })
        .filter(Boolean);
      saveConfigField(els.projectsIgnore, { projects_ignore: ignore }, 'Hidden projects saved.',
        function () { return fetchApps(); });
    });
  }
  NUMBER_FIELDS.forEach(function (f) {
    const input = document.getElementById(f[0]);
    if (!input) return;
    input.addEventListener('change', function () {
      const value = wholeNumberIn(input, f[2]);
      if (value === null) return;
      saveConfigField(input, { [f[1]]: value }, f[2] + ' saved.');
    });
  });
  wireOutboxRoots();
  wireSkillSources();
  wireAutoRestart();
  wireConfigSwitch(els.preventLockToggle, 'prevent_lock', { label: 'Prevent lock' });
  wireConfigSwitch(els.emailEnabledToggle, 'email_enabled', {
    label: 'Email through folder-explorer',
    // The hint reads folder-explorer's state again for the new position.
    after: function () { fetchConfig().catch(function () {}); },
  });
}

// The night auto-restart: a switch and its window. A time input only fires
// `change` with a complete value, and the server refuses an equal pair.
const AUTO_RESTART_TIMES = [
  ['processAutoRestartStart', 'process_auto_restart_start', 'Restart window start'],
  ['processAutoRestartEnd', 'process_auto_restart_end', 'Restart window end'],
];
function wireAutoRestart() {
  wireConfigSwitch(els.processAutoRestartToggle, 'process_auto_restart', { label: 'Night restart' });
  AUTO_RESTART_TIMES.forEach(function (f) {
    const input = els[f[0]];
    if (!input) return;
    input.addEventListener('change', function () {
      if (!input.value) return;
      saveConfigField(input, { [f[1]]: input.value }, f[2] + ' saved.');
    });
  });
}

// ------------------------------------------------------------------ chief
// Model and worker cap are the chief's own settings (PUT
// /api/board/chief/settings, passkey-gated: they steer it); auto-compact is
// a config field the chief reads. GET /api/config carries all four,
// so the row's value needs no passkey.
let chiefModelCombo = null;
const CHIEF_MODELS = [
  { value: 'sonnet', label: 'Sonnet' },
  { value: 'opus', label: 'Opus' },
  { value: 'fable', label: 'Fable' },
];

function renderChiefFields(cfg) {
  if (chiefModelCombo && cfg.chief_model) chiefModelCombo.setValue(cfg.chief_model);
  // On = the cap counts only the chief's own sessions; a missing value is that.
  if (els.chiefWorkerCapScopeToggle) {
    setSwitch(els.chiefWorkerCapScopeToggle, cfg.chief_worker_cap_scope !== 'all');
  }
  if (els.gateRemoteModeSelect) els.gateRemoteModeSelect.value = cfg.gate_remote_mode || 'off';
  const gates = els.gateMaxLocal;
  if (gates && gates !== document.activeElement && cfg.gate_max_local != null) {
    gates.value = String(cfg.gate_max_local);
  }
  renderGateHosts();
  const cap = els.chiefWorkerCap;
  if (!cap) return;
  if (cfg.chief_worker_cap_min != null) cap.min = cfg.chief_worker_cap_min;
  if (cfg.chief_worker_cap_max != null) cap.max = cfg.chief_worker_cap_max;
  if (els.chiefWorkerCapHelp && cfg.chief_worker_cap_min != null && cfg.chief_worker_cap_max != null) {
    els.chiefWorkerCapHelp.textContent = 'The only limit on how many workers the chief runs at once, from '
      + cfg.chief_worker_cap_min + ' to ' + cfg.chief_worker_cap_max
      + '. 0: the chief starts no lanes on its own.';
  }
  if (cap !== document.activeElement && cfg.chief_worker_cap != null) {
    cap.value = String(cfg.chief_worker_cap);
  }
}

async function putChiefSettings(patch, message, input) {
  try {
    await terminalJsonApi('/api/board/chief/settings', { method: 'PUT', body: patch });
  } catch (exc) {
    if (input) setFieldError(input, 'Not saved. Check the value and try again.');
    apiFailToast('Chief settings save failed', exc);
    // Put the controls back on what is stored.
    await fetchConfig().catch(function () {});
    return;
  }
  if (input) setFieldError(input, '');
  await fetchConfig().catch(function () {});
  toast(message, 'good');
}

// Gate routing is saved like the model and cap: PUT, passkey-gated.
function wireChiefGates() {
  const mode = els.gateRemoteModeSelect;
  if (mode) {
    mode.addEventListener('change', function () {
      putChiefSettings({ gate_remote_mode: mode.value }, 'Gate routing saved.', mode);
    });
  }
  const max = els.gateMaxLocal;
  if (max) {
    max.addEventListener('change', function () {
      const value = wholeNumberIn(max, 'Max gates at once');
      if (value === null) return;
      putChiefSettings({ gate_max_local: value }, 'Gate limit saved.', max);
    });
  }
  wireGateHosts();
}

function wireChief() {
  chiefModelCombo = wireModelCombo(els.chiefModelSelect, function (model) {
    putChiefSettings({ model: model }, 'Chief model: ' + capitalise(model) + '.');
  });
  if (chiefModelCombo) {
    chiefModelCombo.setOptions(CHIEF_MODELS);
    chiefModelCombo.setValue('fable');
  }
  if (els.chiefWorkerCap) {
    els.chiefWorkerCap.addEventListener('change', function () {
      const value = wholeNumberIn(els.chiefWorkerCap, 'Worker cap');
      if (value === null) return;
      putChiefSettings({ worker_cap: value }, 'Worker cap saved.', els.chiefWorkerCap);
    });
  }
  const scope = els.chiefWorkerCapScopeToggle;
  if (scope) {
    scope.addEventListener('click', function () {
      const chiefOnly = scope.getAttribute('aria-checked') !== 'true';
      setSwitch(scope, chiefOnly);
      putChiefSettings({ worker_cap_scope: chiefOnly ? 'chief' : 'all' },
        chiefOnly ? 'Worker cap counts chief sessions only.' : 'Worker cap counts every session.');
    });
  }
  wireChiefGates();
  wireChiefDoorbell();
  const toggle = els.chiefAutoCompactToggle;
  const field = els.chiefAutoCompactThreshold;
  if (!toggle || !field) return;
  // Off stores 0; on stores the percent in the field.
  toggle.addEventListener('click', async function () {
    const on = toggle.getAttribute('aria-checked') !== 'true';
    const value = on ? wholeNumberIn(field, 'Compact at context use') : 0;
    if (value === null) return;
    setFieldError(field, '');
    if (await patchConfig({ chief_auto_compact_threshold: value })) {
      toast(on ? 'Chief auto-compact on at ' + value + '%.' : 'Chief auto-compact off.', 'good');
    }
  });
  field.addEventListener('change', function () {
    if (toggle.getAttribute('aria-checked') !== 'true') return;
    const value = wholeNumberIn(field, 'Compact at context use');
    if (value === null) return;
    saveConfigField(field, { chief_auto_compact_threshold: value },
      'Chief auto-compact at ' + value + '%.');
  });
}

// The queue triggers. The server refuses a schedule line it cannot parse and
// names it in the toast, and the field is redrawn from what it stored.
function wireChiefTriggers() {
  wireConfigSwitch(els.chiefTriggerLabelToggle, 'chief_trigger_label', { label: 'Label trigger' });
  wireConfigSwitch(els.chiefTriggerCiToggle, 'chief_trigger_ci', { label: 'Red CI trigger' });
  wireConfigSwitch(els.chiefTriggerScheduleToggle, 'chief_trigger_schedule', { label: 'Schedule trigger' });
  if (els.chiefTriggerLabelName) {
    els.chiefTriggerLabelName.addEventListener('change', function () {
      saveConfigField(els.chiefTriggerLabelName,
        { chief_trigger_label_name: els.chiefTriggerLabelName.value.trim() }, 'Trigger label saved.');
    });
  }
  if (els.chiefTriggerSchedules) {
    els.chiefTriggerSchedules.addEventListener('change', function () {
      const lines = els.chiefTriggerSchedules.value.split('\n')
        .map(function (s) { return s.trim(); })
        .filter(Boolean);
      saveConfigField(els.chiefTriggerSchedules, { chief_trigger_schedules: lines },
        'Schedule entries saved.', function () { return fetchConfig(); });
    });
  }
}

// The doorbell is read by its 3 s tick, the job-failure event by the next
// failed run, the Life OS skill refresh by the next resume.
function wireChiefDoorbell() {
  wireConfigSwitch(els.chiefDoorbellToggle, 'chief_doorbell', { label: 'Chief doorbell' });
  wireConfigSwitch(els.chiefAutoDrainToggle, 'chief_auto_drain', { label: 'Auto-drain queue' });
  wireConfigSwitch(els.chiefJobFailuresToggle, 'chief_job_failures', { label: 'Chief job failures' });
  wireConfigSwitch(els.chiefCiFailuresToggle, 'chief_ci_failures', { label: 'Chief CI failures' });
  wireConfigSwitch(els.chiefJobSelfHealToggle, 'chief_job_self_heal', { label: 'Job self-heal' });
  wireConfigSwitch(els.chiefWeeklyProposalsToggle, 'chief_weekly_proposals', { label: 'Weekly proposals' });
  wireConfigSwitch(els.chiefAskWhenLaneFreeToggle, 'chief_ask_when_lane_free', { label: 'Ask when a lane is free' });
  wireConfigSwitch(els.chiefVoiceBatchConfirmToggle, 'chief_voice_batch_confirm', { label: 'Batch confirm by voice' });
  // The chief tick reads the mode on its next 30 s beat.
  if (els.chiefAutopilotSelect) {
    els.chiefAutopilotSelect.addEventListener('change', function () {
      saveConfigField(els.chiefAutopilotSelect, { chief_autopilot: els.chiefAutopilotSelect.value },
        'Autopilot saved.', function () { return fetchConfig(); });
    });
  }
  wireChiefTriggers();
  wireConfigSwitch(els.grokbotEnabledToggle, 'grokbot_enabled', { label: 'Grok Bot' });
  wireConfigSwitch(els.grokAutoSwitchToggle, 'grok_auto_switch', { label: 'Grok auto-switch' });
}

// ------------------------------------------------------------------- wire
export function wireSettingsSheets() {
  wireConfigSwitch(els.lifeOsRefreshSkillToggle, 'life_os_refresh_skill_instructions',
    { label: 'Skill refresh on resume' });
  wireDictationAutoStop();
  wirePhotoCompression();
  wireMirrorBrowser();
  wireHubUrl();
  document.querySelectorAll('#paneSettings [data-sheet]').forEach(function (btn) {
    btn.addEventListener('click', function () { showPath([btn.dataset.sheet]); });
  });
  document.querySelectorAll('[data-agent-sheet]').forEach(function (btn) {
    btn.addEventListener('click', function () { openAgentSheet(btn.dataset.agentSheet); });
  });
  document.querySelectorAll('dialog.settings-sheet').forEach(function (d) {
    d.querySelectorAll('[data-sheet-back]').forEach(function (b) {
      b.addEventListener('click', back);
    });
    d.querySelectorAll('[data-sheet-close]').forEach(function (b) {
      b.addEventListener('click', closeSheets);
    });
    // Escape steps back one level, like the header's back.
    d.addEventListener('cancel', function (e) {
      e.preventDefault();
      back();
    });
    // Closed some other way (a browser forcing a repeated Escape through):
    // nothing is left open, so forget the path. The event is queued, so by
    // the time it runs after this module's own close the path has moved on
    // and its top is another sheet, or nothing. It can also be stale for the
    // top sheet itself: Back reopens the parent, and the parent's earlier
    // close event may land after that. An open dialog was not closed,
    // or the path would be wiped under a sheet that is still showing.
    d.addEventListener('close', function () {
      if (d.open || stack[stack.length - 1] !== d.id) return;
      stack.length = 0;
      renderSettingsValues();
    });
  });
  wireFields();
  wireChief();
  document.addEventListener('launcher:tab', function (e) {
    if (e.detail && e.detail.tab === 'settings') renderSettingsValues();
  });
}
