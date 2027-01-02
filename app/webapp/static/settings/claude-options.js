/* Launch defaults (Settings › Launch defaults): one sheet per agent — a Claude Code subsection
 * (model + effort + verbose/debug + flags preview),
 * an Antigravity subsection (skip-permissions + sandbox toggles), a
 * GitHub Copilot subsection (model picker + skip-permissions toggle), and a
 * Pi subsection (model picker + effort select + project-trust segmented control — Opus and
 * Sonnet run on the claude-agent-sdk subscription path, GPT on the openai-codex
 * ChatGPT-plan path, so the provider/model are always passed explicitly).
 *
 * `patchConfig` round-trips through GET /api/config so the SPA's view of
 * config stays a single source of truth — server-computed flags + the
 * `models_available` / `efforts_available` enums included.
 */

import { els, state } from '../state.js';
import { apiFailToast, jsonApi, toast } from '../api.js';
import { wireModelCombo } from '../shared/model-combo.js';
import { ifViewLoaded } from '../shared/lazy-views.js';
import { setLifeOsModel, setLifeOsModelOptions } from '../skill-repo/skill-repo.js';
import { syncLaunchPresets } from '../shared/launch-presets.js';
import { renderLaunchPresetsEditor, wireLaunchPresets } from './launch-presets-settings.js';
import { setSwitch, switchEl } from '../_vendored/controls/switch/switch.js';
import { showNumberRow } from '../_vendored/controls/row-control/number-row.js';
import { setUsageShows } from '../widgets/usage-meter.js';
import { CHIEF_ADMISSION_FIELDS, CHIEF_TIMING_FIELDS, renderSettingsValues } from './settings-sheets.js';
import { refreshChiefExplainer } from './chief-explainer.js';
import { renderRemotePowerGuard } from './remote-power-guard.js';
import { renderLidKeepAwake } from './lid-keep-awake.js';
import { renderDictationAutoStop } from './dictation-autostop.js';
import { renderPhotoCompression } from './photo-compression.js';
import { renderLifeOsCalendar } from './skill-repo-calendar.js';
import { renderEmailStatus } from './email-status.js';
import { renderHubUrl } from './hub-url.js';
import { renderRemoteAccess } from './remote-access.js';
import { renderMirrorBrowser } from './mirror-browser.js';
import { renderPrivateLan, wirePrivateLan } from './private-lan.js';

// Shared model-picker controllers, created once the DOM exists.
let codingModelCombo = null;
let claudeModelCombo = null;
let codexModelCombo = null;
let piModelCombo = null;
let codingModelSelectionSequence = 0;
let codingModelSaveQueue = Promise.resolve();

// Ordered persistence for the saved model pickers (Coding, and the Board's
// Start with through saveBoardDispatchModel). Quota rows no
// longer follow this selection — both agents are always shown — so
// this is now purely about the selector settling on server truth.
async function selectCodingModel(patch) {
  const sequence = ++codingModelSelectionSequence;

  // Preserve click order at the server while letting the newest selection own
  // the UI immediately. An older completion must never repaint a newer click.
  const saved = await (
    codingModelSaveQueue = codingModelSaveQueue.then(function () {
      return saveCodingModelPatch(patch, sequence);
    })
  );
  if (sequence !== codingModelSelectionSequence) return saved;

  // A rejected save leaves the optimistic control ahead of server truth.
  // Read it back explicitly and settle the selector.
  if (!saved) {
    try {
      await fetchConfig(function () {
        return sequence === codingModelSelectionSequence;
      });
    } catch (_exc) {
      if (sequence === codingModelSelectionSequence) renderClaudeOptions();
    }
  }
  return saved;
}

// The Board's "Start with" pick. state.config takes it at once, so a repaint
// before the save lands keeps it; a refused save reads the old value back.
export function saveBoardDispatchModel(value) {
  if (state.config) state.config.board_dispatch_model = value;
  return selectCodingModel({ board_dispatch_model: value });
}

function effortLabel(value) {
  if (value === 'xhigh') return 'Extra high';
  return value.charAt(0).toUpperCase() + value.slice(1);
}

