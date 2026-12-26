/* The Board's "Leftover worktrees" card: the lane worktrees that still hold
 * work, or that the sweep could not judge, for the owner to decide.
 *
 * GET /api/board/worktrees follows a Board read, at most every POLL_MS, and
 * the Board's ↻ asks for a re-read. Only `state: "ok"` makes the
 * count mean anything: an unread, unavailable or failed sweep shows "—" and
 * says why, never zero. A row's tap opens its changes; Keep and Remove sit in
 * its ⋮ menu, whose header says why the tree is still here. Both are passkey-gated and send the row's
 * `mark`, so a tree that changed since it was drawn is refused, not removed.
 * The card is absent on an instance that never sweeps (`state: "off"`).
 */

import { apiFailToast, jsonApi, toast } from '../api.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { confirmDialog } from '../widgets/confirm-dialog.js';
import { openChanges } from '../changes/changes-overlay.js';
import { chip } from '../widgets/glance.js';
import { ACTION_ROW_MENU, actionRow } from '../widgets/action-rows.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { el } from '../widgets/dom-utils.js';
import { plural, shortDate } from '../shared/format.js';
import { startPoll } from '../_vendored/data/poll/poll.js';

const POLL_MS = 15 * 1000;
// A removal ends in seconds; this keeps its "Removing…" current while one runs.
const JOB_POLL_MS = 2000;

const worktreeMenu = createRowMenu({ className: 'project-menu', placement: ACTION_ROW_MENU });

// The last list read; null before the first.
let section = null;
let readAt = 0;
let inFlight = false;
// Bumped by every Keep or Remove, so a read issued before one is dropped.
let edits = 0;
let wired = false;
// Rows with a Keep or Remove still on its way.
const busy = new Set();
let drawn = '';
let follow = null;

// The removal job the server runs for a row: `removing`, or how it ended (`kept`, `failed`).
function job(item) {
  return (section && section.removals && section.removals[item.id]) || null;
}

function removing() {
  return !!section && Object.values(section.removals || {}).some(function (j) { return j.outcome === 'removing'; });
}

function day(iso) {
  const d = iso ? new Date(iso) : null;
  if (!d || isNaN(d.getTime())) return '';
  const two = function (n) { return String(n).padStart(2, '0'); };
  return shortDate(d.getFullYear() + '-' + two(d.getMonth() + 1) + '-' + two(d.getDate()));
}

function label(item) {
  return item.number == null ? item.name : item.repo + ', #' + item.number;
}

function holds(item) {
  if (item.files == null) return 'Contents unknown';
  const parts = [];
  if (item.files > 0) parts.push(plural(item.files, 'file changed', 'files changed'));
  if (item.unpushed > 0) parts.push(plural(item.unpushed, 'unpushed commit', 'unpushed commits'));
  else if (item.ahead > 0) parts.push(plural(item.ahead, 'commit not merged', 'commits not merged'));
  if (item.unpushed == null) parts.push('commits unknown');
  return parts.join(', ') || 'No uncommitted or unpushed work';
}

function why(item) {
  let issue = 'No issue';
  if (item.number != null) {
    if (item.issue === 'closed') issue = ('Issue closed ' + day(item.closed_at)).trim();
    else issue = item.issue === 'open' ? 'Issue open' : 'Issue state unknown';
  }
  if (item.number == null) {
    const touched = day(item.last_touched);
    return issue + ', ' + (touched ? 'last touched ' + touched : 'last change unknown');
  }
  if (item.unpushed == null || item.ahead == null) return issue + ', push state unknown';
  if (item.unpushed >= item.ahead) return issue + ', nothing pushed';
  return issue + (item.unpushed === 0 ? ', pushed but not merged' : ', only partly pushed');
}

// What the second tap would destroy, said before it does.
function lossText(item) {
  if (item.files == null) return 'What this worktree holds could not be read. Everything in it is lost.';
  const lines = [];
  if (item.files > 0) lines.push('Lost for good: ' + plural(item.files, 'changed file', 'changed files') + ', never committed.');
  const commits = plural(item.unpushed, 'unpushed commit', 'unpushed commits');
  if (item.unpushed == null) lines.push('Unpushed commits could not be counted.');
  else if (item.unpushed > 0 && item.branch) lines.push(commits + ' will then exist only on the local branch ' + item.branch + '.');
  else if (item.unpushed > 0) lines.push('Lost: ' + commits + ' that no branch holds.');
  if (!lines.length) lines.push('It has no uncommitted files or unpushed commits.');
  lines.push('The folder is deleted, ignored files included.');
  return lines.join('\n');
}

async function decide(item, action, failure, done) {
  if (busy.has(item.id)) return;
  busy.add(item.id);
  paint();
  try {
    const res = await terminalJsonApi('/api/board/worktrees/' + encodeURIComponent(item.id) + '/' + action, {
      method: 'POST', body: { mark: item.mark },
    });
    edits += 1;
    section = res;
    // A Remove only starts a job; its outcome is announced when the list reports it.
    if (done) toast(done, 'good', { icon: 'circle-check' });
    else if (follow) follow.kick();
  } catch (exc) {
    apiFailToast(failure, exc);
    readAt = 0;   // the row may have changed: the next read fetches it again
  } finally {
    busy.delete(item.id);
    paint();
  }
}

async function confirmRemove(item) {
  const ok = await confirmDialog({
    title: 'Remove ' + label(item) + '?', message: lossText(item), action: 'Remove worktree', tone: 'danger',
  });
  if (ok) decide(item, 'remove', 'Couldn’t start the removal', null);
}

