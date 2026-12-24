/* The folder view a Chat folder chip opens: the folder's entries, sub-folders
 * to walk into, small files shown in the chat's viewer, and Copy path
 * everywhere. On the launcher's own computer its primary action opens the
 * folder in Explorer; elsewhere it copies the path.
 *
 * Read-only, GET-only and unpolled: a folder is read when it is opened. Back
 * walks up the folders entered here, never above the chip's own folder.
 */

import { actionRow } from '../widgets/action-rows.js';
import { sessionRoute, toast } from '../api.js';
import { setAsyncState } from '../widgets/async-state.js';
import { avatar } from '../widgets/glance.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { openImageViewer } from '../widgets/lightbox.js';
import { fmtCardStamp, formatBytes, plural } from '../shared/format.js';
import { els } from '../state.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { copyPath as copyPathTo, presentFile } from './chat-file-menu.js';
import { fetchFileBlob } from './transcript-media.js';
import { baseName } from './transcript-text.js';

// { sid, trail, seq, returnTo } while the dialog is open. `trail` is the
// folders entered, the chip's own first.
let view = null;
// Whether the dialog's back-gesture history entry is still ours.
let pushed = false;

const current = function () { return view.trail[view.trail.length - 1]; };

// The dialog's own toast: the page's sits under its top layer.
function say(message, kind) {
  toast(message, kind, { host: els.folderViewToast });
}

// Why a request failed, in the server's own words where it sent any.
function why(exc) {
  const detail = exc && exc.body && exc.body.detail;
  return (detail && detail.message) || (exc && exc.message) || String(exc);
}

// Which footer action leads: Explorer for the PC itself (Copy path moves to
// the path bar), Copy path for everyone else.
function setOnPc(onPc) {
  els.folderViewExplorer.hidden = !onPc;
  els.folderViewCopyBar.hidden = !onPc;
  els.folderViewCopy.hidden = onPc;
}

async function openEntry(entry, returnTo) {
  const opened = view;
  if (!opened) return;
  if (!entry.viewable) {
    say(entry.name + ': ' + (entry.reason || 'it can’t be viewed'));
    return;
  }
  // The modified time keys the cached bytes, so a changed file is read again.
  const url = sessionRoute(opened.sid, '/files/folder/raw?path=' + encodeURIComponent(entry.path)
    + '&v=' + encodeURIComponent(entry.modified));
  let got;
  try {
    got = await fetchFileBlob(opened.sid, url, entry.kind);
  } catch (exc) {
    say('Couldn’t open ' + entry.name + ': ' + exc.message, 'error');
    return;
  }
  if (view !== opened) return;
  const blocked = await presentFile(entry.kind, entry.name, got, returnTo, function () {
    openImageViewer(entry.name, got, returnTo);
  });
  if (blocked) say('The PDF is ready: tap it again');
}

function enter(path) {
  view.trail.push(path);
  load();
}

function entryRow(entry) {
  const folder = entry.type === 'folder';
  const copy = document.createElement('button');
  copy.dataset.track = 'folder-view.copy-entry';
  copy.type = 'button';
  copy.className = 'icon-button';
  copy.title = 'Copy path';
  copy.setAttribute('aria-label', 'Copy path of ' + entry.name);
  copy.innerHTML = icon('copy');
  copy.addEventListener('click', function () { copyPathTo(entry.path, els.folderViewToast); });

  const stamp = fmtCardStamp(entry.modified * 1000);
  const row = actionRow({
    className: 'folder-entry' + (folder || entry.viewable ? '' : ' folder-entry-off'),
    title: entry.name,
    userTitle: true,
    meta: [folder ? null : formatBytes(entry.size), stamp].filter(Boolean).join(' · '),
    metaSplit: true,
    tail: folder || entry.viewable ? '' : 'not viewable',
    avatar: avatar(folder ? 'folder' : (entry.kind === 'image' ? 'image' : 'file-text')),
    label: folder ? 'Open folder ' + entry.name
      : (entry.viewable ? 'Open ' + entry.name : 'Why ' + entry.name + ' can’t be viewed'),
    onMain: function () {
      if (folder) enter(entry.path);
      else openEntry(entry, row.main);
    },
    trailing: copy,
  });
  row.main.dataset.track = 'folder-view.entry';
  return row.li;
}

