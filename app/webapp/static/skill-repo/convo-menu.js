/* The two conversation menus: a row's kebab and the sheet's. One list builds
 * both, so they cannot drift apart: the row's leads with Resume (Stop while the
 * conversation runs), the sheet's (whose primary is Resume) has "Resume on" instead, which swaps the menu's
 * items for the model list and back.
 */

import { ACTION_ROW_MENU } from '../widgets/action-rows.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { openConvoViewer } from './skill-repo-viewer.js';
import { resumeModels, resumeModelValue } from './skill-repo-convo-model.js';
import {
  canResume, copyConvoLink, deleteConversation, handoffTarget, openCapture,
  renameConversationTitle, resumeBlocked, resumeConversation, stopConversation, stopTargets,
  toggleConvoPin,
} from './convo-sheet.js';
import { convoId } from './convo-text.js';
import { SESSION_COMMANDS } from '../shared/session-kinds.js';
import { isWideLayout } from '../shell/layout.js';

const rowMenu = createRowMenu({
  className: 'project-menu lifeos-menu', placement: ACTION_ROW_MENU,
});
const sheetMenu = createRowMenu({ className: 'project-menu lifeos-menu' });

// The sheet's one menu holds both its actions and the model list; this says
// which of the two the next open shows.
let listingModels = false;
let swapping = false;
const watchedKebabs = new WeakSet();

// Choosing an item closes the menu, so a swap reopens it. The arrow key is the
// component's own opener that sends no click to be counted as a kebab tap.
function reopenSheetMenu(kebab, models) {
  listingModels = models;
  swapping = true;
  kebab.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown' }));
  swapping = false;
}

// Any open the user makes starts on the actions. Watched before the first
// attach, so this runs ahead of the component's own opener.
function watchKebab(kebab) {
  if (watchedKebabs.has(kebab)) return;
  watchedKebabs.add(kebab);
  const reset = function () { if (!swapping) listingModels = false; };
  kebab.addEventListener('click', reset, true);
  kebab.addEventListener('keydown', function (ev) {
    if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') reset();
  }, true);
}

// The item, left out while the menu shows the other set.
function shownWhen(models, item) {
  const hidden = item.hidden;
  return Object.assign({}, item, {
    hidden: function () { return listingModels !== models || !!(hidden && hidden()); },
  });
}

function modelItems(kebab) {
  const back = {
    dataset: { item: 'lifeos-convo-model-back', track: 'life-os-convo.model-back' }, // term-app-exempt: the control's own ids
    glyph: 'chevron-left', label: 'Back',
    ariaLabel: 'Back to the conversation menu',
    onTap: function () { reopenSheetMenu(kebab, false); },
  };
  return [back].concat(resumeModels().map(function (m) {
    const dataset = { item: 'lifeos-convo-model-pick', track: 'life-os-convo.model-pick' }; // term-app-exempt: the control's own ids
    // One mark per row: the tick is the pick, "Its own" the way back to it.
    if (m.current) dataset.current = 'true';
    else if (m.own) dataset.value = 'Its own';
    return {
      dataset: dataset, label: m.label,
      ariaLabel: m.label + (m.own ? ', its own model' : '') + (m.current ? ', current model' : ''),
      onTap: m.pick,
    };
  }));
}

// One item per harness, each shown only while it is the one a handoff would
// go to: the toolbar's model can change after the menu was built.
function handoffItem(r, name) {
  const sub = 'New ' + name + ' chat, seeded with this one';
  return {
    dataset: { item: 'lifeos-convo-handoff', track: 'life-os-convo.start-new', sub: sub },
    glyph: 'messages-square', label: 'Continue in ' + name,
    ariaLabel: 'Continue in ' + name + ': ' + sub,
    hidden: function () { return handoffTarget(r) !== name; },
    onTap: function () { resumeConversation(r, 'handoff'); },
  };
}

