/* The Board's "Since you last looked" card: the chief's journal, new entries
 * first.
 *
 * GET /api/board/chief-journal serves the entries newest first, each flagged
 * `new` against Roberto's last look; the chief is the journal's only writer, so
 * the card only reads. The last look moves when he sends the chief a message
 * from the Board, submits the answer sheet, or has simply had the card on
 * screen for JOURNAL_DWELL_MS: journal-look.js stamps it on the server (every
 * device agrees). A message or answer re-reads the card at once; a dwell stamp
 * keeps the entries painted until the Board is left, so they do not vanish
 * mid-read, and the next Board open reads "Nothing new since you last looked."
 *
 * Quiet by contract: no journal file keeps the card hidden, a file that
 * cannot be read is one muted line, never a toast. No new entry collapses
 * the card to that one line. The older entries stay in the journal file
 * only. The read rides the Board poll but runs at most every JOURNAL_POLL_MS.
 */

import { jsonApi } from '../api.js';
import { actionRow } from '../widgets/action-rows.js';
import { chip, stateWord } from '../widgets/glance.js';
import { el } from '../widgets/dom-utils.js';
import { agoText } from '../shared/format.js';
import { chevron } from './chief-plan.js';
import { markLooked, onLooked } from './journal-look.js';
import { state } from '../state.js';

const JOURNAL_POLL_MS = 10 * 1000;
// The card must stay on screen this long before it counts as read: long enough
// to be more than a scroll past it.
const JOURNAL_DWELL_MS = 3 * 1000;
// A card taller than the screen counts as on screen once this much of it is.
const JOURNAL_MIN_VISIBLE_PX = 120;

// Kind -> chip tone; a kind the writer adds later reads as neutral.
const KIND_TONES = {
  merged: 'accent', dispatched: 'accent', asked: 'attention', failed: 'danger',
};

let data = null;
let readAt = 0;
let inFlight = false;
let paintedSig = '';
// Entries a dwell stamp counted as seen, still painted until the Board is left.
const held = new Set();
let dwellTimer = null;
let stamping = false;

function card() { return document.getElementById('boardJournal'); }

// An entry the launcher's autopilot wrote carries an `auto` chip; a note that
// starts with `would:` is a dry run, which the chip says too.
function autoChips(entry) {
  if (entry.actor !== 'autopilot') return [];
  const dry = entry.kind === 'note' && /^would:/i.test(entry.text || '');
  return [chip(dry ? 'auto · dry run' : 'auto', 'neutral', 'board-journal-auto')];
}

function journalRow(entry) {
  const open = entry.ref_url
    ? function () { window.open(entry.ref_url, '_blank', 'noopener'); }
    : null;
  const row = actionRow({
    className: 'board-item board-journal-row' + (open ? ' is-link' : ''),
    title: entry.text || entry.ref || entry.kind,
    meta: entry.ref || '',
    tail: agoText(entry.ts),
    chips: [KIND_TONES[entry.kind] ? chip(entry.kind, KIND_TONES[entry.kind], 'board-journal-kind')
      : stateWord(entry.kind, 'board-journal-kind')]
      .concat(autoChips(entry)),
    label: 'Open ' + (entry.ref || 'the entry') + ' on GitHub',
    onMain: open,
    inert: !open,
    trailing: open ? chevron('chevron-right', open) : null,
  });
  if (open) row.main.dataset.track = 'board.journal-open';
  return row.li;
}

function entryKey(e) { return [e.ts, e.kind, e.ref, e.text].join('|'); }

// What the card lists: the new entries, plus the ones this visit's dwell stamp
// already counted as seen.
function shownEntries() {
  if (!data || !data.entries) return [];
  return data.entries.filter(function (e) { return e.new || held.has(entryKey(e)); });
}

function unseenEntries() {
  if (!data || !data.entries) return [];
  return data.entries.filter(function (e) { return e.new && !held.has(entryKey(e)); });
}

function quietLine(text) { return el('p', 'board-journal-line muted small', text); }

