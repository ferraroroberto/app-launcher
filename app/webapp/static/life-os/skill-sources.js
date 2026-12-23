/* The skill sources beside Life OS, on the Life tab.
 *
 * One card per source Settings › Folders › Skill sources lists, each a plain
 * list of its skills (no conversations, recap or Telegram: those belong to Life
 * OS alone). A row opens the launch sheet, where one optional line of arguments
 * rides after /<skill>; Start opens a session in the source's working folder on
 * the Skills toolbar's model and Detached switch, as a Life OS skill does.
 */

import { state } from '../state.js';
import { jsonApi, logPollFailure } from '../api.js';
import { actionRow } from '../widgets/action-rows.js';
import { applyLaunchSizePayload } from '../shared/launch-size.js';
import { handleLaunchResponse } from '../terminal/terminal.js';
import { SensitiveOutcome, runSensitiveAction } from '../shared/sensitive-action.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { launchDetached, lifeOsModel, modelTag, presetLaunch, skillAvatar, wireSheet } from './life-os.js'; // term-app-exempt: the module's own path

function byId(id) {
  return document.getElementById(id);
}

// The source and skill the launch sheet is open for.
let target = null;

function skillRow(source, skill) {
  const row = actionRow({
    id: source.id + '/' + skill.id,
    className: 'lifeos-item lifeos-source-item',
    title: skill.name,
    meta: skill.description || '',
    metaSplit: true,
    avatar: skillAvatar(skill, false),
    label: 'Start ' + skill.name + ' from ' + source.label,
    onMain: function () { openLaunchSheet(source, skill); },
  });
  return row.li;
}

function sourceCard(source) {
  const card = document.createElement('section');
  card.className = 'card action-list lifeos-source-card';
  card.dataset.source = source.id;
  card.dataset.surface = 'lifeos.sources';
  card.setAttribute('aria-label', source.label);
  const bar = document.createElement('div');
  bar.className = 'lifeos-group-bar';
  const head = document.createElement('h4');
  head.className = 'lifeos-group-head overline';
  head.textContent = source.label + ' ';
  const count = document.createElement('span');
  count.className = 'lifeos-group-count';
  count.textContent = '(' + source.skills.length + ')';
  head.appendChild(count);
  bar.appendChild(head);
  card.appendChild(bar);
  if (!source.available) {
    const note = document.createElement('p');
    note.className = 'field-help';
    note.textContent = 'No .claude/skills folder in its skills folder: check Settings › Folders.';
    card.appendChild(note);
    return card;
  }
  const list = document.createElement('ul');
  list.className = 'card-list action-rows';
  list.setAttribute('aria-label', source.label + ' skills');
  source.skills.forEach(function (skill) { list.appendChild(skillRow(source, skill)); });
  card.appendChild(list);
  return card;
}

function renderSourceCards() {
  const host = byId('lifeOsSources');
  if (!host) return;
  const sources = state.skillSources || [];
  host.hidden = sources.length === 0;
  host.replaceChildren.apply(host, sources.map(sourceCard));
}

export async function fetchSkillSources() {
  try {
    const body = await jsonApi('/api/skill-sources');
    state.skillSources = body.sources || [];
  } catch (exc) {
    // A failed read keeps the last cards: the Life OS list has its own error line.
    logPollFailure('skill sources fetch failed', exc);
    return;
  }
  renderSourceCards();
}

function showError(message) {
  const note = byId('lifeOsSourceLaunchError');
  note.textContent = message || '';
  note.hidden = !message;
}

function openLaunchSheet(source, skill) {
  const d = byId('lifeOsSourceLaunch');
  if (!d) return;
  target = { source: source, skill: skill };
  byId('lifeOsSourceLaunchTitle').textContent = skill.name;
  byId('lifeOsSourceLaunchNote').textContent =
    (skill.description ? skill.description + ' ' : '') + 'Starts in ' + source.label + '’s working folder.';
  byId('lifeOsSourceLaunchArgs').value = '';
  showError('');
  if (!d.open) d.showModal();
}

async function startFromSheet() {
  if (!target) return;
  const source = target.source;
  const skill = target.skill;
  const args = byId('lifeOsSourceLaunchArgs').value.trim();
  const mode = launchDetached() ? 'remote' : 'pty';
  const model = lifeOsModel();
  const payload = { mode: mode, model: model };
  if (args) payload.args = args;
  const preset = presetLaunch(model);
  if (preset.effort) payload.effort = preset.effort;
  if (preset.context) payload.context = preset.context;
  if (mode !== 'remote') applyLaunchSizePayload(payload);
  showError('');
  const verdict = await runSensitiveAction({
    key: 'source-launch:' + source.id + '/' + skill.id,
    pending: 'Launching ' + skill.name + '…',
    icon: 'sprout',
    host: byId('lifeOsSourceLaunchToast'),
    doneOnPage: true,
    // Passkey-gated like a Life OS skill launch: a spawn is terminal-grade.
    run: function () {
      return terminalJsonApi(
        '/api/skill-sources/' + encodeURIComponent(source.id) + '/skills/' +
          encodeURIComponent(skill.id) + '/launch',
        { method: 'POST', body: payload }
      );
    },
    done: function () {
      return 'Launched ' + skill.name + (preset.tag || modelTag(model)) + (mode === 'remote' ? ' (detached)' : '');
    },
    failPrefix: 'Launch failed',
    unconfirmed: 'Launch of ' + skill.name + ' not confirmed — check the session list before trying again.',
  });
  if (verdict.outcome === SensitiveOutcome.FAILED && verdict.error && verdict.error.status === 400) {
    // A refused line of arguments is shown beside its field, where it is fixed.
    showError(verdict.error.message);
  }
  if (verdict.outcome === SensitiveOutcome.DONE) {
    byId('lifeOsSourceLaunch').close();
    handleLaunchResponse(verdict.result.session);
  }
}

export function wireSourceLaunch() {
  const d = byId('lifeOsSourceLaunch');
  if (!d) return;
  wireSheet(d, [byId('lifeOsSourceLaunchClose')]);
  byId('lifeOsSourceLaunchStart').addEventListener('click', startFromSheet);
  byId('lifeOsSourceLaunchArgs').addEventListener('keydown', function (ev) {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      startFromSheet();
    }
  });
  byId('lifeOsSourceLaunchArgs').addEventListener('input', function () { showError(''); });
}
