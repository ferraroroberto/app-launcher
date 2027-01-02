/* The conversation rows: a title over one meta line, a status mark and a
 * kebab, the pinned ones grouped above the rest, and the last-opened one
 * filled. On a touch screen a row swipes right to Resume (Stop while it runs) and
 * left to Pin; both are also the kebab's first two items.
 */

import { els } from '../state.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { actionRow } from '../widgets/action-rows.js';
import { isStatus, statusMark } from '../_vendored/controls/action-row/status-mark.js';
import { swipeInProgress } from '../_vendored/controls/action-row/swipe.js';
import { MARK_WORDS } from '../widgets/glance.js';
import { QUIT_SWIPE } from '../shared/session-kinds.js';
import { tieredItems } from './convo-match-tier.js';
import { attachRowMenu, endRowMenus } from './convo-menu.js';
import {
  canResume, openConvoSheet, resumeBlocked, resumeConversation, stopConversation, stopTargets,
  toggleConvoPin,
} from './convo-sheet.js';
import { convoId, convoName, convoSummary, convoWhen } from './convo-text.js';

// The row's live state. Anything the server did not say in its own words is
// not known, and never reads as "no session".
export function liveState(r) {
  return r.live === 'none' || isStatus(r.live) ? r.live : 'unknown';
}

// The status mark, or null when no session is attached.
export function liveMark(r) {
  const state = liveState(r);
  return statusMark(state, MARK_WORDS[state]);
}

// The conversation whose sheet was last opened; its row keeps the fill until
// another one opens.
let selectedId = '';

function paintSelected(li) {
  const on = li.dataset.id === selectedId;
  li.classList.toggle('is-selected', on);
  const main = li.querySelector('.action-row-main');
  if (on) main.setAttribute('aria-current', 'true');
  else main.removeAttribute('aria-current');
}

export function clearConvoSelection() {
  selectedId = '';
  els.lifeOsConvoList.querySelectorAll('.lifeos-convo-row').forEach(paintSelected);
}

export function selectConvo(r) {
  selectedId = convoId(r);
  els.lifeOsConvoList.querySelectorAll('.lifeos-convo-row').forEach(paintSelected);
}

// Swipe right: Quit for a running conversation, else Resume.
function leadingSwipe(r) {
  if (stopTargets(r).length) {
    return Object.assign({ onCommit: function () { stopConversation(r); } }, QUIT_SWIPE);
  }
  return {
    label: 'Resume', glyph: 'rotate-ccw', tone: 'accent',
    disabled: !canResume(r), reason: resumeBlocked(r),
    onCommit: function () { resumeConversation(r, 'resume'); },
  };
}

function convoRow(r, chips, opts) {
  const name = convoName(r);
  const open = function () { openConvoSheet(r); };
  const mark = liveMark(r);
  // The mark sits between the two buttons: a tap on it is a tap on the row.
  if (mark) mark.addEventListener('click', open);
  const words = [
    convoWhen(opts.created ? r.date : (r.last_interaction || r.date)),
    opts.scoped ? '' : r.skill,
    convoSummary(r),
  ].filter(Boolean).join(' · ');
  const row = actionRow({
    id: convoId(r),
    className: 'lifeos-convo-row',
    title: name,
    metaSplit: true,
    meta: words,
    chips: chips,
    label: 'Open ' + name,
    onMain: open,
    trailing: mark,
    kebabClass: 'lifeos-menu-anchor',
    kebabLabel: 'Conversation actions',
    swipe: {
      leading: leadingSwipe(r),
      trailing: {
        label: r.pinned ? 'Unpin' : 'Pin', glyph: 'pin', tone: 'neutral',
        onCommit: function () { toggleConvoPin(r); },
      },
    },
  });
  // The line stays one line and a long summary runs past it: the title keeps
  // the whole line reachable, and the row's sheet shows the summary in full.
  if (words) row.meta.querySelector('.action-row-meta-text').title = words;
  attachRowMenu(row.kebab, r);
  paintSelected(row.li);
  return row.li;
}

function groupHead(text, glyph) {
  const li = document.createElement('li');
  li.className = 'lifeos-convo-subhead';
  if (glyph) li.innerHTML = icon(glyph);
  li.append(text);
  return li;
}

// A draw skipped because a row was under a finger or resting open.
let held = null;

// Make that draw once no row is; live-now.js asks on each of its polls.
export function drawHeldConvoList() {
  if (held) renderConvoList(held.rows, held.opts);
}

// Draw `rows`, already in order. opts: `scoped` (one skill's list, so a row
// need not name it), `created` (the date shown is the creation date), `byRank`
// (the server's own order) and `sortName`, the sub-heading over the rest once
// some are pinned.
export function renderConvoList(rows, opts) {
  held = swipeInProgress(els.lifeOsConvoList) ? { rows: rows, opts: opts } : null;
  if (held) return;
  const toItem = function (r, chips) { return convoRow(r, chips, opts); };
  const pinned = rows.filter(function (r) { return r.pinned; });
  const rest = rows.filter(function (r) { return !r.pinned; });
  let items = tieredItems(rest, opts.byRank, toItem);
  if (pinned.length) {
    // The rank's dividers belong to the rest; a weaker pinned hit wears its chip.
    items = [groupHead('Pinned', 'pin')].concat(
      tieredItems(pinned, false, toItem),
      rest.length ? [groupHead(opts.sortName)] : [], items);
  }
  els.lifeOsConvoList.replaceChildren.apply(els.lifeOsConvoList, items);
  endRowMenus();
}
