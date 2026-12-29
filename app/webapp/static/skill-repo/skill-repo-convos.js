/* Life OS conversation search and sheet.
 *
 * The skills field searches conversations too: from
 * CONVO_MIN_QUERY characters, after the debounce, the matches show as a
 * second group under the skills. A skill's ⋮ Conversations narrows the group
 * to that skill's own list, newest first (the chip in the field); the chip's
 * ✕ widens it to every skill. A search runs only on typing: the text a
 * reload restores filters the skills alone.
 *
 * The controls sit on one line: the field, the sort pill (while a list is on
 * screen) and the model pill, which is the shared launch toolbar's. The rows
 * are convo-list.js, the sheet a row opens convo-sheet.js, and
 * the Archived and System folds convo-folds.js.
 */

import { els, state } from '../state.js';
import { jsonApi, logPollFailure } from '../api.js';
import { setAsyncState } from '../widgets/async-state.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { openConvoViewer, wireConvoViewer } from './skill-repo-viewer.js';
import { compareSkills, launchSkill, skillAvatar, skillsFilter, wireSheet } from './skill-repo.js';
import {
  hideArchived, hideSystem, loadArchived, renderSystem, systemRowFor,
} from './convo-folds.js';
import { renderConvoList } from './convo-list.js';
import { liveConversationIds, setLiveNowView } from './live-now.js';
import {
  adoptShownRow, openCapture, openConvoSheet, repaintDockedSheet, wireConvoSheet,
} from './convo-sheet.js';
import { isDocked } from './convo-pane.js';
import { convoId } from './convo-text.js';

// The group's mode: 'off' (hidden), 'browse' (one skill's index, nothing
// typed), 'search' (ranked hits, within the scope if there is one), or
// 'notice' (a ?convo= link that could not resolve, saying so).
let convoMode = 'off';
// The skill the group is narrowed to ({ id, name }), or null for every skill.
let convoScope = null;
// The rows on screen, as the server sent them (so a date re-sort of search
// hits can return to relevance without a refetch) and as rendered.
let convoSourceRows = [];
let convoRows = [];
let convoQueryTimer = null;
// Bumped by every read and by switching the group off, so an answer that
// lands after the field or scope moved on is dropped.
let convoSeq = 0;
// One letter matches nearly everything: the search starts at two.
const CONVO_MIN_QUERY = 2;

// The ordering applied to *search* results — 'relevance' (the server's rank
// order) until the user picks another, and reset to it whenever the search
// ends. Deliberately not persisted: the browse list keeps its own remembered
// date sort in state.lifeOsConvoSort.
let convoSearchSort = 'relevance';

function fieldQuery() {
  return els.lifeOsFilterInput ? els.lifeOsFilterInput.value.trim() : '';
}

// Whatever the field and the scope now ask for. Resolves to the rows
// rendered (a ?convo= link resolves against them), or null.
function refreshConvos() {
  window.clearTimeout(convoQueryTimer);
  const query = fieldQuery();
  if (query.length >= CONVO_MIN_QUERY) return runConvoSearch(query);
  // Nothing (or one letter) typed: the search's transient order goes, and
  // the group falls back to the skill's own list, or steps aside.
  convoSearchSort = 'relevance';
  if (convoScope) return loadConvos();
  setConvoMode('off');
  return Promise.resolve(null);
}

// Reruns the current browse/search read only while the group shows one —
// the Conversations half of skill-repo.js's refreshAfterLogChange (the browse
// file list is the other half, in skill-repo-content.js).
export function refreshConvosIfShowing() {
  if (convoMode === 'browse' || convoMode === 'search') return refreshConvos();
  return Promise.resolve(null);
}

function onFieldInput() {
  syncFieldClear();
  window.clearTimeout(convoQueryTimer);
  convoQueryTimer = window.setTimeout(refreshConvos, 250);
}

