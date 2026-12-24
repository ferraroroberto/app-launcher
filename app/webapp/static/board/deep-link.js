/* The Board's ?board=<sid> deep link. */

import { els, state } from '../state.js';
import { toast } from '../api.js';
import { setTab } from '../tabs.js';
import { revealInCard } from '../widgets/dom-utils.js';
import { fetchBoard, renderBoard } from './board.js';
import { clearBoardRepoFilter } from './board-dispatch.js';

// ?board=<sid> deep-link: land on the Board with that card's drawer
// open, its section unfolded and scrolled into view. Called from main.js at boot. `sid` may
// be a card's own session_id OR its state_sid — a Slack ping only ever
// knows the hook's transcript UUID, which is the card's
// state_sid, not its session-host session_id.
// A push notification's tap names a Board card that is not a session: the
// chief's plan card (its questions, its merged rows) or the lane holding job
// and CI alerts. A page header's part opens one the same way.
const SECTION_LINKS = { chief: 'boardChiefPlan', other: 'boardColOther', yours: 'boardColYours' };

// `itemSelector`, when given, is the one row to land on inside the section.
export async function openBoardSection(key, itemSelector) {
  setTab('board');
  try { await fetchBoard(); } catch (_) { /* the section still opens; Refresh retries */ }
  clearBoardRepoFilter();
  renderBoard();
  const section = document.getElementById(SECTION_LINKS[key]);
  if (!section || section.hidden) return;
  section.open = true;
  const item = itemSelector ? section.querySelector(itemSelector) : null;
  requestAnimationFrame(function () {
    if (item) revealInCard(item);
    else section.scrollIntoView({ block: 'start' });
  });
}

export async function openBoardCard(sid) {
  setTab('board');
  if (Object.prototype.hasOwnProperty.call(SECTION_LINKS, sid)) {
    await openBoardSection(sid, '');
    return;
  }
  // Distinguish a failed fetch from a genuinely-missing sid: a transient
  // fetchBoard() failure (auth flip, gh cache warming, backend restart) leaves
  // columns empty, which must NOT read as "session gone". Retry once, then, if
  // still failing, surface a distinct "refresh failed" toast.
  let fetchOk = true;
  try {
    await fetchBoard();
  } catch (_) {
    try {
      await fetchBoard();
    } catch (_2) {
      fetchOk = false;
    }
  }
  if (!fetchOk) {
    toast('Board refresh failed — tap Refresh to retry.', 'error');
    return;
  }
  const columns = (state.board && state.board.columns) || {};
  let matchedCard = null;
  const colKey = Object.keys(columns).find(function (key) {
    return (columns[key] || []).some(function (c) {
      if (c.session_id === sid || c.state_sid === sid) {
        matchedCard = c;
        return true;
      }
      return false;
    });
  });
  if (!colKey || !matchedCard) {
    // Fetch succeeded but the sid isn't there — session genuinely gone
    // (stopped between the ping and the tap). Leave the board browsable.
    toast('Session not on the board any more.', 'error');
    return;
  }
  // Expand by the card's real session_id — every other read of boardExpanded
  // (the card-click toggle, the drawer-open check) compares against
  // card.session_id, so expanding by a state_sid would never match.
  state.boardExpanded = matchedCard.session_id;
  // A project filter would hide the card, and with it the drawer.
  clearBoardRepoFilter();
  renderBoard();
  requestAnimationFrame(function () {
    const item = els.boardColumns.querySelector('li.board-item.expanded');
    if (item) item.scrollIntoView({ block: 'nearest' });
  });
}
