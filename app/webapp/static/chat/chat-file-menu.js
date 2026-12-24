/* The Chat pane's file chip menu: Open, Download, Show changes and Copy
 * path for a file a reply names, and the probe that says which names the
 * server may show. A folder's chip has no menu: its tap opens the folder
 * view (folder-view.js).
 */

import { sessionRoute, toast, writeClipboard } from '../api.js';
import { openImageLightbox, openTextPreview } from '../widgets/lightbox.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { fetchFileBlob } from './transcript-media.js';
import { view } from './session-transcript.js';

// --- the probe ---------------------------------------------------------
//
// Each name a reply's chips could stand for is asked about once per open
// Chat (`view.fileProbes`), in batches, and only when a reply brings a name
// not asked about yet: a live tick that adds nothing costs nothing. The
// server answers from a stat, never a read. An answer that could not be had
// (the session ended, the request failed) is kept as such, so the same name
// is not asked again on every tick; its chip stays plain.

const PROBE_BATCH = 64;

// Ask about every name in `names` not asked about yet, each once; `onDone()`
// runs once the answers are in, to redo the chips.
export function probeNames(names, onDone) {
  if (!view) return;
  const probes = view.fileProbes;
  const ask = Array.from(new Set(names)).filter(function (n) { return !probes.has(n); });
  if (!ask.length) return;
  ask.forEach(function (n) { probes.set(n, { pending: true, ok: false }); });
  const sid = view.session.session_id;
  const asked = view;
  const batches = [];
  for (let i = 0; i < ask.length; i += PROBE_BATCH) batches.push(ask.slice(i, i + PROBE_BATCH));
  Promise.all(batches.map(function (batch) {
    return terminalJsonApi(sessionRoute(sid, '/files/probe'), { method: 'POST', body: { paths: batch } })
      .then(function (res) {
        batch.forEach(function (n) {
          const got = res && res.files && res.files[n];
          probes.set(n, got || { ok: false, reason: 'unknown', message: 'the server did not say' });
        });
      })
      .catch(function (exc) {
        console.warn('file probe failed', exc);
        batch.forEach(function (n) { probes.set(n, { ok: false, reason: 'probe_failed', message: 'couldn’t check the file' }); });
      });
  })).then(function () {
    if (view !== asked) return;
    view.fileProbeRev += 1;
    onDone();
  });
}

// --- the menu ----------------------------------------------------------
//
// One row menu for every chip in the Chat list; a chip's key is its file
// and its place among the chips, so a rebuild that redraws the same reply
// keeps an open menu open. Open and Download fetch the bytes on the chip's
// own tap, ahead of the choice, because iOS drops a download or a new tab
// started after an await; the bytes go through the sent-file cache, owned
// and revoked with the Chat.

// A chip sits inline in a line of prose, so its menu lines up with its left edge.
const chipMenu = createRowMenu({ className: 'tr-file-menu', placement: { align: 'start' } });
// The chip each menu key hangs from.
const chipsByKey = new Map();

// Above this the chip's tap does not fetch ahead; Open or Download fetch then.
const PREFETCH_MAX_BYTES = 5 * 1024 * 1024;
// A text file opens in the viewer as one listing; past this it is cut, with a note.
const TEXT_VIEW_CHARS = 200000;

function rawUrl(sid, path, download) {
  return sessionRoute(sid, '/files/raw?path=' + encodeURIComponent(path) + (download ? '&download=1' : ''));
}

function bytesFor(probe) {
  if (!view) return Promise.reject(new Error('the chat closed'));
  const sid = view.session.session_id;
  return fetchFileBlob(sid, rawUrl(sid, probe.path, false), probe.kind);
}

