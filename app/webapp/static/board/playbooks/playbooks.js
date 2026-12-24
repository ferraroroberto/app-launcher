/* The Board's Playbooks: a successful lane's dispatch brief kept under a name.
 *
 * A Done row whose lane was started with a brief offers "Playbook": the name is
 * asked for and the server keeps that brief (POST /api/board/playbooks/save).
 * The Playbooks card lists them, name, the issue it came from and when it was
 * last used; a tap shows the text, the kebab renames or deletes. A backlog row's
 * "Start with playbook" opens a sheet that pre-fills the brief from the chosen
 * playbook, to edit for the new issue before the lane starts.
 *
 * GET /api/board/playbooks carries no brief text, so it rides the Board poll,
 * read at most every PLAYBOOKS_POLL_MS; everything that returns or changes text
 * is passkey-gated. The card is hidden until a playbook exists.
 */

import { apiFailToast, jsonApi, toast } from '../../api.js';
import { actionRow, ACTION_ROW_MENU } from '../../widgets/action-rows.js';
import { confirmDialog, promptDialog } from '../../widgets/confirm-dialog.js';
import { el } from '../../widgets/dom-utils.js';
import { openTextPreview } from '../../widgets/lightbox.js';
import { createRowMenu } from '../../_vendored/controls/row-menu/row-menu.js';
import { terminalJsonApi } from '../../shell/webauthn.js';
import { agoFromSeconds } from '../../shared/format.js';

const PLAYBOOKS_POLL_MS = 30 * 1000;
const NAME_MAX = 60;

let data = { playbooks: [], lane_briefs: [] };
let readAt = 0;
let inFlight = false;
let startOpts = null;

const menu = createRowMenu({ className: 'project-menu', placement: ACTION_ROW_MENU });

function byId(id) { return document.getElementById(id); }

// The server's key for a lane: the repo lowercased, then #number.
function laneKey(card) { return String(card.repo || '').toLowerCase() + '#' + card.number; }

export function playbookCount() { return data.playbooks.length; }

// A Done row offers Save as playbook while its lane's brief is on file and no
// playbook was saved from that issue yet.
export function canSaveAsPlaybook(card) {
  const key = laneKey(card);
  return data.lane_briefs.indexOf(key) !== -1 &&
    !data.playbooks.some(function (p) { return p.source === key; });
}

function refreshSoon() { readAt = 0; return pollPlaybooks(); }

export async function saveAsPlaybook(card, btn) {
  const name = await promptDialog({
    title: 'Save as playbook',
    message: 'The brief ' + card.repo + ' #' + card.number + ' was started with, kept under a name.',
    action: 'Save',
    tone: 'primary',
    label: 'Playbook name',
    placeholder: 'Docs sweep',
    maxLength: NAME_MAX,
    required: true,
    typing: 'sentences',
  });
  if (!name) return;
  btn.disabled = true;
  try {
    await terminalJsonApi('/api/board/playbooks/save', {
      method: 'POST', body: { repo: card.repo, number: card.number, name: name },
    });
    toast('Playbook saved', 'good', { icon: 'save' });
    await refreshSoon();
  } catch (exc) {
    apiFailToast('Playbook not saved', exc);
  } finally {
    btn.disabled = false;
  }
}

// -------------------------------------------------------------- the card

function usedText(p) {
  if (!p.last_used) return 'never used';
  return 'used ' + (agoFromSeconds(Date.now() / 1000 - p.last_used) || 'just now');
}

async function view(p, trigger) {
  try {
    const full = await terminalJsonApi('/api/board/playbooks/' + encodeURIComponent(p.id));
    openTextPreview(full.name + '.md', full.text, 'markdown', trigger);
  } catch (exc) {
    apiFailToast('Could not open the playbook', exc);
  }
}

async function rename(p) {
  const name = await promptDialog({
    title: 'Rename playbook', action: 'Rename', tone: 'primary', value: p.name,
    label: 'Playbook name', maxLength: NAME_MAX, required: true, typing: 'sentences',
  });
  if (!name || name === p.name) return;
  try {
    await terminalJsonApi('/api/board/playbooks/' + encodeURIComponent(p.id),
      { method: 'PATCH', body: { name: name } });
    await refreshSoon();
  } catch (exc) {
    apiFailToast('Playbook not renamed', exc);
  }
}