function modelOptions(models, valuePrefix, labelPrefix) {
  return (models || []).map(function (model) {
    const data = typeof model === 'string'
      ? { value: model, label: model, available: true }
      : model;
    return {
      ...data,
      value: (valuePrefix || '') + data.value,
      label: (labelPrefix || '') + (data.label || data.value),
    };
  });
}

// Settings › Models in the dropdowns: `hidden_models` holds provider-qualified
// values (`codex:gpt-5.6-sol`) every model dropdown leaves out.
function hiddenModels() {
  return new Set(((state.config || {}).hidden_models || []).map(String));
}

// `options` minus the hidden ones; `prefix` qualifies a bare per-agent value.
// With `keepWhenEmpty` a per-agent sheet whose every model is hidden keeps its
// full list, so its picker never goes blank.
function visibleModels(options, prefix, keepWhenEmpty) {
  const hidden = hiddenModels();
  const shown = options.filter(function (option) {
    return !hidden.has((prefix || '') + option.value);
  });
  return shown.length || !keepWhenEmpty ? shown : options;
}

// Catalog models by agent, in dropdown order. Grok is listed only while its
// CLI is on this host, and only the Board dispatches it; Antigravity's come
// from its CLI.
function modelGroups() {
  const config = state.config || {};
  const catalog = config.model_catalog || {};
  const extra = config.board_dispatch_models || {};
  return [
    { agent: 'claude', label: 'Claude', models: catalog.claude },
    { agent: 'codex', label: 'Codex', models: catalog.codex },
    { agent: 'antigravity', label: 'Antigravity', models: catalog.antigravity },
    { agent: 'grok', label: 'Grok', models: extra.grok },
  ].filter(function (group) { return (group.models || []).length; });
}

// A launch preset sets its model through each surface's own path: Coding saves
// the pick like a hand pick, Life OS keeps it for this page.
function chooseCodingModel(value) {
  if (codingModelCombo) codingModelCombo.setValue(value);
  selectCodingModel({ coding_model_choice: value });
}

const PRESET_SURFACES = [
  { key: 'coding', comboId: 'codingModelCombo', select: chooseCodingModel },
  { key: 'life', comboId: 'lifeOsModelCombo', select: setLifeOsModel, restore: true },
];

function renderSharedModelSelectors() {
  const config = state.config || {};
  let options = [];
  let codingOptions = [];
  let boardOptions = [];
  modelGroups().forEach(function (group) {
    const items = visibleModels(
      modelOptions(group.models, group.agent + ':', group.label + ' · ')
    );
    // Only the Board can dispatch Grok, and Life OS (`options`) offers neither
    // Grok nor Antigravity.
    if (group.agent !== 'grok' && group.agent !== 'antigravity') options = options.concat(items);
    if (group.agent !== 'grok') codingOptions = codingOptions.concat(items);
    // The Board's start route names the Antigravity provider `agy:`, while
    // hidden_models and the Coding tab keep `antigravity:`.
    boardOptions = boardOptions.concat(group.agent !== 'antigravity' ? items : items.map(function (item) {
      return { ...item, value: item.value.replace('antigravity:', 'agy:') };
    }));
  });
  if (codingModelCombo) codingModelCombo.setOptions(codingOptions);
  if (codingModelCombo) codingModelCombo.setValue(config.coding_model_choice);
  setLifeOsModelOptions(options);
  // The Board's combo is built when its view loads and takes the list then.
  state.boardDispatchModelOptions = boardOptions;
  ifViewLoaded('board', function (v) { v.dispatch.setBoardDispatchModelOptions(boardOptions); });
  syncLaunchPresets(config, PRESET_SURFACES);
  renderLaunchPresetsEditor();
}

// The list to write, read off the rendered switches (a fast second tap must
// not compose from a config the first save hasn't refreshed yet), plus any
// hidden value no switch shows, such as a Grok model while its CLI is absent.
function hiddenModelsFromSwitches() {
  const host = els.modelVisibility;
  const switches = host ? Array.from(host.querySelectorAll('[data-model-toggle]')) : [];
  const rendered = new Set(switches.map(function (sw) { return sw.dataset.modelToggle; }));
  const kept = Array.from(hiddenModels()).filter(function (value) {
    return !rendered.has(value);
  });
  return kept.concat(switches
    .filter(function (sw) { return sw.getAttribute('aria-checked') !== 'true'; })
    .map(function (sw) { return sw.dataset.modelToggle; }));
}