function paint(force) {
  const root = card();
  if (!root) return;
  const state = data ? data.state : 'empty';
  // The age text moves with the clock, so the minute is part of the picture.
  const sig = JSON.stringify([data, Math.floor(Date.now() / 60000)]);
  if (!force && sig === paintedSig) return;
  paintedSig = sig;
  root.hidden = state === 'empty' || !data;
  if (root.hidden) return;
  root.dataset.state = state;
  const count = root.querySelector('.board-journal-count');
  const body = root.querySelector('.board-journal-body');
  if (state !== 'ok') {
    count.textContent = '';
    delete root.dataset.quiet;
    body.replaceChildren(quietLine('Journal unreadable.'));
    return;
  }
  const shown = shownEntries();
  count.textContent = shown.length ? String(shown.length) : '';
  if (!shown.length) {
    root.dataset.quiet = 'true';
    body.replaceChildren(quietLine('Nothing new since you last looked.'));
    return;
  }
  delete root.dataset.quiet;
  const list = el('ul', 'card-list board-journal-list');
  list.append.apply(list, shown.map(journalRow));
  body.replaceChildren(list);
}

// ------------------------------------------------------------------ dwell

// The card counts as read only while a person can actually see its entries:
// the Board up, the page visible, the card open and in view, no dialog over it.
function canSee() {
  const root = card();
  if (state.tab !== 'board' || document.hidden || !root || root.hidden || !root.open) return false;
  if (root.dataset.quiet === 'true' || root.dataset.state !== 'ok') return false;
  if (document.querySelector('dialog[open]')) return false;
  const rect = root.getBoundingClientRect();
  const seen = Math.min(rect.bottom, window.innerHeight) - Math.max(rect.top, 0);
  return rect.height > 0 && seen >= Math.min(rect.height, JOURNAL_MIN_VISIBLE_PX);
}

function disarm() {
  if (dwellTimer === null) return;
  clearTimeout(dwellTimer);
  dwellTimer = null;
}

// Arms the dwell while the card is seen with something new on it, and resets
// it the moment the card is not.
function watch() {
  if (!canSee() || !unseenEntries().length || stamping) {
    disarm();
    return;
  }
  if (dwellTimer === null) dwellTimer = setTimeout(stampSeen, JOURNAL_DWELL_MS);
}

async function stampSeen() {
  dwellTimer = null;
  if (stamping || !canSee() || !unseenEntries().length) return;
  stamping = true;
  try {
    await markLooked({ keep: true });
  } finally {
    stamping = false;
  }
  // A failed stamp left the card as it was: the next poll arms the dwell again.
}

// The Board was left: what the visit kept painted goes, so the next open reads
// the server's quiet state without waiting for a poll.
function release() {
  disarm();
  if (!held.size) return;
  held.clear();
  if (data && data.entries) {
    data = Object.assign({}, data, {
      new_count: 0,
      entries: data.entries.map(function (e) { return Object.assign({}, e, { new: false }); }),
    });
  }
  readAt = 0;
  paint(true);
}

// Rides the Board poll. A failed read keeps what was shown: the card is
// quiet, and a stale entry list is better than a blank one.
export async function pollJournal() {
  if (inFlight || Date.now() - readAt < JOURNAL_POLL_MS) return;
  inFlight = true;
  readAt = Date.now();
  let next = null;
  try {
    next = await jsonApi('/api/board/chief-journal');
  } catch (_exc) {
    next = null;
  } finally {
    inFlight = false;
  }
  if (next) data = next;
  paint(false);
  watch();
}

// The stamp landed (journal-look.js). A message or an answer reads again at
// once, so the entries it counted as seen leave the card; the card's own dwell
// stamp keeps them painted until the Board is left.
export function wireJournal() {
  onLooked(function (opts) {
    if (opts && opts.keep) {
      unseenEntries().forEach(function (e) { held.add(entryKey(e)); });
      paint(true);
      return Promise.resolve();
    }
    held.clear();
    readAt = 0;
    return pollJournal();
  });
  const root = card();
  if (root && 'IntersectionObserver' in window) {
    new IntersectionObserver(watch, { threshold: [0, 0.25, 0.5, 0.75, 1] }).observe(root);
  }
  if (root) root.addEventListener('toggle', watch);
  document.addEventListener('visibilitychange', watch);
  document.addEventListener('launcher:tab', function (ev) {
    if (ev.detail && ev.detail.tab === 'board') watch();
    else release();
  });
}
