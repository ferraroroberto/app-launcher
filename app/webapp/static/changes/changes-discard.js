/* Show changes' discard: the one thing the project panel writes.
 *
 * Each project file row carries a ⋮ with Discard changes (a tracked file:
 * back to the last commit) or Delete file (an untracked or newly added one:
 * to the Recycle Bin). The panel header's ⋮ holds the two Discard all
 * choices: tracked changes only, or untracked files too.
 *
 * Every discard opens the confirm sheet first. It names the files, says what
 * is lost, and warns when a live session works in that folder, since its
 * uncommitted work goes too. The owner's tap there is the only authorization:
 * the route is passkey-gated, and the browser sends the exact list the sheet
 * showed, so a file that appeared since is never swept up.
 */

import { state } from '../state.js';
import { apiFailToast, toast } from '../api.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { confirmDialog } from '../widgets/confirm-dialog.js';
import { sessionTitle } from '../sessions/sessions.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { plural } from '../shared/format.js';

// A file row's ⋮: its menu opens below the button, lifted over the panel
// (`changes-menu`, styles/shared.css). The bar's menu is the overlay's own.
const menu = createRowMenu({ className: 'changes-menu' });

// The sheet lists at most this many files, then "and N more".
const LIST_MAX = 8;

// A file the discard sends to the Recycle Bin rather than back to HEAD:
// untracked, or added since the last commit.
function isNewFile(f) {
  return f.status === 'U' || f.status === 'A';
}

function sameDir(a, b) {
  const norm = function (p) { return String(p || '').replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase(); };
  return !!a && !!b && norm(a) === norm(b);
}

// The live sessions whose working folder is this project's.
function liveSessionsIn(dir) {
  return (state.sessions || []).filter(function (s) {
    return s.alive !== false && sameDir(s.project_dir, dir);
  });
}

function liveWarning(dir) {
  const live = liveSessionsIn(dir);
  if (!live.length) return '';
  const names = live.map(function (s) { return sessionTitle(s); }).join(', ');
  return (live.length === 1 ? 'A live session works in this folder: ' : 'Live sessions work in this folder: ') +
    names + (live.length === 1 ? '. Its' : '. Their') + ' uncommitted work here is discarded too.\n\n';
}

function fileList(files) {
  const shown = files.slice(0, LIST_MAX).map(function (f) { return '• ' + f.path; });
  if (files.length > LIST_MAX) shown.push('and ' + (files.length - LIST_MAX) + ' more');
  return shown.join('\n');
}

// What the sheet says is lost, one sentence per kind of file.
function lossText(files) {
  const back = files.filter(function (f) { return !isNewFile(f); }).length;
  const bin = files.length - back;
  const parts = [];
  if (back) {
    parts.push(back === 1 && files.length === 1
      ? 'It goes back to the last commit. Your edits to it are lost.'
      : plural(back, 'file goes', 'files go') + ' back to the last commit. Your edits to ' +
        (back === 1 ? 'it' : 'them') + ' are lost.');
  }
  if (bin) {
    parts.push(bin === 1 && files.length === 1
      ? 'It moves to the Recycle Bin.'
      : plural(bin, 'new file moves', 'new files move') + ' to the Recycle Bin.');
  }
  return parts.join(' ');
}

function doneText(res) {
  const n = (res.restored || []).length + (res.recycled || []).length;
  let text = n ? 'Discarded ' + plural(n, 'file', 'files') : 'Nothing to discard';
  if ((res.recycled || []).length) text += ' · ' + res.recycled.length + ' in the Recycle Bin';
  if ((res.skipped || []).length) text += ' · ' + res.skipped.length + ' already clean';
  return text;
}