let modelVisibilityWrite = Promise.resolve();
let modelVisibilityRows = '';

// One switch per catalog model, grouped by agent. Rebuilt only when the
// catalog's rows change or a save failed: rebuilding on every config readback
// would race a fast second tap against the teardown, the race
// `renderAgentVisibility` documents.
function renderModelVisibility(force) {
  const host = els.modelVisibility;
  if (!host) return;
  const groups = modelGroups();
  const rows = JSON.stringify(groups.map(function (group) {
    return [group.agent, group.models.map(function (m) { return m.value; })];
  }));
  if (!force && rows === modelVisibilityRows) return;
  modelVisibilityRows = rows;
  const hidden = hiddenModels();
  host.innerHTML = '';
  groups.forEach(function (group) {
    const heading = document.createElement('span');
    heading.className = 'model-visibility-agent';
    heading.textContent = group.label;
    host.appendChild(heading);
    modelOptions(group.models, group.agent + ':').forEach(function (model) {
      const wrap = document.createElement('span');
      wrap.className = 'switch-row';
      const name = document.createElement('span');
      name.textContent = model.label;
      wrap.appendChild(name);
      const sw = switchEl(!hidden.has(model.value), {
        label: 'Offer ' + group.label + ' ' + model.label + ' in the model dropdowns',
        onToggle: function (next) {
          setSwitch(sw, next);
          const wanted = hiddenModelsFromSwitches();
          modelVisibilityWrite = modelVisibilityWrite.then(function () {
            return patchConfig({ hidden_models: wanted }).then(function (ok) {
              if (!ok) renderModelVisibility(true);
            });
          });
        },
      });
      sw.dataset.modelToggle = model.value;
      wrap.appendChild(sw);
      host.appendChild(wrap);
    });
  });
}

// The server answers before its first `agy models` read has ended, so a page
// opened just after a start asks once more for the Antigravity models.
const AGY_REFETCH_MS = 4000;
let agyRefetched = false;

function refetchWhileUnread(reading) {
  if (agyRefetched || !reading || reading.state !== 'unknown' || reading.error) return;
  agyRefetched = true;
  setTimeout(function () {
    fetchConfig().catch(function (err) { console.warn('config re-read failed', err); });
  }, AGY_REFETCH_MS);
}

