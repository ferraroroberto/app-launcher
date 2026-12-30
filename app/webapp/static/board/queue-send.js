/* Send Not planned issues to the chief's queue.
 *
 * Select mode on the Backlog's Not planned bucket (or one row's "Send to
 * queue") opens a sheet that asks which end of the queue, then sends the chief
 * one message through the answers route (POST /api/board/answers), so it gets
 * the same job row, Retry and passkey as an answer:
 *
 *   Queue from the Board (back): repo#N, repo#M
 *
 * The refs keep the order they were picked in. The chief writes the briefs and
 * the plan rows; the Board never writes the plan, so a row leaves Not planned
 * only when the next plan read holds it, and a refused one stays.
 */

import { apiFailToast, toast } from '../api.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { actionRow } from '../widgets/action-rows.js';
import { el } from '../widgets/dom-utils.js';
import { newAnswerKey, rememberJobs } from './answer-jobs.js';
import { renderBoard } from './board.js';

export const QueueEnd = Object.freeze({ BACK: 'back', FRONT: 'front' });

const HINTS = {
  back: 'Behind everything already queued.',
  front: 'Ahead of everything queued, in the order you picked them.',
};

let selecting = false;
// Picked refs, in the order picked.
let picked = [];
// The refs the Not planned bucket shows now.
let shown = [];
// The open sheet: its refs, end, request key and whether it came from Select.
let sheet = null;
let chiefRun = '';
let sending = false;

function byId(id) { return document.getElementById(id); }

export function queueRef(card) {
  return card.repo + '#' + card.number;
}

export function isSelecting() {
  return selecting;
}

// Before each render: a pick whose row is gone (planned meanwhile, or hidden
// by the project filter) is dropped, so only what is on screen is ever sent.
export function syncQueuePicks(backlog) {
  shown = backlog.filter(function (c) { return c.bucket === 'not_planned'; }).map(queueRef);
  picked = picked.filter(function (ref) { return shown.indexOf(ref) !== -1; });
  if (!shown.length) selecting = false;
}

// ------------------------------------------------------------ the bucket

// The caller stamps `dataset.track`: a usage id is a constant at its own site.
function barButton(cls, label, onTap) {
  const button = el('button', cls, label);
  button.type = 'button';
  button.addEventListener('click', onTap);
  return button;
}

// Writes the picks onto the drawn rows and bar in place, so focus stays on the
// control just used. The attributes match what a fresh render would draw.
function paintPicks() {
  document.querySelectorAll('.board-queue-check input').forEach(function (box) {
    const on = picked.indexOf(box.value) !== -1;
    box.toggleAttribute('checked', on);
    box.checked = on;
  });
  const send = document.querySelector('.board-queue-send');
  if (!send) return;
  send.textContent = sendLabel();
  send.disabled = !picked.length;
}

function sendLabel() {
  return picked.length ? 'Send to queue (' + picked.length + ')' : 'Send to queue';
}

function toggle(ref) {
  const at = picked.indexOf(ref);
  if (at === -1) picked.push(ref);
  else picked.splice(at, 1);
  paintPicks();
}

function selectAll() {
  shown.forEach(function (ref) { if (picked.indexOf(ref) === -1) picked.push(ref); });
  paintPicks();
}

// Entering and leaving redraw every row; focus follows onto the new bar.
function setSelecting(on) {
  selecting = on;
  picked = [];
  renderBoard();
  const next = document.querySelector(on ? '.board-queue-all' : '.board-queue-select');
  if (next) next.focus();
}

// The line above the Not planned rows: Select, or Select mode's three actions.
export function queueBar() {
  const bar = el('div', 'board-queue-bar');
  if (!selecting) {
    const select = barButton('button-surface board-queue-select', 'Select', function () { setSelecting(true); });
    select.dataset.track = 'board.queue-select';
    bar.appendChild(select);
    return bar;
  }
  const all = barButton('button-surface board-queue-all', 'Select all', selectAll);
  all.dataset.track = 'board.queue-select-all';
  const send = barButton('button-tint board-queue-send', sendLabel(),
    function () { openQueueSheet(picked.slice(), true); });
  send.dataset.track = 'board.queue-send-picked';
  send.disabled = !picked.length;
  const cancel = barButton('button-surface board-queue-cancel', 'Cancel', function () { setSelecting(false); });
  cancel.dataset.track = 'board.queue-cancel';
  bar.append(all, send, cancel);
  return bar;
}

