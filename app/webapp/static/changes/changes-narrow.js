/* Narrowing the Changed files list that is already drawn.
 *
 * Two things narrow its rows, with no request: the search field (a session's
 * long list) and the bar menu's type. Both go through `narrow`, so the rows,
 * the group counts, the "M of N files" summary and the no-match block always
 * agree. The chosen type and the search text live on the panel's `view`, so a
 * new open starts on All files and a re-read keeps both.
 */

import { escapeHtml } from '../api.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { emptyStateEl } from '../_vendored/surfaces/empty-state/empty-state.js';

const TYPES = [
  ['all', 'All files'],
  ['new', 'New only'],
  ['modified', 'Modified only'],
  ['deleted', 'Deleted only'],
];

// Added or untracked is new, deleted is deleted, and everything else (a rename
// included) is modified.
function fileType(file) {
  if (file.status === 'A' || file.status === 'U') return 'new';
  return file.status === 'D' ? 'deleted' : 'modified';
}

// The list last drawn: {view, files, counts, tail, summary, rows: [{file, el}], groups, none, input}.
// `input` is the search field, when this list has one.
let drawn = null;

export function counts(add, del) {
  const parts = [];
  if (add != null) parts.push('<span class="chg-add">+' + add + '</span>');
  if (del != null) parts.push('<span class="chg-del">−' + del + '</span>');
  return parts.join(' ');
}

export function sumCounts(files) {
  return files.reduce(function (s, f) {
    return { additions: s.additions + (f.additions || 0), deletions: s.deletions + (f.deletions || 0) };
  }, { additions: 0, deletions: 0 });
}

// "N files · +a −d · tail"; while a filter narrows it, "M of N files" with the
// matches' own counts.
export function setSummary(summary, files, c, tail, shown) {
  const n = files.length;
  const narrowed = shown && shown.length !== n;
  const sum = narrowed ? sumCounts(shown) : c;
  summary.innerHTML = (narrowed ? shown.length + ' of ' + n : n) + (n === 1 ? ' file' : ' files') +
    ' · ' + counts(sum.additions || 0, sum.deletions || 0) + (tail ? ' · ' + escapeHtml(tail) : '');
}

export function narrow() {
  if (!drawn) return;
  const view = drawn.view;
  const type = view.type || 'all';
  const q = drawn.input ? drawn.input.value.trim().toLowerCase().replace(/\\/g, '/') : '';
  if (drawn.input) view.query = drawn.input.value;
  const shown = [];
  drawn.rows.forEach(function (r) {
    const hit = (type === 'all' || fileType(r.file) === type) &&
      (!q || String(r.file.path).toLowerCase().replace(/\\/g, '/').indexOf(q) !== -1);
    r.el.hidden = !hit;
    if (hit) shown.push(r.file);
  });
  drawn.groups.forEach(function (g) {
    const n = g.rows.filter(function (el) { return !el.hidden; }).length;
    g.wrap.hidden = !n;
    if (g.heading) g.heading.textContent = g.name + ' (' + n + ')';
  });
  drawn.none.hidden = !!shown.length;
  setSummary(drawn.summary, drawn.files, drawn.counts, drawn.tail, q || type !== 'all' ? shown : null);
}

// Make `groups` (each {wrap, rows, files, …}) the list `narrow` works on; the
// no-match block goes after the last one. Call `narrow` once the list is built.
export function registerList(view, files, summary, c, tail, groups) {
  const none = emptyStateEl('search', 'No files match', {
    actionLabel: 'Clear filter',
    onAction: function () {
      view.type = 'all';
      if (drawn.input) { drawn.input.value = ''; drawn.input.focus(); }
      narrow();
    },
  });
  none.querySelector('.empty-state-action').dataset.track = 'changes.clear-filter';
  none.hidden = true;
  groups[groups.length - 1].wrap.after(none);
  drawn = {
    view: view, files: files, counts: c, tail: tail, summary: summary, groups: groups, none: none, input: null,
    rows: groups.reduce(function (all, g) {
      return all.concat(g.rows.map(function (el, i) { return { file: g.files[i], el: el }; }));
    }, []),
  };
}

// The list is gone (reloading or closed).
export function forgetList() {
  drawn = null;
}

// A search field over a long session list: a case-folded substring match on
// the file's whole path, so the name and the folder both count. It keeps its
// text across Refresh and the scope switch. Call after `registerList`.
export function fileFilter(count) {
  const label = document.createElement('label');
  label.className = 'action-row-filter list-filter chg-filter';
  label.setAttribute('role', 'search');
  label.innerHTML = icon('search');
  const input = document.createElement('input');
  input.type = 'search';
  input.dataset.track = 'changes.filter';
  input.autocomplete = 'off';
  input.setAttribute('autocapitalize', 'none');
  input.spellcheck = false;
  input.placeholder = 'Filter ' + count + ' files…';
  input.setAttribute('aria-label', 'Filter changed files by name or folder');
  input.value = drawn.view.query || '';
  label.appendChild(input);
  drawn.input = input;
  input.addEventListener('input', narrow);
  return label;
}

// The bar menu's single-choice type items; `getView` is the open panel's view,
// read when the menu opens so the check follows it.
export function typeItems(getView) {
  return TYPES.map(function (t) {
    const chosen = function () { const v = getView(); return (v && v.type || 'all') === t[0]; };
    return {
      dataset: { item: 'chg-type-' + t[0] },
      glyph: function () { return chosen() ? 'circle-check' : 'circle'; },
      label: t[1],
      ariaLabel: function () { return t[1] + (chosen() ? ', selected' : ''); },
      onTap: function () {
        const v = getView();
        if (!v) return;
        v.type = t[0];
        narrow();
      },
    };
  });
}