export async function fetchConfig(shouldApply) {
  const body = await jsonApi('/api/config');
  // A caller may own only one optimistic selection generation. Check after
  // the await, immediately before mutating shared state and repainting.
  if (shouldApply && !shouldApply()) return false;
  state.config = body;
  refetchWhileUnread(body.antigravity_models_reading);
  setFieldValue(els.projectsDir, body.projects_dir || '');
  setFieldValue(els.projectsIgnore, (body.projects_ignore || []).join('\n'));
  setFieldValue(els.appsScanRoot, body.apps_scan_root || '');
  setFieldValue(els.lifeOsDir, body.life_os_dir || '');
  setFieldValue(els.fleetConfigDir, body.fleet_config_dir || '');
  if (els.terminalHistoryLines) {
    if (body.terminal_history_lines_min != null) {
      els.terminalHistoryLines.dataset.min = body.terminal_history_lines_min;
    }
    if (body.terminal_history_lines_max != null) {
      els.terminalHistoryLines.dataset.max = body.terminal_history_lines_max;
    }
    setFieldValue(els.terminalHistoryLines, body.terminal_history_lines || '');
  }
  if (els.largeUploadMaxMb) {
    if (body.large_upload_max_mb_min != null) els.largeUploadMaxMb.dataset.min = body.large_upload_max_mb_min;
    if (body.large_upload_max_mb_max != null) els.largeUploadMaxMb.dataset.max = body.large_upload_max_mb_max;
    setFieldValue(els.largeUploadMaxMb, body.large_upload_max_mb || '');
  }
  if (els.bootAutostartToggle) {
    setSwitch(els.bootAutostartToggle, !!body.boot_autostart_enabled);
  }
  renderRemotePowerGuard(body);
  renderLidKeepAwake(body);
  renderChiefAutoCompact(body);
  renderChiefWake(body);
  renderChiefSwitches(body);
  renderChiefTriggers(body);
  if (els.grokbotEnabledToggle) {
    setSwitch(els.grokbotEnabledToggle, body.grokbot_enabled !== false);
  }
  if (els.grokAutoSwitchToggle) {
    setSwitch(els.grokAutoSwitchToggle, body.grok_auto_switch === true);
  }
  if (els.processAutoRestartToggle) {
    setSwitch(els.processAutoRestartToggle, body.process_auto_restart === true);
    setFieldValue(els.processAutoRestartStart, body.process_auto_restart_start || '');
    setFieldValue(els.processAutoRestartEnd, body.process_auto_restart_end || '');
  }
  if (els.preventLockToggle) {
    setSwitch(els.preventLockToggle, body.prevent_lock === true);
  }
  if (els.lifeOsRefreshSkillToggle) {
    setSwitch(els.lifeOsRefreshSkillToggle, body.life_os_refresh_skill_instructions !== false);
  }
  renderDictationAutoStop(body);
  renderPhotoCompression(body);
  renderLifeOsCalendar(body);
  renderMirrorBrowser(body);
  renderHubUrl(body);
  renderRemoteAccess(body);
  renderEmailStatus(body);
  renderPrivateLan(body);
  renderUsageShows(body);
  if (els.hideChannelSessionsToggle) {
    setSwitch(els.hideChannelSessionsToggle, body.hide_channel_sessions !== false);
  }
  if (els.autostartChannelSessionsToggle) {
    setSwitch(els.autostartChannelSessionsToggle, body.autostart_channel_sessions === true);
  }
  if (els.openSessionsInWindowToggle) {
    setSwitch(els.openSessionsInWindowToggle, body.open_sessions_in_window === true);
  }
  if (els.openSessionsInChatToggle) {
    setSwitch(els.openSessionsInChatToggle, body.open_sessions_in_chat !== false);
  }
  renderChannelModel(body.channel_model);
  renderClaudeOptions();
  renderSettingsValues();
  // A saved setting re-reads the config, so an open Chief sheet follows it.
  refreshChiefExplainer();
  return true;
}

// Settings fields save as they change, and every save re-reads the
// config. Leave the field being typed in alone: the user has moved on to it,
// and the stored value would overwrite what they typed so far.
function setFieldValue(el, value) {
  if (!el || el === document.activeElement) return;
  if (el.classList.contains('settings-row-input')) showNumberRow(el, value);
  else el.value = value;
}

// "Usage shows": which providers the usage meter draws, one switch each.
// A switch saves at once; the meter repaints from the server's value, so
// another device's change shows here too.
export const USAGE_PROVIDER_LABELS = { claude: 'Claude', codex: 'Codex', grok: 'Grok', antigravity: 'Antigravity' };

function usageSwitches() {
  return els.usageShows ? Array.from(els.usageShows.querySelectorAll('[data-provider]')) : [];
}

function wireUsageShows() {
  if (!els.usageShows || els.usageShows.dataset.wired) return;
  els.usageShows.dataset.wired = 'true';
  usageSwitches().forEach(function (sw) {
    wireConfigSwitch(sw, 'usage_providers', {
      value: function () {
        return usageSwitches()
          .filter(function (s) { return s.getAttribute('aria-checked') === 'true'; })
          .map(function (s) { return s.dataset.provider; });
      },
    });
  });
}

function renderUsageShows(body) {
  const current = Array.isArray(body.usage_providers) ? body.usage_providers : ['claude', 'codex'];
  wireUsageShows();
  usageSwitches().forEach(function (sw) {
    setSwitch(sw, current.indexOf(sw.dataset.provider) !== -1);
  });
  setUsageShows(current);
}