// The ✕ shows only while the field holds text (the text a reload restores
// included, so wireConvoSearch syncs it once up front).
function syncFieldClear() {
  els.lifeOsFilterClear.hidden = els.lifeOsFilterInput.value === '';
}

function setConvoMode(mode) {
  convoMode = mode;
  if (mode !== 'browse' && mode !== 'search') { hideArchived(); hideSystem(); }
  if (mode === 'off') {
    convoSeq += 1;
    convoSourceRows = [];
    convoRows = [];
    els.lifeOsConvoList.replaceChildren();
    setAsyncState(els.lifeOsConvoState, 'ready');
  }
  syncConvoGroup();
}

// The field's chip, the group, and the Skills group beside it. Narrowed to
// one skill, the group is that skill's list, so the other skills step aside.
function syncConvoGroup() {
  els.lifeOsConvoGroup.hidden = convoMode === 'off';
  const card = els.lifeOsList.closest('.lifeos-list-card');
  if (card) {
    card.classList.toggle('is-convo-scoped', !!convoScope);
    // With the group under it, "Skills (0)" says what the no-match block
    // would, and the block would push the conversations off the screen.
    card.classList.toggle('is-convo-on', convoMode !== 'off');
  }
  els.lifeOsConvoScope.hidden = !convoScope;
  if (convoScope) {
    els.lifeOsConvoScopeName.textContent = convoScope.name;
    els.lifeOsConvoScope.setAttribute('aria-label',
      'Showing ' + convoScope.name + ' only. Remove to search every skill');
  }
  setLiveNowView(convoScope, convoMode === 'search');
  syncSkillsHead();
  syncConvoSort();
  syncStartNew();
}

// Start new shows whenever the Conversations group does: browse mode
// (a skill's own list, always narrowed) and search mode, hits or none. It is
// the way out of a search that found nothing. Narrowed to a skill it names
// that skill; spanning every skill (search only) it opens the picker. With the
// group off, the skill row and its kebab already start a new conversation.
function syncStartNew() {
  const btn = els.lifeOsConvoStartNew;
  if (!btn) return;
  btn.hidden = convoMode === 'off';
  if (btn.hidden) return;
  // One name for both cases; the popup hint is the only thing that differs.
  if (convoScope) btn.removeAttribute('aria-haspopup');
  else btn.setAttribute('aria-haspopup', 'dialog');
}

// Start new through the kebab's path (skill-repo.js's launchSkill), so the
// toolbar's model, Detached and the terminal size apply exactly as there. The
// search text is not sent: it only narrows what the owner is looking for.
function startNewFromSearch() {
  if (convoScope) {
    const skill = (state.lifeOsSkills || []).find(function (s) {
      return s.id === convoScope.id;
    }) || { id: convoScope.id, name: convoScope.name };
    launchSkill(skill);
    return;
  }
  openStartPicker();
}

function openStartPicker() {
  const d = els.lifeOsStartPicker;
  if (!d) return;
  const list = els.lifeOsStartPickerList;
  list.replaceChildren.apply(list, state.lifeOsSkills.slice().sort(compareSkills).map(
    function (s) {
      const row = document.createElement('button');
      row.dataset.track = 'life-os.start-pick';
      row.type = 'button';
      row.className = 'settings-row lifeos-start-pick';
      row.dataset.id = s.id;
      row.setAttribute('aria-label', 'Start a new conversation with ' + s.name);
      const label = document.createElement('span');
      label.className = 'settings-row-label';
      label.textContent = s.name;
      row.appendChild(skillAvatar(s, false));
      row.appendChild(label);
      row.addEventListener('click', function () {
        d.close();
        launchSkill(s);
      });
      return row;
    }));
  if (!d.open) d.showModal();
}