function menuItems(item, locked) {
  const items = [];
  if (item.can_view) {
    items.push({ label: 'See changes', glyph: 'file-text', disabled: locked,
      dataset: { item: 'worktree-changes', track: 'board.worktree-changes' }, onTap: function () { view(item); } });
  }
  if (item.mark) {
    items.push({ label: 'Keep', glyph: 'pin', disabled: locked,
      dataset: { item: 'worktree-keep', track: 'board.worktree-keep' },
      onTap: function () { decide(item, 'keep', 'Couldn’t keep it', 'Kept. It returns if it changes'); } });
  }
  if (item.can_remove) {
    items.push({ label: 'Remove', glyph: 'trash-2', danger: true, disabled: locked,
      dataset: { item: 'worktree-remove', track: 'board.worktree-remove' }, onTap: function () { confirmRemove(item); } });
  }
  return items;
}

function view(item) {
  const base = '/api/board/worktrees/' + encodeURIComponent(item.id) + '/changes';
  openChanges({ id: item.id, name: label(item), base: base });
}

function row(item) {
  const ended = job(item) && job(item).outcome !== 'removing' ? job(item) : null;
  const running = !!job(item) && !ended;
  const locked = busy.has(item.id) || running;
  const chips = [];
  if (item.state === 'unknown') chips.push(chip('Unknown', 'attention', 'board-worktree-unknown'));
  if (running) chips.push(chip('Removing…', 'accent', 'board-worktree-removing'));
  const items = menuItems(item, locked);
  const name = label(item);
  const r = actionRow({
    id: item.id,
    className: 'board-worktree',
    title: name,
    meta: ended ? ended.message : holds(item),
    chips: chips,
    metaSplit: true,
    label: 'See the changes in ' + name,
    onMain: function () { view(item); },
    inert: !item.can_view || locked,
    kebabClass: 'board-worktree-kebab',
    kebabLabel: items.length ? 'Actions for ' + name : null,
  });
  if (item.can_view && !locked) r.main.dataset.track = 'board.worktree-changes';
  if (ended) {
    const said = r.meta.querySelector('.action-row-meta-text');
    said.classList.add('board-worktree-outcome');
    said.setAttribute('role', 'status');
    said.title = ended.message;
  }
  if (r.kebab) {
    const menu = worktreeMenu.attach('worktree:' + item.id, r.kebab, items, {
      header: [why(item), item.why].filter(Boolean).join('. '),
    });
    menu.dataset.surface = 'board.worktree-menu';
  }
  return r.li;
}

// The line under the rows: why the list cannot be trusted, or what it hides.
function footText() {
  if (section.state === 'unavailable') return 'Worktrees unavailable. ' + section.reason;
  if (section.state === 'unknown') return 'Worktrees unknown. ' + section.reason;
  if (section.state === 'unread') return 'Not checked yet.';
  const kept = section.kept
    ? plural(section.kept, 'kept one is', 'kept ones are') + ' hidden until it changes.' : '';
  const last = section.last_removal ? section.last_removal.message + ' ' : '';
  if (!section.items.length) return (last + 'Nothing left to decide. ' + kept).trim();
  return (last + kept).trim();
}

function paint() {
  const root = document.getElementById('boardWorktrees');
  if (!root) return;
  root.hidden = !section || section.state === 'off';
  if (root.hidden) return;
  const signature = JSON.stringify([section.state, section.reason, section.items, section.kept, section.removals, section.last_removal, Array.from(busy)]);
  if (signature === drawn) return;
  drawn = signature;
  const ok = section.state === 'ok';
  root.dataset.state = section.state;
  root.querySelector('.board-worktrees-count').textContent = ok ? String(section.items.length) : '—';
  root.querySelector('.board-worktrees-list').replaceChildren.apply(
    root.querySelector('.board-worktrees-list'), ok ? section.items.map(row) : []);
  worktreeMenu.endRender();
  const line = root.querySelector('.board-worktrees-line');
  line.textContent = footText();
  line.hidden = !line.textContent;
}

async function read(refresh) {
  const issued = edits;
  inFlight = true;
  readAt = Date.now();
  let next;
  try {
    next = await jsonApi('/api/board/worktrees' + (refresh ? '?refresh=1' : ''));
  } catch (_exc) {
    // An instance known never to sweep stays without the card.
    next = section && section.state === 'off' ? section
      : { state: 'unknown', reason: 'The webapp did not answer.', items: [], kept: 0 };
  } finally {
    inFlight = false;
  }
  if (issued !== edits) return;
  announce(section, next);
  section = next;
  paint();
  if (follow && removing()) follow.kick();
}

// Say once what a removal that was running has come to.
function announce(before, after) {
  if (!before || !before.removals) return;
  Object.keys(before.removals).forEach(function (id) {
    if (before.removals[id].outcome !== 'removing') return;
    const now = after.removals && after.removals[id];
    if (now && now.outcome === 'removing') return;
    // A refusal already reads in place on its row; only a success needs saying.
    if (!now) toast(after.last_removal ? after.last_removal.message : 'Worktree removed', 'good', { icon: 'circle-check' });
  });
}

// Called after each Board read; the first call also hears the Board's ↻.
export function pollWorktrees() {
  if (!wired) {
    wired = true;
    const refresh = document.getElementById('boardRefresh');
    if (refresh) refresh.addEventListener('click', function () { read(true); });
    follow = startPoll(function () { return read(false); }, JOB_POLL_MS, { activeWhile: removing });
  }
  if (inFlight || Date.now() - readAt < POLL_MS) return;
  read(false);
}