// Settings › Chief's Automations switches. One that can act on its own reads off
// unless the server says exactly true; the rest read on unless it says false.
function renderChiefSwitches(body) {
  if (els.chiefAutoDrainToggle) {
    setSwitch(els.chiefAutoDrainToggle, body.chief_auto_drain !== false);
  }
  if (els.chiefJobFailuresToggle) {
    setSwitch(els.chiefJobFailuresToggle, body.chief_job_failures !== false);
  }
  if (els.chiefCiFailuresToggle) {
    setSwitch(els.chiefCiFailuresToggle, body.chief_ci_failures !== false);
  }
  if (els.chiefJobSelfHealToggle) {
    setSwitch(els.chiefJobSelfHealToggle, body.chief_job_self_heal === true);
  }
  if (els.chiefAutopilotSelect) {
    setFieldValue(els.chiefAutopilotSelect, body.chief_autopilot || 'off');
  }
  if (els.chiefWeeklyProposalsToggle) {
    setSwitch(els.chiefWeeklyProposalsToggle, body.chief_weekly_proposals === true);
  }
  if (els.chiefAskWhenLaneFreeToggle) {
    setSwitch(els.chiefAskWhenLaneFreeToggle, body.chief_ask_when_lane_free === true);
  }
  if (els.chiefVoiceBatchConfirmToggle) {
    setSwitch(els.chiefVoiceBatchConfirmToggle, body.chief_voice_batch_confirm !== false);
  }
}

// Settings › Chief's auto-compact: 0 is off, shown as the switch off and the percent
// field disabled at the default, since 0 keeps no earlier percent.
const _DEFAULT_CHIEF_AUTO_COMPACT = 30;

function renderChiefAutoCompact(body) {
  if (!els.chiefAutoCompactToggle) return;
  const field = els.chiefAutoCompactThreshold;
  const value = Number(body.chief_auto_compact_threshold) || 0;
  if (body.chief_auto_compact_threshold_min != null) field.dataset.min = body.chief_auto_compact_threshold_min;
  if (body.chief_auto_compact_threshold_max != null) field.dataset.max = body.chief_auto_compact_threshold_max;
  setSwitch(els.chiefAutoCompactToggle, value > 0);
  setFieldValue(field, String(value > 0 ? value : _DEFAULT_CHIEF_AUTO_COMPACT));
  field.disabled = value === 0;
}

// The queue triggers: each switch is on only when the server says so.
function renderChiefTriggers(body) {
  if (els.chiefTriggerLabelToggle) setSwitch(els.chiefTriggerLabelToggle, body.chief_trigger_label === true);
  if (els.chiefTriggerCiToggle) setSwitch(els.chiefTriggerCiToggle, body.chief_trigger_ci === true);
  if (els.chiefTriggerScheduleToggle) setSwitch(els.chiefTriggerScheduleToggle, body.chief_trigger_schedule === true);
  if (els.chiefTriggerLabelName && body.chief_trigger_label_name != null) {
    setFieldValue(els.chiefTriggerLabelName, String(body.chief_trigger_label_name));
  }
  if (els.chiefTriggerSchedules) {
    setFieldValue(els.chiefTriggerSchedules, (body.chief_trigger_schedules || []).join('\n'));
  }
}

// Settings › Chief's two wakes (the doorbell switch, the fallback minutes), its timings and admission limits.
function renderChiefWake(body) {
  CHIEF_TIMING_FIELDS.concat(CHIEF_ADMISSION_FIELDS).forEach(function (f) {
    const input = document.getElementById(f[0]);
    if (input && body[f[1]] != null) setFieldValue(input, String(body[f[1]]));
  });
  if (els.chiefDoorbellToggle) {
    setSwitch(els.chiefDoorbellToggle, body.chief_doorbell === true);
  }
  if (els.chiefFallbackMinutes && body.chief_fallback_minutes != null) {
    setFieldValue(els.chiefFallbackMinutes, String(body.chief_fallback_minutes));
  }
  if (els.chiefLaneCompactThreshold && body.chief_lane_compact_threshold != null) {
    setFieldValue(els.chiefLaneCompactThreshold, String(body.chief_lane_compact_threshold));
  }
}

// Telegram's shared model select: a stored value the list doesn't offer (an
// older config) still shows, never a silent swap to the first option.
function renderChannelModel(model) {
  const select = els.channelModelSelect;
  if (!select || !model) return;
  if (!Array.from(select.options).some(function (o) { return o.value === model; })) {
    const extra = document.createElement('option');
    extra.value = model;
    extra.textContent = model;
    select.appendChild(extra);
  }
  select.value = model;
}

