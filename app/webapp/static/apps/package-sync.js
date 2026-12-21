/* The Packages card on the Code tab: each repo that pins a fleet package.
 *
 * The server owns every rule (src/package_sync/): which repos pin a package,
 * the latest release, and whether the update bot has a PR open. This module
 * only lists, and reads nothing but on an open or a Refresh tap. Anything the
 * server could not establish shows as unknown, with the reason.
 */

import { jsonApi } from '../api.js';
import { actionRow } from '../action-rows.js';
import { chip } from '../glance.js';
import { setAsyncState } from '../async-state.js';
import { icon } from '../_vendored/icons/icons.js';

const LIST_PATH = '/api/package-sync';

let listed = false;

function el(id) {
  return document.getElementById(id);
}

function stateChip(row) {
  if (row.state === 'current') return chip('up to date', 'neutral');
  if (row.state === 'behind') return chip(row.part + ' behind', row.part === 'major' ? 'danger' : 'attention');
  return chip('version unknown', 'attention');
}

function autoMergeWords(row) {
  if (row.auto_merge === null) return 'auto-merge unknown';
  return row.auto_merge ? 'auto-merge on' : 'auto-merge off';
}

function prWords(pr) {
  if (pr.state === 'open') return 'bump to ' + pr.to + ' waiting';
  if (pr.state === 'none') return 'no bump PR';
  return 'PR unknown: ' + pr.why;
}

function prLink(pr) {
  const a = document.createElement('a');
  a.className = 'icon-button action-row-verb';
  a.dataset.track = 'package-sync.pr';
  a.href = pr.url;
  a.target = '_blank';
  a.rel = 'noopener noreferrer';
  a.innerHTML = icon('external-link');
  a.title = 'Open pull request #' + pr.number;
  a.setAttribute('aria-label', a.title);
  return a;
}

function rowItem(row) {
  const chips = [stateChip(row)];
  if (row.pr.state === 'open') chips.push(chip('PR #' + row.pr.number, 'accent'));
  return actionRow({
    id: row.id + ':' + row.package,
    title: row.name,
    userTitle: true,
    meta: [row.pinned + ' · latest ' + (row.latest || 'unknown'), row.package, autoMergeWords(row), prWords(row.pr),
      row.settings_error].filter(Boolean).join(' · '),
    chips: chips,
    inert: true,
    trailing: row.pr.state === 'open' && row.pr.url ? prLink(row.pr) : null,
  }).li;
}

// One line per package source: its latest release, or why it could not be read.
function sourceLine(pkg) {
  const p = document.createElement('p');
  p.className = 'group-footer';
  p.textContent = pkg.name + ': ' + (pkg.error || 'latest ' + pkg.latest);
  return p;
}

function render(body) {
  const repos = body.repos || [];
  const behind = repos.filter(function (r) { return r.state === 'behind'; }).length;
  const meta = el('packageSyncMeta');
  meta.textContent = behind ? String(behind) : '';
  meta.hidden = !behind;
  el('packageSyncSources').replaceChildren(...(body.packages || []).map(sourceLine));
  el('packageSyncList').replaceChildren(...repos.map(rowItem));
  const footer = el('packageSyncFooter');
  footer.hidden = false;
  footer.textContent = body.prs_read_at
    ? 'Pull requests as GitHub was read at ' +
      new Date(body.prs_read_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) + '.'
    : 'Pull requests are not read yet; Refresh in a minute.';
  const state = el('packageSyncState');
  if (!repos.length) setAsyncState(state, 'empty', { message: 'No repo in the projects folder pins a package.' });
  else setAsyncState(state, 'ready');
}

async function load(refresh) {
  const state = el('packageSyncState');
  if (!listed) setAsyncState(state, 'loading', { message: 'Reading the pinned packages…' });
  try {
    render(await jsonApi(LIST_PATH + (refresh ? '?refresh=1' : ''), { headers: { 'X-Board-View': '1' } }));
    listed = true;
  } catch (exc) {
    if (listed) setAsyncState(state, 'stale', { message: 'Last read failed · showing the previous one' });
    else setAsyncState(state, 'error', { message: 'Could not read the pinned packages.', retry: function () { load(false); } });
  }
}

export function wirePackageSync(card) {
  el('packageSyncBody').innerHTML = '<div class="card-toolbar">' +
    '<button id="packageSyncRefresh" data-track="package-sync.refresh" type="button" class="button-surface git-refresh-btn" ' +
    'aria-label="Read the package versions again">' + icon('refresh-cw') + ' Refresh</button></div>' +
    '<div id="packageSyncState" class="empty-state" role="status" aria-live="polite" hidden></div>' +
    '<div id="packageSyncSources"></div>' +
    '<ul id="packageSyncList" class="card-list action-rows" aria-label="Repos that pin a package"></ul>' +
    '<p id="packageSyncFooter" class="group-footer" hidden></p>';
  el('packageSyncRefresh').addEventListener('click', function () { load(true); });
  card.addEventListener('toggle', function () { if (card.open) load(false); });
  if (card.open) load(false);
}