// Confirm, then discard `files` of project `ctx` ({id, dir}); `after` runs once
// the working tree changed (the panel re-reads it, the tiles refresh). A
// refused request changes nothing and leaves the panel as it was.
async function discard(ctx, files, title, action, after) {
  const single = files.length === 1;
  const message = liveWarning(ctx.dir) + lossText(files) + (single ? '' : '\n\n' + fileList(files));
  const ok = await confirmDialog({ title: title, message: message, action: action, tone: 'danger' });
  if (!ok) return;
  let res;
  try {
    res = await terminalJsonApi('/api/claude-code/changes/' + encodeURIComponent(ctx.id) + '/discard', {
      method: 'POST', body: { paths: files.map(function (f) { return f.path; }) },
    });
  } catch (exc) {
    apiFailToast('Couldn’t discard', exc);
    return;
  }
  const failed = res.failed || [];
  if (failed.length) {
    toast(plural(failed.length, 'file', 'files') + ' not discarded: ' + failed[0].error, 'error');
  } else {
    toast(doneText(res), 'good', { icon: (res.recycled || []).length ? 'trash-2' : 'rotate-ccw' });
  }
  after();
}

function fileName(f) {
  return f.path.split('/').pop() || f.path;
}

// The per-file ⋮'s one item, for a project file row.
function discardFileItem(ctx, file, after) {
  const fresh = isNewFile(file);
  return {
    dataset: { item: 'chg-discard' }, glyph: fresh ? 'trash-2' : 'rotate-ccw', danger: true,
    label: fresh ? 'Delete file' : 'Discard changes',
    onTap: function () {
      discard(ctx, [file],
        (fresh ? 'Delete ' : 'Discard changes to ') + fileName(file) + '?',
        fresh ? 'Delete file' : 'Discard changes', after);
    },
  };
}

// The bar menu's two Discard all choices. Each reads `listed` when the menu
// opens or an item is tapped, so they follow the list on show; with no project
// list drawn (a session, a read-only worktree, a list still loading) they hide.
export function discardAllItems() {
  const tracked = function () { return listed.files.filter(function (f) { return f.status !== 'U'; }); };
  const untracked = function () { return listed.files.length - tracked().length; };
  return [
    {
      dataset: { item: 'chg-discard-tracked' }, glyph: 'rotate-ccw', danger: true,
      label: 'Discard tracked changes…',
      hidden: function () { return !listed || !tracked().length || !untracked(); },
      onTap: function () {
        const files = tracked();
        discard(listed.ctx, files, 'Discard ' + plural(files.length, 'tracked change', 'tracked changes') + '?',
          'Discard changes', listed.after);
      },
    },
    {
      dataset: { item: 'chg-discard-all' }, glyph: 'trash-2', danger: true,
      label: function () { return listed && untracked() ? 'Discard all, untracked too…' : 'Discard all changes…'; },
      hidden: function () { return !listed; },
      onTap: function () {
        discard(listed.ctx, listed.files, 'Discard all ' + plural(listed.files.length, 'file', 'files') + '?',
          'Discard all', listed.after);
      },
    },
  ];
}

// The ⋮ at the end of a project file row. A tap on it opens its menu and
// never folds the row it sits in. `.chg-row-kebab`'s negative block margins lay its
// 44px target over the row's padding, so the row keeps its height.
export function discardRowKebab(ctx, file, after) {
  const kebab = document.createElement('button');
  kebab.dataset.track = 'changes.row-menu';
  kebab.type = 'button';
  kebab.className = 'icon-button chg-row-kebab';
  kebab.setAttribute('aria-label', 'More actions for ' + file.path);
  kebab.title = 'More actions';
  kebab.innerHTML = icon('ellipsis-vertical');
  kebab.addEventListener('click', function (ev) { ev.preventDefault(); });
  menu.attach('row:' + file.path, kebab, [discardFileItem(ctx, file, after)])
    .dataset.surface = 'code.changes-row-menu';
  return kebab;
}

// What the bar's menu acts on: the project list drawn last ({ctx, files, after}),
// or null while none is.
let listed = null;

// Point the bar's Discard all choices at the files a project's changes payload
// lists; its folder is kept on `ctx` for the live-session check.
export function setDiscardTarget(ctx, body, after) {
  ctx.dir = body.dir || null;
  listed = { ctx: ctx, files: body.files || [], after: after };
}

// The list is gone (reloading, closed, another view): nothing to discard.
export function clearDiscardTarget() {
  listed = null;
}