// A plain text file as one fenced listing, its fence longer than any
// backtick run inside it.
function asListing(text) {
  const cut = text.length > TEXT_VIEW_CHARS;
  const body = cut ? text.slice(0, TEXT_VIEW_CHARS) : text;
  const runs = body.match(/`+/g) || [];
  const longest = runs.reduce(function (m, r) { return Math.max(m, r.length); }, 0);
  const fence = '`'.repeat(Math.max(3, longest + 1));
  const note = cut ? '\n\n*Cut short: Download has the whole file.*' : '';
  return fence + '\n' + body + '\n' + fence + note;
}

async function openFile(chip, probe) {
  let got;
  try {
    got = await bytesFor(probe);
  } catch (exc) {
    toast('Couldn’t open ' + probe.name + ': ' + exc.message, 'error');
    return;
  }
  const blocked = await presentFile(probe.kind, probe.name, got, chip, function () {
    openImageLightbox(got.objectUrl, probe.name);
  });
  if (blocked) toast('The PDF is ready: tap Open again');
}

// Show fetched bytes the way their kind reads: `showImage` for an image, a
// new tab for a PDF, else the viewer. Resolves true when the browser blocked
// the PDF's tab, so the caller can ask for a second tap.
export async function presentFile(kind, name, got, returnTo, showImage) {
  if (kind === 'image') {
    showImage();
  } else if (kind === 'pdf') {
    // No `noopener` feature: with it window.open always returns null, and a
    // blocked tab could not be told from an opened one.
    return !window.open(got.objectUrl, '_blank');
  } else if (kind === 'html' || kind === 'markdown') {
    openTextPreview(name, await got.blob.text(), kind, returnTo);
  } else {
    const text = await got.blob.text();
    openTextPreview(name, asListing(text), 'markdown', returnTo, text);
  }
  return false;
}

async function downloadFile(chip, probe) {
  let got;
  try {
    got = await bytesFor(probe);
  } catch (exc) {
    toast('Couldn’t download ' + probe.name + ': ' + exc.message, 'error');
    return;
  }
  const a = document.createElement('a');
  a.href = got.objectUrl;
  a.download = probe.name;
  a.rel = 'noopener';
  document.body.appendChild(a);
  a.click();
  a.remove();
}

// `host` is the toast of an open dialog, which covers the page's own.
export function copyPath(path, host) {
  const opts = host ? { host: host } : undefined;
  writeClipboard(path, opts).then(
    function () { toast('Path copied', undefined, opts); },
    function (exc) { toast('Couldn’t copy the path: ' + exc.message, 'error', opts); },
  );
}

// Wire `chip` (one `hit` of transcript-chips.js) to its menu. `ordinal` is
// its place among the list's chips; `onChanges(chip, file)` opens an edited
// file in Changed files; `onFolder(chip, probe)` opens a folder.
export function wireChipMenu(chip, hit, ordinal, onChanges, onFolder) {
  const probe = hit.probe;
  const shown = !!probe && probe.ok;
  if (shown && probe.kind === 'folder') {
    chip.addEventListener('click', function () { onFolder(chip, probe); });
    return;
  }
  // A hit carries an answer that is not `ok` only when it is worth stating.
  const refused = !!probe && !shown;
  const path = chip.dataset.path;
  const why = refused ? probe.message : '';
  if (shown && probe.size <= PREFETCH_MAX_BYTES) {
    chip.addEventListener('click', function () { bytesFor(probe).catch(function () {}); });
  }
  const key = path + '\u0000' + ordinal;
  chipsByKey.set(key, chip);
  chipMenu.attach(key, chip, [
    {
      dataset: { item: 'chat-file-open' }, glyph: 'eye', label: 'Open',
      hidden: !(shown && probe.kind !== 'archive') && !refused,
      disabled: !shown, hint: why,
      onTap: function () { openFile(chip, probe); },
    },
    {
      dataset: { item: 'chat-file-download' }, glyph: 'download', label: 'Download',
      hidden: !shown && !refused,
      disabled: !shown, hint: why,
      onTap: function () { downloadFile(chip, probe); },
    },
    {
      dataset: { item: 'chat-file-changes' }, glyph: 'file-diff', label: 'Show changes',
      hidden: !hit.edited,
      onTap: function () { onChanges(chip, hit.edited); },
    },
    {
      dataset: { item: 'chat-file-copy' }, glyph: 'copy', label: 'Copy path',
      onTap: function () { copyPath(path); },
    },
  ], { header: why || path }).dataset.surface = 'chat.file-menu';
}

// After a pass over the list's chips: close the menu whose chip left the page.
// A pass redraws only the replies that changed, so a chip it did not wire
// again is still there; the row menu's `endRender()` expects a full rebuild
// and would close that chip's open menu.
export function endChipMenus() {
  chipsByKey.forEach(function (chip, key) {
    if (chip.isConnected) return;
    if (chipMenu.isOpen(key)) chipMenu.close();
    chipsByKey.delete(key);
  });
}