// A Backlog row's "Send to queue" menu item, shown on a Not planned row only.
export function queueMenuItem(card) {
  return {
    dataset: { item: 'board-issue-queue' }, glyph: 'send-horizontal',
    label: 'Send to queue', ariaLabel: 'Send issue #' + card.number + ' to the queue',
    hidden: card.bucket !== 'not_planned',
    onTap: function () { openQueueSheet([queueRef(card)], false); },
  };
}

// A Not planned row in Select mode: a checkbox, and the whole row toggles it.
export function pickRow(card, chips) {
  const ref = queueRef(card);
  const row = actionRow({
    className: 'board-item board-item-issue board-item-pick',
    title: card.title || '',
    meta: [card.repo, '#' + card.number].join(' '),
    chips: chips,
    inert: true,
  });
  const box = document.createElement('input');
  box.type = 'checkbox';
  box.className = 'board-queue-box';
  box.value = ref;
  box.dataset.track = 'board.queue-pick';
  box.setAttribute('aria-label', 'Select ' + ref + ': ' + (card.title || ''));
  box.toggleAttribute('checked', picked.indexOf(ref) !== -1);
  box.addEventListener('change', function () { toggle(ref); });
  const label = el('label', 'board-queue-check');
  label.appendChild(box);
  row.li.insertBefore(label, row.li.firstChild);
  row.main.addEventListener('click', function () { toggle(ref); });
  return row.li;
}

// ------------------------------------------------------------ the sheet

function paintSheet() {
  byId('boardQueueDialog').querySelectorAll('.segmented-item').forEach(function (b) {
    b.setAttribute('aria-pressed', String(b.dataset.value === sheet.end));
  });
  byId('boardQueueHint').textContent = HINTS[sheet.end];
  const note = byId('boardQueueNote');
  const why = chiefRun === 'running' ? ''
    : chiefRun === 'unknown' ? 'Chief status unknown: session-host unreachable.' : 'Chief not running.';
  note.textContent = why;
  note.hidden = !why;
  byId('boardQueueSend').disabled = !!why || sending;
}

// Each Board read: an open sheet follows whether the chief runs.
export function syncQueueSheet(run) {
  chiefRun = run || '';
  if (sheet && byId('boardQueueDialog').open) paintSheet();
}

export function openQueueSheet(refs, fromSelect) {
  const dialog = byId('boardQueueDialog');
  if (!refs.length || dialog.open) return;
  sheet = { refs: refs, end: QueueEnd.BACK, key: newAnswerKey(), fromSelect: fromSelect };
  byId('boardQueueList').textContent = refs.join('\n');
  paintSheet();
  dialog.showModal();
}

async function send() {
  if (!sheet || sending || chiefRun !== 'running') return;
  const out = sheet;
  sending = true;
  paintSheet();
  try {
    const res = await terminalJsonApi('/api/board/answers', {
      method: 'POST',
      body: {
        owner: [],
        chief: {
          key: out.key,
          head: 'Queue from the Board (' + out.end + '): ' + out.refs.join(', '),
          owner_heading: '',
          owner_lines: [],
          also: '',
        },
      },
    });
    rememberJobs((res && res.jobs) || []);
    byId('boardQueueDialog').close();
    toast('Sending to the chief, ' + out.end + ' of the queue: ' + out.refs.join(', '), 'good',
      { icon: 'send-horizontal' });
    if (out.fromSelect) setSelecting(false);
    else renderBoard();
  } catch (exc) {
    apiFailToast('Not sent', exc);
  } finally {
    sending = false;
    if (byId('boardQueueDialog').open) paintSheet();
  }
}

export function wireQueueSend() {
  const dialog = byId('boardQueueDialog');
  if (!dialog) return;
  byId('boardQueueClose').addEventListener('click', function () { dialog.close(); });
  // A tap on the backdrop lands on the <dialog> itself, outside the card.
  dialog.addEventListener('click', function (ev) { if (ev.target === dialog) dialog.close(); });
  dialog.querySelectorAll('.segmented-item').forEach(function (b) {
    b.addEventListener('click', function () {
      if (!sheet || sheet.end === b.dataset.value) return;
      // Another end is another message, so it needs its own key.
      sheet.end = b.dataset.value;
      sheet.key = newAnswerKey();
      paintSheet();
    });
  });
  byId('boardQueueSend').addEventListener('click', send);
}
