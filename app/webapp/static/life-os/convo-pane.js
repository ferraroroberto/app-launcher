/* The conversation sheet as the wide layout's detail pane.
 *
 * At WIDE_LAYOUT_QUERY the sheet (#lifeOsConvoSheet) opens non-modal, so it
 * sits beside the list (styles/wide.css) with the transcript inline and
 * Resume at its foot. Below it, the same dialog is the modal sheet and the
 * reader stacks over it. convo-sheet.js owns what the sheet holds; this owns
 * how it is shown and the transcript in it.
 */

import { els } from '../state.js';
import { isWideLayout, WIDE_LAYOUT_QUERY } from '../shell/layout.js';
// term-app-exempt: the module's own file name
import { createTranscriptMount } from './life-os-viewer.js';

let mount = null;

export function isDocked() {
  const d = els.lifeOsConvoSheet;
  return !!(d && d.open && !d.matches(':modal'));
}

export function resetPane() {
  if (mount) mount.reset();
}

// Open the sheet the way this window shows it, with the transcript when docked.
// Each open reads the transcript afresh (a resumed conversation grows); a
// repaint of the pane does not come through here.
export function showSheet(row, openRaw) {
  const d = els.lifeOsConvoSheet;
  if (!d.open) {
    if (isWideLayout()) d.show();
    else d.showModal();
  }
  if (!isDocked()) return;
  if (row.path) {
    mount.load({ row: row, openRaw: openRaw });
  } else {
    mount.reset();
    mount.showState('file-text', 'No saved log to read.', null);
  }
}

// opts: `row()` is the conversation shown, or null; `openRaw`; `onRehome()`
// runs before an open sheet changes between the two forms.
export function wirePane(opts) {
  const d = els.lifeOsConvoSheet;
  mount = createTranscriptMount({
    list: els.lifeOsPaneList, state: els.lifeOsPaneState,
    body: els.lifeOsPaneBody, latest: els.lifeOsPaneLatest,
  });
  // Escape closes a modal dialog natively; the pane does it itself, unless a
  // menu in it is open and takes the key.
  d.addEventListener('keydown', function (ev) {
    if (ev.key !== 'Escape' || !isDocked()) return;
    if (d.querySelector('[aria-expanded="true"]')) return;
    d.close();
  });
  // Leaving the tab closes the pane, as it does the Code and Jobs ones.
  document.addEventListener('launcher:tab', function (ev) {
    if (ev.detail && ev.detail.tab !== 'lifeos' && isDocked()) d.close();
  });
  // Crossing the breakpoint with a conversation open: the same one, reshown in
  // the other form.
  window.matchMedia(WIDE_LAYOUT_QUERY).addEventListener('change', function () {
    const row = opts.row();
    if (!d.open || !row) return;
    opts.onRehome();
    d.close();
    resetPane();
    showSheet(row, opts.openRaw);
  });
}