// "Skills (n)" heads the skill rows only while another group shows beside them
// (Live now above, Conversations under), so each reads as its own. Exported: skill-repo.js's
// skills-name filter re-syncs the count on every keystroke, since filtering
// the list changes how many rows are shown.
export function syncSkillsHead() {
  const head = els.lifeOsSkillsHead;
  if (!head) return;
  const alone = convoMode === 'off' && (!els.lifeOsLiveGroup || els.lifeOsLiveGroup.hidden);
  head.hidden = alone || !!convoScope;
  if (head.hidden) return;
  const shown = els.lifeOsList.querySelectorAll(':scope > li.lifeos-item:not([hidden])').length;
  els.lifeOsSkillsCount.textContent = '(' + shown + ')';
}

// A collapsed Skills card would hide the group it holds.
function revealSkillsCard() {
  const card = els.lifeOsList && els.lifeOsList.closest('details');
  if (card && !card.open) card.open = true;
}

// The group's lifecycle states through the shared helper: a glyph,
// one line, and at most one Retry, never a blank group and never a toast.
const CONVO_STATE_GLYPH = {
  loading: 'hourglass',
  empty: 'messages-square',
  error: 'triangle-alert',
};

function showConvoState(kind, message, retry) {
  // No rows on screen means none to re-sort: a sort change must not bring
  // back the list this state replaced.
  convoSourceRows = [];
  convoRows = [];
  els.lifeOsConvoList.replaceChildren();
  els.lifeOsConvoCount.textContent = '';
  setAsyncState(els.lifeOsConvoState, kind,
    { message: message, glyph: CONVO_STATE_GLYPH[kind], retry: retry });
  syncConvoSort();
}

// The read behind what the group shows: one skill's index, or a search.
function convoListUrl(scope, query) {
  if (!query) return '/api/skill-repo/skills/' + encodeURIComponent(scope.id) + '/conversations';
  return '/api/skill-repo/conversations/search?q=' + encodeURIComponent(query) +
    (scope ? '&skill=' + encodeURIComponent(scope.id) : '');
}

// One skill's index — the no-query view. `available: false` means the
// indexer simply hasn't digested this skill yet; that's an honest empty
// state, not an error. Resolves to the rows it rendered, or null.
async function loadConvos() {
  const scope = convoScope;
  if (!scope) return null;
  const mine = ++convoSeq;
  setConvoMode('browse');
  hideSystem();
  loadArchived('', scope.id);
  showConvoState('loading', 'Reading conversations…');
  try {
    const body = await jsonApi(convoListUrl(scope, ''));
    if (mine !== convoSeq) return null;     // the field or scope moved on
    if (!body.available) {
      showConvoState('empty', 'No conversation index yet for this skill.');
      return null;
    }
    const rows = body.conversations || [];
    renderConvoRows(rows);
    renderSystem(body.system || [], true);
    return rows;
  } catch (exc) {
    if (mine !== convoSeq) return null;
    showConvoState('error', convoFailure(exc), refreshConvos);
    return null;
  }
}

// Ranked search across every skill (or the scope). The server owns the
// ranking; a missing CLI or database comes back as available:false with a
// short reason, which reads as "search unavailable" — never an error toast.
// The skills group above keeps working whatever this says.
async function runConvoSearch(query) {
  const scope = convoScope;
  const mine = ++convoSeq;
  setConvoMode('search');
  hideSystem();
  loadArchived(query, scope ? scope.id : '');
  showConvoState('loading', 'Searching conversations…');
  try {
    const body = await jsonApi(convoListUrl(scope, query));
    if (mine !== convoSeq) return null;
    if (!body.available) {
      showConvoState('error', 'Search unavailable — ' + (body.reason || 'try again later.'));
      return null;
    }
    const rows = body.results || [];
    // The bot chats the search matched show under System even when no
    // conversation of the owner's did.
    renderSystem(body.system || [], !!scope);
    if (!rows.length) {
      showConvoState('empty', 'Nothing matched “' + query + '”.');
      return null;
    }
    renderConvoRows(rows);
    return rows;
  } catch (exc) {
    if (mine !== convoSeq) return null;
    showConvoState('error', convoFailure(exc), refreshConvos);
    return null;
  }
}