export function renderClaudeOptions() {
  renderSharedModelSelectors();
  renderModelVisibility(false);
  renderClaudeSubsection();
  renderCodexSubsection();
  renderAntigravitySubsection();
  renderCopilotSubsection();
  renderPiSubsection();
  renderGrokSubsection();
}

// One host, one array of items, the currently-active value, a label
// renderer, and a select callback — every permission/trust choice below
// is this same shape, on the vendored segmented control.
// `valueFn` defaults to identity for plain-string items.
function renderSegmented(host, items, currentValue, labelFn, onSelect, valueFn) {
  host.innerHTML = '';
  (items || []).forEach(function (item) {
    const value = valueFn ? valueFn(item) : item;
    const b = document.createElement('button');
    b.dataset.track = 'agent.option';
    b.type = 'button';
    b.className = 'segmented-item';
    b.textContent = labelFn(item);
    b.dataset.value = value;
    b.setAttribute('aria-pressed', value === currentValue ? 'true' : 'false');
    b.addEventListener('click', function () {
      onSelect(value);
    });
    host.appendChild(b);
  });
}

// Render each CLI token in its own nowrap span separated by plain spaces so
// lines wrap only between tokens and never after a flag's hyphens, while
// keeping plain ASCII text for copy-paste.
function renderFlagsPreview(el, command, flags) {
  if (!el) return;
  const line = (command + (flags ? ' ' + flags : '')).trim();
  const tokens = line ? line.split(/\s+/) : [];
  el.replaceChildren();
  tokens.forEach(function (token, i) {
    if (i > 0) el.appendChild(document.createTextNode(' '));
    const span = document.createElement('span');
    span.className = 'flags-token';
    span.textContent = token;
    el.appendChild(span);
  });
}

// Effort / reasoning is a select-native, not pills: the lists run
// three to seven options and "Extra high" won't fit a segment, past segmented's
// five-option, one-line contract. onchange is assigned, not added, because
// every config readback re-renders the options into the same element.
function renderEffortSelect(select, items, currentValue, labelFn, onSelect) {
  select.innerHTML = '';
  (items || []).forEach(function (item) {
    const opt = document.createElement('option');
    opt.value = item;
    opt.textContent = labelFn(item);
    select.appendChild(opt);
  });
  select.value = currentValue;
  select.onchange = function () { onSelect(select.value); };
}

function renderClaudeSubsection() {
  const c = state.config && state.config.claude;
  if (!c) return;
  // Filter the legacy-compatible Claude enum to the curated phone catalog.
  const surfaced = ((state.config.model_catalog || {}).claude || []).map(function (m) { return m.value; });
  const models = (c.models_available || []).filter(function (model) {
    return surfaced.includes(model);
  });
  if (claudeModelCombo) {
    claudeModelCombo.setOptions(visibleModels(modelOptions(models.map(function (model) {
      return { value: model, label: model.charAt(0).toUpperCase() + model.slice(1) };
    })), 'claude:', true));
    claudeModelCombo.setValue(c.model);
  }
  // Keep the compact dropdown in lockstep. patchConfig() round-trips through
  // GET /api/config and re-renders this whole subsection, so a change from
  // either control lands here and updates both — no explicit cross-wiring.
  // setValue never fires onChange, so this can't loop.
  if (codingModelCombo && state.config.coding_model_choice) {
    codingModelCombo.setValue(state.config.coding_model_choice);
  }
  // The Effort row follows the Model combo above it: it shows and
  // edits the selected model's override. The empty first choice clears it, so
  // the model runs at its catalog default, named in the label. "Don't send"
  // (off) goes last: it omits --effort rather than naming a level.
  const claudeEfforts = (c.efforts_available || []).filter(function (e) { return e !== 'off'; });
  renderEffortSelect(
    els.claudeEffort,
    [''].concat(claudeEfforts, (c.efforts_available || []).includes('off') ? ['off'] : []),
    (c.model_efforts || {})[c.model] || '',
    function (e) {
      if (e === '') return 'Model default (' + effortLabel(c.default_effort || 'high') + ')';
      return e === 'off' ? 'Don’t send' : effortLabel(e);
    },
    function (e) { patchConfig({ claude_effort: e }); }
  );
  renderSegmented(
    els.claudePermission,
    c.permission_modes_available,
    c.permission_mode,
    function (p) { return p === 'skip' ? 'Skip permissions' : 'Auto mode'; },
    function (p) { patchConfig({ claude_permission_mode: p }); }
  );
  setSwitch(els.claudeVerbose, !!c.verbose);
  setSwitch(els.claudeDebug, !!c.debug);
  renderFlagsPreview(els.claudeFlagsPreview, 'claude', c.computed_flags);
}