function menuItems(r, inSheet, showModels) {
  // A row with no readable capture has nothing to read, open or change.
  const editable = !!(r.path && r.skill);
  const linkable = !!(r.skill && r.file);
  const running = stopTargets(r).length > 0;
  const model = inSheet && !running ? resumeModelValue(r) : '';
  const manage = [
    editable && {
      dataset: { item: 'lifeos-convo-rename', track: 'life-os-convo.rename' },
      glyph: 'pencil', label: 'Rename',
      onTap: function () { renameConversationTitle(r); },
    },
    linkable && {
      dataset: { item: 'lifeos-convo-copy-link', track: 'life-os-convo.copy-link' },
      glyph: 'link', label: 'Copy link',
      onTap: function () { copyConvoLink(r); },
    },
  ].filter(Boolean);
  if (manage.length) manage[0].dataset.group = 'start';
  return [
    !inSheet && running && {
      dataset: { item: 'lifeos-convo-stop', track: 'life-os-convo.stop' }, // term-app-exempt: the control's own ids
      ...SESSION_COMMANDS.quit,
      // Not `danger`: the menu would sink it below the others, and it leads.
      danger: false,
      onTap: function () { stopConversation(r); },
    },
    !inSheet && !running && {
      dataset: { item: 'lifeos-convo-resume', track: 'life-os-convo.resume' },
      glyph: 'rotate-ccw', label: 'Resume',
      disabled: !canResume(r), hint: resumeBlocked(r),
      onTap: function () { resumeConversation(r, 'resume'); },
    },
    linkable && {
      dataset: { item: 'lifeos-convo-pin' },
      glyph: 'pin', label: r.pinned ? 'Unpin' : 'Pin to top',
      onTap: function () { toggleConvoPin(r); },
    },
    !!r.path && {
      dataset: { item: 'lifeos-convo-read', track: 'life-os-convo.read' },
      glyph: 'book-open', label: 'Read the conversation',
      // Beside the list, the pane shows the transcript as soon as a row opens.
      hidden: isWideLayout,
      onTap: function () { openConvoViewer(r, openCapture); },
    },
    !!r.path && {
      dataset: { item: 'lifeos-convo-open-raw', track: 'life-os-convo.open-raw' },
      glyph: 'file-text', label: 'Open raw',
      onTap: function () { openCapture(r); },
    },
    !!model && {
      dataset: { item: 'lifeos-convo-model', track: 'life-os-convo.model', value: model + ' ›' },
      glyph: 'sliders-horizontal', label: 'Resume on',
      ariaLabel: 'Resume on model, this resume only: ' + model,
      onTap: showModels,
    },
    handoffItem(r, 'Codex'),
    handoffItem(r, 'Claude'),
  ].concat(manage, [
    editable && {
      dataset: { item: 'lifeos-convo-delete', track: 'life-os-convo.delete' },
      glyph: 'trash-2', label: 'Delete', danger: true,
      onTap: function () { deleteConversation(r); },
    },
  ]).filter(Boolean);
}

// A phone has no hover to explain a disabled Resume, so its reason is the
// menu's first line, as on the skill rows.
export function attachRowMenu(kebab, r) {
  const header = stopTargets(r).length ? '' : resumeBlocked(r);
  rowMenu.attach(convoId(r), kebab, menuItems(r, false), { header: header })
    .dataset.surface = 'lifeos.convo-menu';
}

// Call once the list is rebuilt: an open menu whose row is gone drops its state.
export function endRowMenus() {
  rowMenu.endRender();
}

export function attachSheetMenu(kebab, r) {
  watchKebab(kebab);
  const actions = menuItems(r, true, function () { reopenSheetMenu(kebab, true); });
  const items = actions.map(function (item) { return shownWhen(false, item); })
    .concat(modelItems(kebab).map(function (item) { return shownWhen(true, item); }));
  sheetMenu.attach('sheet', kebab, items, {
    header: function () { return listingModels ? 'This resume only' : ''; },
  }).dataset.surface = 'lifeos.convo-sheet-menu';
}

export function closeSheetMenu() {
  sheetMenu.close();
}