// The content endpoints are Tailscale + passkey gated — say that plainly
// rather than leaking a status code onto the phone.
function convoFailure(exc) {
  if (exc && exc.status === 403) {
    return 'Conversations are Tailscale-only (and passkey-gated). Open the ' +
      'launcher over your Tailscale URL on an enrolled device.';
  }
  return 'Could not load conversations.';
}

// A skill's ⋮ Conversations: the field, emptied, narrowed to that skill, its
// list newest first. Resolves to the rows once loaded (null otherwise),
// which is what a ?convo= link resolves against. `quiet` (the link) leaves
// the keyboard down.
export function openConvos(skill, opts) {
  if (!els.lifeOsConvoGroup || !skill) return Promise.resolve(null);
  convoScope = { id: skill.id, name: skill.name };
  revealSkillsCard();
  // set() goes through the field's input event, which schedules a debounced
  // refresh; refreshConvos() runs it now and drops that timer.
  skillsFilter.set('');
  const loaded = refreshConvos();
  if (!(opts && opts.quiet)) els.lifeOsFilterInput.focus();
  return loaded;
}

// A ?convo= link for a skill that is gone: say so in the group.
function showConvoNotice(message) {
  revealSkillsCard();
  convoSeq += 1;
  convoScope = null;
  setConvoMode('notice');
  showConvoState('error', message);
}

// ------------------------------------------------- sort
//
// Orderings over rows already on the client, so a change costs no round
// trip. The browse list and the search results land here with *different*
// defaults: browsing defaults to a date sort, while a search
// defaults to 'relevance' — the server's FTS5 rank order, which the client's
// only job is not to destroy.
//
// 'interaction' (Recent) is the browse default, because
// `last_interaction` is the capture file's mtime, which Life OS moves
// forward whenever a resumed session appends turns, so the conversation you
// were last in floats to the top. 'created' is the date-stamped filename
// order the index is written in.

const CONVO_SORTS = ['relevance', 'interaction', 'created'];

// The ordering in force for whatever is on screen right now.
function activeConvoSort() {
  return convoMode === 'search' ? convoSearchSort : state.lifeOsConvoSort;
}

// Which date leads each row. In relevance order neither date drives the
// list, so the remembered browse preference still decides the display.
function convoDateSort() {
  const mode = activeConvoSort();
  return mode === 'relevance' ? state.lifeOsConvoSort : mode;
}

function sortedConvoRows(rows) {
  const mode = activeConvoSort();
  // Relevance is the server's own order — pass it through untouched.
  if (mode === 'relevance') return rows.slice();
  const key = mode === 'created' ? 'date' : 'last_interaction';
  return rows.slice().sort(function (a, b) {
    // A server too old to send `last_interaction` (or a row whose capture
    // could not be stat'd) degrades to the creation date rather than sorting
    // as the empty string and sinking to the bottom.
    const av = String(a[key] || a.date || '');
    const bv = String(b[key] || b.date || '');
    if (av !== bv) return av < bv ? 1 : -1;   // ISO dates: lexical == chronological
    // Same day: the date-stamped filename carries the time too, so it is the
    // stable tie-break — without it, equal rows could shuffle on re-render.
    return String(b.file || '').localeCompare(String(a.file || ''));
  });
}

const SORT_NAMES = { relevance: 'Relevance', interaction: 'Recent', created: 'Created' };

const sortMenu = createRowMenu({ className: 'project-menu lifeos-menu lifeos-sort-menu' });