async function remove(p) {
  const ok = await confirmDialog({
    title: 'Delete playbook', message: p.name + ' is deleted. Lanes already started from it are not affected.',
    action: 'Delete',
  });
  if (!ok) return;
  try {
    await terminalJsonApi('/api/board/playbooks/' + encodeURIComponent(p.id), { method: 'DELETE' });
    await refreshSoon();
  } catch (exc) {
    apiFailToast('Playbook not deleted', exc);
  }
}

function playbookRow(p) {
  const row = actionRow({
    className: 'board-item board-playbook',
    id: p.id,
    title: p.name,
    meta: [p.source ? 'from ' + p.source : '', usedText(p)].filter(Boolean).join(' · '),
    label: 'Show the brief of playbook ' + p.name,
    onMain: function () { view(p, row.main); },
    kebabLabel: 'Playbook ' + p.name + ' actions',
    kebabClass: 'board-playbook-kebab',
  });
  row.main.dataset.track = 'board.playbook-open';
  menu.attach(p.id, row.kebab, [
    { dataset: { item: 'board-playbook-rename' }, glyph: 'pencil', label: 'Rename',
      ariaLabel: 'Rename playbook ' + p.name, onTap: function () { rename(p); } },
    { dataset: { item: 'board-playbook-delete' }, glyph: 'trash-2', danger: true, label: 'Delete',
      ariaLabel: 'Delete playbook ' + p.name, onTap: function () { remove(p); } },
  ]).dataset.surface = 'board.playbook-menu';
  return row.li;
}

function paint() {
  const root = byId('boardPlaybooks');
  if (!root) return;
  const rows = data.playbooks;
  root.hidden = !rows.length;
  if (root.hidden) return;
  root.querySelector('.board-playbooks-count').textContent = String(rows.length);
  const list = root.querySelector('.board-playbooks-list');
  list.replaceChildren.apply(list, rows.map(playbookRow));
}

// Rides the Board poll; reads at most every PLAYBOOKS_POLL_MS. A failed read
// keeps what was shown: the card is a convenience, never a gate.
export async function pollPlaybooks() {
  if (inFlight || Date.now() - readAt < PLAYBOOKS_POLL_MS) return;
  inFlight = true;
  readAt = Date.now();
  try {
    const next = await jsonApi('/api/board/playbooks');
    if (JSON.stringify(next) !== JSON.stringify(data)) {
      data = { playbooks: next.playbooks || [], lane_briefs: next.lane_briefs || [] };
      paint();
    }
  } catch (_exc) {
    // Keep the last read.
  } finally {
    inFlight = false;
  }
}

// ----------------------------------------------------------- start sheet

// Opens the Start-with-playbook sheet for a backlog `card`; `onStart({ playbook,
// brief })` runs the start and the sheet closes once it is called.
export async function openPlaybookStart(card, onStart) {
  const dialog = byId('playbookStartDialog');
  if (!dialog || !data.playbooks.length) return;
  const select = byId('playbookStartSelect');
  select.replaceChildren.apply(select, data.playbooks.map(function (p) {
    const opt = el('option', '', p.name);
    opt.value = p.id;
    return opt;
  }));
  byId('playbookStartIssue').textContent = 'Start ' + card.repo + ' #' + card.number + ' with a saved brief.';
  startOpts = { card: card, onStart: onStart };
  dialog.showModal();
  await loadText();
}

// The chosen playbook's text into the field, to edit for this issue.
async function loadText() {
  const field = byId('playbookStartText');
  const go = byId('playbookStartGo');
  field.value = '';
  go.disabled = true;
  try {
    const full = await terminalJsonApi('/api/board/playbooks/' + encodeURIComponent(byId('playbookStartSelect').value));
    field.value = full.text;
    go.disabled = false;
  } catch (exc) {
    apiFailToast('Could not read the playbook', exc);
  }
}

export function wirePlaybooks() {
  const dialog = byId('playbookStartDialog');
  if (!dialog) return;
  byId('playbookStartClose').addEventListener('click', function () { dialog.close(); });
  byId('playbookStartSelect').addEventListener('change', loadText);
  byId('playbookStartGo').addEventListener('click', function () {
    const brief = byId('playbookStartText').value;
    if (!startOpts || !brief.trim()) return;
    const run = startOpts.onStart;
    const playbook = byId('playbookStartSelect').value;
    dialog.close();
    run({ playbook: playbook, brief: brief });
  });
  dialog.addEventListener('close', function () { startOpts = null; });
}
