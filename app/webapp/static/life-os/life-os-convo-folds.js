/* The two folds under the conversation list: Archived (what the zombie cleanup
 * moved into its backup) and System (the Telegram bot chats). Their rows read
 * and nothing else, so they have no status mark, kebab or swipe.
 */

import { els } from '../state.js';
import { apiFailToast, jsonApi, toast } from '../api.js';
import { actionRow } from '../widgets/action-rows.js';
import { closeConvoViewer, openConvoViewer } from './life-os-viewer.js';
import { refreshAfterLogChange } from './life-os.js';
import { openCapture } from './life-os-convo-sheet.js';
import { convoName, convoWhen } from './life-os-convo-text.js';

// ------------------------------------------------------------ archived
// What the nightly zombie cleanup moved into its backup. Whenever the group
// shows a search or a skill's list, the archived entries that search (or
// skill) covers load beside it into a collapsed "Archived (n)" disclosure
// under the list, absent when there are none, never mixed into the live list
// or its count. A row opens the reader on the backup's copy with Restore as
// its one primary; a refusal (a same-name capture or session id has appeared
// since) shows the server's reason and changes nothing.

// Bumped by every archived read and by hiding, so an answer that lands
// after the field or scope moved on is dropped.
let archivedSeq = 0;

function entryUrl(r) {
  return '/api/life-os/archived/' + [r.day, r.skill, r.capture].map(encodeURIComponent).join('/');
}

// The owner's title when the conversation had one, else the file name's
// slug ("2026-09-13-0800-ferry-plans.md" reads "ferry plans").
function archivedName(r) {
  if (r.title) return r.title;
  const slug = String(r.capture || '').replace(/\.md$/, '').replace(/^\d{4}-\d{2}-\d{2}-\d{4}-?/, '');
  return slug.replace(/-/g, ' ') || r.capture || 'untitled';
}

function archivedWhen(r) {
  const when = convoWhen(r.day);
  if (!when) return '';
  return 'Archived ' + (/^(Today|Yesterday)$/.test(when) ? when.toLowerCase() : when);
}

function archivedRow(r, scoped) {
  const name = archivedName(r);
  const open = function () { openArchived(r); };
  return actionRow({
    id: 'archived/' + r.day + '/' + r.skill + '/' + r.capture,
    className: 'lifeos-convo-row lifeos-archived-row',
    title: name,
    metaSplit: true,
    meta: [archivedWhen(r), scoped ? '' : r.skill].filter(Boolean).join(' · '),
    label: 'Read archived ' + name,
    onMain: open,
  }).li;
}

function openArchived(r) {
  openConvoViewer({ title: archivedName(r), agent: r.agent }, null, {
    url: entryUrl(r) + '/transcript',
    primary: { text: 'Restore', onTap: function (btn) { restore(r, btn); } },
  });
}

async function restore(r, btn) {
  btn.disabled = true;
  btn.textContent = 'Restoring…';
  try {
    await jsonApi(entryUrl(r) + '/restore', { method: 'POST' });
  } catch (exc) {
    btn.disabled = false;
    btn.textContent = 'Restore';
    apiFailToast('Not restored', exc);
    return;
  }
  closeConvoViewer();
  toast('Restored ' + archivedName(r), 'good', { icon: 'rotate-ccw' });
  await refreshAfterLogChange();
}

export function hideArchived() {
  archivedSeq += 1;
  if (!els.lifeOsArchived) return;
  els.lifeOsArchived.hidden = true;
  els.lifeOsArchived.open = false;
  els.lifeOsArchivedList.replaceChildren();
}

// The archived entries a search (`query`) or a skill's list (`skillId`)
// covers. Quiet on failure: the group is a side door, and the live list
// beside it says what is wrong with the content endpoints.
export async function loadArchived(query, skillId) {
  if (!els.lifeOsArchived || (!query && !skillId)) { hideArchived(); return; }
  const mine = ++archivedSeq;
  let url = '/api/life-os/archived?q=' + encodeURIComponent(query || '');
  if (skillId) url += '&skill=' + encodeURIComponent(skillId);
  let rows;
  try {
    rows = (await jsonApi(url)).archived || [];
  } catch (exc) {
    if (mine === archivedSeq) hideArchived();
    return;
  }
  if (mine !== archivedSeq) return;
  if (!rows.length) { hideArchived(); return; }
  els.lifeOsArchivedCount.textContent = '(' + rows.length + ')';
  els.lifeOsArchivedList.replaceChildren.apply(els.lifeOsArchivedList,
    rows.map(function (r) { return archivedRow(r, !!skillId); }));
  els.lifeOsArchived.hidden = false;
}

// ------------------------------------------------------------ system
// The Telegram bot chats. The server leaves them out of the list and the
// search (a bot chat is independent and always fresh, so a row to resume it
// by mistake is noise) and sends them apart; they show in a collapsed
// "System (n)" disclosure under the list, absent when there are none. A row
// opens the reader and nothing else: no sheet, so no Resume, Rename or Delete.

let systemRows = [];

// The bot chat a ?convo= link names, or undefined.
export function systemRowFor(file) {
  return systemRows.find(function (r) { return r.file === file; });
}

function systemRow(r, scoped) {
  const name = convoName(r);
  const open = function () { openConvoViewer(r, openCapture); };
  return actionRow({
    id: 'system/' + (r.skill || '') + '/' + (r.file || ''),
    className: 'lifeos-convo-row lifeos-system-row',
    title: name,
    metaSplit: true,
    meta: [convoWhen(r.last_interaction || r.date), scoped ? '' : r.skill]
      .filter(Boolean).join(' · '),
    label: 'Read ' + name,
    onMain: open,
  }).li;
}

export function hideSystem() {
  systemRows = [];
  if (!els.lifeOsSystem) return;
  els.lifeOsSystem.hidden = true;
  els.lifeOsSystem.open = false;
  els.lifeOsSystemList.replaceChildren();
}

export function renderSystem(rows, scoped) {
  hideSystem();
  if (!els.lifeOsSystem || !rows.length) return;
  systemRows = rows.slice();
  els.lifeOsSystemCount.textContent = '(' + rows.length + ')';
  els.lifeOsSystemList.replaceChildren.apply(els.lifeOsSystemList,
    rows.map(function (r) { return systemRow(r, scoped); }));
  els.lifeOsSystem.hidden = false;
}