// The sort pill shows while the group lists conversations (it stays through a
// search's loading, so the line never jumps). It names the order in force; its
// menu ticks it, and offers Relevance only while searching.
function syncConvoSort() {
  const pill = els.lifeOsConvoSort;
  if (!pill) return;
  const mode = activeConvoSort();
  pill.hidden = convoMode !== 'browse' && convoMode !== 'search';
  if (pill.hidden) sortMenu.close();
  pill.dataset.sort = mode;
  pill.querySelector('.lifeos-pill-word').textContent = SORT_NAMES[mode];
  pill.setAttribute('aria-label', 'Sort: ' + SORT_NAMES[mode]);
  sortMenu.attach('sort', pill, CONVO_SORTS.map(function (sort) {
    const dataset = { item: 'lifeos-sort-' + sort, track: 'life-sort.' + sort };
    if (sort === mode) dataset.current = 'true';
    return {
      dataset: dataset, label: SORT_NAMES[sort],
      ariaLabel: SORT_NAMES[sort] + (sort === mode ? ', current' : ''),
      hidden: sort === 'relevance' && convoMode !== 'search',
      onTap: function () { setConvoSort(sort); },
    };
  }), { header: 'Sort by' }).dataset.surface = 'lifeos.sort-menu';
}

function setConvoSort(mode) {
  if (CONVO_SORTS.indexOf(mode) === -1) return;
  if (convoMode === 'search') {
    // Search orderings are transient: the end of the search restores the
    // browse default, so a date ordering of the hits never sticks.
    convoSearchSort = mode;
  } else {
    if (mode === 'relevance') return;   // browsing has no rank to restore
    state.lifeOsConvoSort = mode;
    localStorage.setItem('launcher.lifeOsConvoSort', state.lifeOsConvoSort);
  }
  // Re-order what is already on screen; a refetch would return the same rows.
  // Re-sorting from the *server's* order, not the rendered one, is what makes
  // relevance reachable again after a date sort.
  if (convoSourceRows.length) renderConvoRows(convoSourceRows);
  else syncConvoSort();
}

function renderConvoRows(rows) {
  setAsyncState(els.lifeOsConvoState, 'ready');
  convoSourceRows = adoptShownRow(rows.slice());
  convoRows = sortedConvoRows(convoSourceRows);
  syncConvoSort();
  if (!convoRows.length) {
    showConvoState('empty', 'No conversations yet.');
    return;
  }
  // A conversation that is running is under Live now, not down here again.
  const live = liveConversationIds();
  const listed = convoRows.filter(function (r) { return !live.has(String(r.sid || '').toLowerCase()); });
  els.lifeOsConvoCount.textContent = '(' + listed.length + ')';
  const mode = activeConvoSort();
  renderConvoList(listed, {
    scoped: !!convoScope, created: convoDateSort() === 'created',
    byRank: mode === 'relevance', sortName: SORT_NAMES[mode],
  });
  repaintDockedSheet();
}

// Redraw the rows on screen after one of them changed (a pin).
export function rerenderConvos() {
  if (convoSourceRows.length) renderConvoRows(convoSourceRows);
}

// Read the list on screen again in place, for its status marks: when the tab
// is opened again and after a resume, never on a timer. A failed read leaves
// the rows but not their marks, which would no longer be known.
export async function refreshLiveMarks() {
  if (!convoSourceRows.length) return;
  const mine = convoSeq;
  const query = convoMode === 'search' ? fieldQuery() : '';
  let rows = null;
  try {
    const body = await jsonApi(convoListUrl(convoScope, query));
    if (body.available) rows = body.conversations || body.results;
  } catch (exc) {
    logPollFailure('Life OS conversations refresh failed', exc);
  }
  if (mine !== convoSeq) return;
  // Only the marks are taken: a pin or a rename made meanwhile stands.
  const read = new Map((rows || []).map(function (r) { return [convoId(r), r]; }));
  convoSourceRows.forEach(function (r) {
    const now = read.get(convoId(r)) || {};
    r.live = now.live || 'unknown';
    r.live_sessions = now.live_sessions;
  });
  rerenderConvos();
}