function renderCodexSubsection() {
  const c = state.config && state.config.codex;
  if (!c) return;
  if (codexModelCombo) {
    codexModelCombo.setOptions(visibleModels(modelOptions(c.models_available), 'codex:', true));
    codexModelCombo.setValue(c.model);
  }
  renderEffortSelect(
    els.codexEffort,
    c.efforts_available,
    c.effort,
    effortLabel,
    function (e) { patchConfig({ codex_effort: e }); }
  );
  // Permission mode — auto (no prompts, still sandboxed) vs skip (the
  // all-bypass switch). Same two-state segmented control as Claude.
  renderSegmented(
    els.codexPermission,
    c.permission_modes_available,
    c.permission_mode,
    function (p) { return p === 'skip' ? 'Skip permissions' : 'Auto mode'; },
    function (p) { patchConfig({ codex_permission_mode: p }); }
  );
  renderFlagsPreview(els.codexFlagsPreview, 'codex', c.computed_flags);
}

function renderAntigravitySubsection() {
  const a = state.config && state.config.antigravity;
  if (!a) return;
  setSwitch(els.antigravitySkipPerms, !!a.skip_permissions);
  setSwitch(els.antigravitySandbox, !!a.sandbox);
  // The Antigravity CLI has no model/effort flags — the preview is just
  // the bare command plus whichever of the two toggles are on.
  renderFlagsPreview(els.antigravityFlagsPreview, 'agy', a.computed_flags);
}

function renderCopilotSubsection() {
  const c = state.config && state.config.copilot;
  if (!c) return;
  // No model picker: Copilot resolves --model against the
  // account at launch and silently falls back, so a launcher-side choice
  // could only ever assert a model the session might not be running.
  // `/model` in-session owns it, as it does for the Antigravity CLI.
  setSwitch(els.copilotSkipPerms, !!c.skip_permissions);
  renderFlagsPreview(els.copilotFlagsPreview, 'copilot', c.computed_flags);
}

function renderPiSubsection() {
  const p = state.config && state.config.pi;
  if (!p || !els.piModel) return;
  // `models_available` carries {value,label} so the shared picker reads
  // "Opus/Sonnet/GPT" rather than raw provider model ids.
  if (piModelCombo) {
    piModelCombo.setOptions(modelOptions(p.models_available));
    piModelCombo.setValue(p.model);
  }
  // Effort — mapped to `--thinking`. Like Claude's it follows the Model
  // combo above it and edits that model's override; the empty first
  // choice clears it, so the model runs at its catalog default, named in the
  // label. `off` is a real `--thinking` level here, so it keeps its place.
  renderEffortSelect(
    els.piEffort,
    [''].concat(p.efforts_available || []),
    (p.model_efforts || {})[p.model] || '',
    function (e) {
      return e === '' ? 'Model default (' + effortLabel(p.default_effort || 'high') + ')' : effortLabel(e);
    },
    function (e) { patchConfig({ pi_effort: e }); }
  );
  // Project trust — `--approve` (Trust) vs `--no-approve` (Ask). NOT a
  // tool-permission gate (pi has no sandbox); it governs whether pi loads
  // project-local `.pi/` resources.
  renderSegmented(
    els.piTrust,
    p.trust_modes_available,
    p.trust_mode,
    function (t) { return t === 'trust' ? 'Trust' : 'Ask'; },
    function (t) { patchConfig({ pi_trust_mode: t }); }
  );
  renderFlagsPreview(els.piFlagsPreview, 'pi', p.computed_flags);
}

