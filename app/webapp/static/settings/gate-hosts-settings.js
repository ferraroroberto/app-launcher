/* Settings › Chief › Gates: the machines a gate may run on.
 *
 * One row per saved host (alias, SSH destination) with a Test button and a
 * kebab to remove it, then a form that adds one. A `mac` host this PC knows
 * only from its environment is listed too, testable, with no address and no
 * kebab. The saved list is saved whole
 * through PUT /api/board/chief/settings (passkey-gated) and redrawn from the
 * re-read config. A Test answer stays under its row until the page reloads:
 * passed, failed or unknown from the gate runner's smoke test (reachable or
 * not reachable from the SSH fallback), never folded into one another.
 */

import { el } from '../widgets/dom-utils.js';
import { state } from '../state.js';
import { apiFailToast, toast } from '../api.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { ACTION_ROW_MENU } from '../widgets/action-rows.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { fetchConfig } from './claude-options.js';

const RESULT_WORDS = { passed: 'Passed', failed: 'Failed', reachable: 'Reachable', unreachable: 'Not reachable', unknown: 'Unknown' };
const menu = createRowMenu({ className: 'project-menu', placement: ACTION_ROW_MENU });
// alias → {result, detail} of its last Test, or {result: 'testing'}.
const answers = new Map();

function field(id) {
  return document.getElementById(id);
}

function hosts() {
  return ((state.config && state.config.gate_hosts) || []).map(function (h) { return Object.assign({}, h); });
}

function envHosts() {
  return (state.config && state.config.gate_env_hosts) || [];
}

function showError(message) {
  const note = field('gateHostError');
  if (!note) return;
  note.textContent = message || '';
  note.hidden = !message;
}

async function save(rows, message) {
  showError('');
  try {
    await terminalJsonApi('/api/board/chief/settings', { method: 'PUT', body: { gate_hosts: rows } });
  } catch (exc) {
    if (exc && exc.status === 400) showError(exc.message);
    else apiFailToast('Gate hosts not saved', exc);
    return false;
  }
  await fetchConfig().catch(function () {});
  toast(message, 'good');
  return true;
}

function paintResult(line, answer) {
  line.hidden = !answer;
  if (!answer) return;
  const result = answer.result;
  line.textContent = result === 'testing' ? 'Testing…' : RESULT_WORDS[result] + ': ' + answer.detail;
  // A host that answers but lacks a tool cannot run a gate yet.
  line.dataset.result = result === 'reachable' && answer.detail.indexOf('missing ') === 0 ? 'missing' : result;
}

async function test(alias) {
  answers.set(alias, { result: 'testing' });
  renderGateHosts();
  let answer;
  try {
    answer = await terminalJsonApi('/api/board/chief/gate-hosts/test', { method: 'POST', body: { alias: alias } });
  } catch (exc) {
    apiFailToast('Gate host test failed', exc);
    answer = { result: 'unknown', detail: 'the launcher could not run the test' };
  }
  answers.set(alias, answer);
  renderGateHosts();
}

function renderRow(host) {
  const li = el('li');
  const text = el('span', 'outbox-root-path');
  text.append(el('strong', null, host.alias));
  text.append(el('span', 'muted small skill-source-line', host.destination || 'from the Mac pre-merge setting'));
  const line = el('span', 'small skill-source-line gate-host-result');
  line.setAttribute('role', 'status');
  const answer = answers.get(host.alias);
  paintResult(line, answer);
  text.append(line);

  const button = el('button', 'button-surface gate-host-test', 'Test');
  button.dataset.track = 'chief.gate-host-test';
  button.type = 'button';
  button.setAttribute('aria-label', 'Test ' + host.alias);
  button.disabled = !!answer && answer.result === 'testing';
  button.addEventListener('click', function () { test(host.alias); });
  li.append(text, button);
  // Nothing to remove: an environment host is not in the saved list.
  if (!host.destination) return li;

  const kebab = el('button', 'icon-button action-row-kebab');
  kebab.dataset.track = 'chief.gate-host-menu';
  kebab.type = 'button';
  kebab.title = 'Gate host actions';
  kebab.setAttribute('aria-label', 'Actions for ' + host.alias);
  kebab.innerHTML = icon('ellipsis-vertical');
  menu.attach(host.alias, kebab, [{
    dataset: { item: 'gate-host-remove-item' }, glyph: 'trash-2', danger: true,
    label: 'Remove', ariaLabel: 'Remove ' + host.alias,
    onTap: async function () {
      const rest = hosts().filter(function (h) { return h.alias !== host.alias; });
      if (await save(rest, 'Gate host removed.')) answers.delete(host.alias);
    },
  }]).dataset.surface = 'settings.chief-gate-host-menu';
  li.append(kebab);
  return li;
}

// Redraw the list from the loaded config.
export function renderGateHosts() {
  const list = field('gateHostsList');
  if (!list) return;
  list.replaceChildren(...hosts().concat(envHosts()).map(renderRow));
  menu.endRender();
}

export function wireGateHosts() {
  const add = field('gateHostAdd');
  if (!add) return;
  const alias = field('gateHostAlias');
  const destination = field('gateHostDestination');
  [alias, destination].forEach(function (input) {
    input.addEventListener('input', function () { showError(''); });
  });
  let submitting = false;
  add.addEventListener('click', async function () {
    // A second tap before the first save lands would add the host twice.
    if (submitting) return;
    const entry = { alias: alias.value.trim(), destination: destination.value.trim() };
    if (!entry.alias || !entry.destination) {
      showError(entry.alias ? 'Enter the SSH destination.' : 'Give the host an alias.');
      (entry.alias ? destination : alias).focus();
      return;
    }
    submitting = true;
    try {
      if (await save(hosts().concat(entry), 'Gate host added.')) {
        alias.value = '';
        destination.value = '';
      }
    } finally {
      submitting = false;
    }
  });
}