// What the listing left out: hidden entries and any past the cap.
function leftOut(res) {
  return [
    res.hidden ? plural(res.hidden, 'entry', 'entries') + ' hidden (secrets or out of reach)' : '',
    res.more ? res.more + ' more past the first ' + res.entries.length + ' not listed' : '',
  ].filter(Boolean).join(' · ');
}

async function load() {
  const asked = view;
  const seq = ++asked.seq;
  const path = current();
  const stale = function () { return view !== asked || asked.seq !== seq; };
  els.folderViewName.textContent = baseName(path) || path;
  els.folderViewPath.textContent = path;
  els.folderViewPath.title = path;
  els.folderViewUp.disabled = asked.trail.length < 2;
  els.folderViewList.replaceChildren();
  els.folderViewNote.hidden = true;
  setAsyncState(els.folderViewState, 'loading', { message: 'Reading the folder…' });
  let res;
  try {
    res = await terminalJsonApi(sessionRoute(asked.sid, '/files/folder?path=' + encodeURIComponent(path)));
  } catch (exc) {
    console.warn('folder listing failed', exc);
    if (!stale()) setAsyncState(els.folderViewState, 'error', { message: why(exc), retry: load });
    return;
  }
  if (stale()) return;
  setOnPc(!!res.on_pc);
  res.entries.forEach(function (entry) { els.folderViewList.appendChild(entryRow(entry)); });
  if (res.entries.length) setAsyncState(els.folderViewState, 'ready');
  else setAsyncState(els.folderViewState, 'empty', { message: 'Nothing to show in this folder.' });
  const note = leftOut(res);
  els.folderViewNote.textContent = note;
  els.folderViewNote.hidden = !note;
  els.folderViewBody.scrollTop = 0;
}

// Open the view on a probed folder; `returnTo` is the chip focus goes back to.
export function openFolderView(sid, probe, returnTo) {
  const dlg = els.folderView;
  if (!dlg || dlg.open) return;
  view = { sid: sid, trail: [probe.path], seq: 0, returnTo: returnTo };
  setOnPc(false);
  dlg.showModal();
  // The phone's back gesture closes the view instead of leaving the app.
  history.pushState({ folderView: true }, '');
  pushed = true;
  load();
}

async function openInExplorer() {
  const path = current();
  let res;
  try {
    res = await terminalJsonApi(sessionRoute(view.sid, '/files/folder/open'), {
      method: 'POST', body: { path: path },
    });
  } catch (exc) {
    say('Couldn’t open the folder: ' + why(exc), 'error');
    return;
  }
  say(res.opened ? 'Opening in Explorer' : 'Not opened: this is a test instance');
}

function onClosed() {
  els.folderViewList.replaceChildren();
  if (pushed) {
    pushed = false;
    if (history.state && history.state.folderView) history.back();
  }
  if (view && view.returnTo && view.returnTo.isConnected) view.returnTo.focus();
  view = null;
}

export function wireFolderView() {
  const dlg = els.folderView;
  if (!dlg) return;
  dlg.addEventListener('close', onClosed);
  dlg.addEventListener('click', function (ev) {
    if (ev.target === dlg) dlg.close();
  });
  els.folderViewClose.addEventListener('click', function () { dlg.close(); });
  els.folderViewUp.addEventListener('click', function () {
    if (view.trail.length < 2) return;
    view.trail.pop();
    load();
  });
  els.folderViewCopy.addEventListener('click', function () { copyPathTo(current(), els.folderViewToast); });
  els.folderViewCopyBar.addEventListener('click', function () { copyPathTo(current(), els.folderViewToast); });
  els.folderViewExplorer.addEventListener('click', openInExplorer);
  window.addEventListener('popstate', function () {
    // Still on our entry: the file viewer above this dialog was what closed.
    if (!pushed || (history.state && history.state.folderView)) return;
    pushed = false;
    if (dlg.open) dlg.close();
  });
}