function renderGrokSubsection() {
  const g = state.config && state.config.grok;
  if (!g) return;
  // Reasoning tier — mirrors Codex's Effort control. A Grok launch runs the
  // account default model, so this is the only quality knob and there is
  // deliberately no model picker to render.
  renderEffortSelect(
    els.grokEffort,
    g.efforts_available,
    g.effort,
    function (e) { return e.charAt(0).toUpperCase() + e.slice(1); },
    function (e) { patchConfig({ grok_effort: e }); }
  );
  // Permission mode — auto (no prompts, guard rails intact) vs skip
  // (bypassPermissions). Same two-state shape as Claude and Codex, rather
  // than grok's own six-value flag space.
  renderSegmented(
    els.grokPermission,
    g.permission_modes_available,
    g.permission_mode,
    function (p) { return p === 'skip' ? 'Skip permissions' : 'Auto mode'; },
    function (p) { patchConfig({ grok_permission_mode: p }); }
  );
  renderFlagsPreview(els.grokFlagsPreview, 'grok', g.computed_flags);
}

async function postConfigPatch(patch) {
  await jsonApi('/api/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  });
}

async function saveCodingModelPatch(patch, sequence) {
  try {
    await postConfigPatch(patch);
    if (sequence === codingModelSelectionSequence) {
      await fetchConfig(function () {
        return sequence === codingModelSelectionSequence;
      });
    }
    return true;
  } catch (exc) {
    apiFailToast('Save failed', exc);
    return false;
  }
}

// Resolves true on a saved-and-refreshed patch, false on a failed one (the
// toast already fired) — callers that only self-correct on failure (e.g.
// apps-coding.js's agent-visibility switches) branch on this.
export async function patchConfig(patch) {
  try {
    await postConfigPatch(patch);
    await fetchConfig();
    return true;
  } catch (exc) {
    apiFailToast('Save failed', exc);
    return false;
  }
}

// role="switch" buttons: click reads the current aria-checked, flips it
// optimistically, then patchConfig() round-trips through GET /api/config,
// which re-renders from server truth. A failed save puts the switch back
// (patchConfig already fired the failure toast). A config switch is saved at
// once and re-read by the server on its next use, so off is also the phone's
// kill switch.
//   opts.label  toasts "<label> on." / "<label> off." once saved
//   opts.value  (next) => the value to save, when it is not `next` itself
//   opts.after  (next) => runs once saved
export function wireConfigSwitch(el, key, opts) {
  if (!el) return;
  const o = opts || {};
  el.addEventListener('click', async function () {
    const next = el.getAttribute('aria-checked') !== 'true';
    setSwitch(el, next);
    if (await patchConfig({ [key]: o.value ? o.value(next) : next })) {
      if (o.label) toast(o.label + (next ? ' on.' : ' off.'), 'good');
      if (o.after) o.after(next);
    } else {
      setSwitch(el, !next);
    }
  });
}

export function wireClaudeOptions() {
  wireLaunchPresets(patchConfig);
  codingModelCombo = wireModelCombo(
    document.getElementById('codingModelCombo'),
    function (v) { selectCodingModel({ coding_model_choice: v }); }
  );
  claudeModelCombo = wireModelCombo(els.claudeModel, function (model) {
    selectCodingModel({ claude_model: model, coding_model_choice: 'claude:' + model });
  });
  codexModelCombo = wireModelCombo(els.codexModel, function (model) {
    selectCodingModel({ codex_model: model, coding_model_choice: 'codex:' + model });
  });
  piModelCombo = wireModelCombo(els.piModel, function (model) {
    patchConfig({ pi_model: model });
  });
  wirePrivateLan(patchConfig);
  wireConfigSwitch(els.openSessionsInWindowToggle, 'open_sessions_in_window');
  wireConfigSwitch(els.openSessionsInChatToggle, 'open_sessions_in_chat');
  wireConfigSwitch(els.claudeVerbose, 'claude_verbose');
  wireConfigSwitch(els.claudeDebug, 'claude_debug');
  wireConfigSwitch(els.antigravitySkipPerms, 'antigravity_skip_permissions');
  wireConfigSwitch(els.antigravitySandbox, 'antigravity_sandbox');
  wireConfigSwitch(els.copilotSkipPerms, 'copilot_skip_permissions');
  // Pi's effort select and trust control wire their own handlers in
  // renderPiSubsection(), so there are no static listeners for those controls.
  // The Detached and Resume switches wire themselves: they are part of the
  // launch toolbar component (launch-toolbar.js).
}