// Read the list on screen again and redraw it whole, with no loading line: a
// session started, ended or was renamed, so a conversation may be new, back
// from Live now or retitled. A failed read keeps what is there.
export async function reloadConvosQuietly() {
  if (convoMode !== 'browse' && convoMode !== 'search') return;
  if (!convoSourceRows.length) return;
  const mine = convoSeq;
  const query = convoMode === 'search' ? fieldQuery() : '';
  rerenderConvos();
  try {
    const body = await jsonApi(convoListUrl(convoScope, query));
    const rows = body.available ? (body.conversations || body.results) : null;
    if (rows && mine === convoSeq) renderConvoRows(rows);
  } catch (exc) {
    logPollFailure('Life OS conversations refresh failed', exc);
  }
}

// Open one capture from a ?convo= link: the field narrowed to its
// skill, then the conversation sheet and the reader over it, the same
// layering a tap builds. The sheet needs the full row, so the link resolves
// through the skill's index; anything that doesn't resolve says so in the
// Conversations group.
export async function openConvoByLink(skillId, file) {
  const skill = (state.lifeOsSkills || []).find(function (s) {
    return s.id === skillId;
  });
  if (!skill) {
    showConvoNotice(
      'This link is for the skill “' + skillId + '”, which Life OS no longer lists.');
    return;
  }
  const rows = await openConvos(skill, { quiet: true });
  if (!rows || !convoScope || convoScope.id !== skill.id) return;
  const row = rows.find(function (r) { return r.file === file; });
  // A bot chat is not in the list, but its link still reads it.
  const bot = !row && systemRowFor(file);
  if (bot) {
    if (bot.path) openConvoViewer(bot, openCapture);
    return;
  }
  if (!row) {
    showConvoState('error',
      'This link no longer matches a conversation — it may have been renamed or deleted.');
    return;
  }
  openConvoSheet(row);
  // The docked pane already shows the transcript.
  if (row.path && !isDocked()) openConvoViewer(row, openCapture);
}

// A phone's field, and the narrow list pane's (lifeos.css has the same
// query), is too short for the full placeholder.
function wirePlaceholder() {
  const field = els.lifeOsFilterInput;
  const full = field.placeholder;
  const narrow = window.matchMedia(
    '(max-width: 520px), (min-width: 1100px) and (max-width: 1599px) and (pointer: fine)');
  const sync = function () { field.placeholder = narrow.matches ? 'Search' : full; };
  narrow.addEventListener('change', sync);
  sync();
}

// Every DOM wire for the search field, its chip/sort/start-new controls, the
// start picker and the conversation sheet + reader. skill-repo.js's wireLifeOs
// calls this once, keeping itself the thin entry point.
export function wireConvoSearch() {
  if (els.lifeOsFilterInput && els.lifeOsConvoGroup) {
    els.lifeOsFilterInput.addEventListener('input', onFieldInput);
    syncFieldClear();
    els.lifeOsFilterClear.addEventListener('click', function () {
      // Inside the field's <label>: the tap would also focus the box, so it
      // does that once here. set('') goes through the input event, the same
      // path as deleting the text by hand: the skills filter, the stored
      // text and the debounced search all follow; refreshConvos() runs the
      // search's end now instead of after the debounce.
      skillsFilter.set('');
      refreshConvos();
      els.lifeOsFilterInput.focus();
    });
    els.lifeOsConvoScope.addEventListener('click', function (ev) {
      // Inside the field's <label>: the tap would also focus the box, which
      // is where it should land anyway, so it does that once, here.
      ev.preventDefault();
      convoScope = null;
      refreshConvos();
      els.lifeOsFilterInput.focus();
    });
    wirePlaceholder();
  }
  if (els.lifeOsConvoStartNew) {
    els.lifeOsConvoStartNew.addEventListener('click', startNewFromSearch);
  }
  wireSheet(els.lifeOsStartPicker,
    [els.lifeOsStartPickerClose, els.lifeOsStartPickerDone]);
  wireConvoSheet();
  wireConvoViewer();
}
