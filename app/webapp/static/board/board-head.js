/* The Board's page header line: what is wrong across every lane, each part
 * opening the lane, or the one item, that it counts.
 */

import { els, state } from '../state.js';
import { isOffBoard } from '../sessions/channel-sessions.js';
import { plural } from '../shared/format.js';
import { renderFittedHeadStatus } from '../shell/home-head.js';
import { openJobLastRun } from '../shell/head-targets.js';
import { isFailing } from './attention-state.js';
import { openQuestionCount } from './chief-keys.js';
import { openBoardCard, openBoardSection } from './deep-link.js';
import { ownerNeedsCount, waitingOwnerItems } from './owner/owner-checks.js';
import { neonCount } from './session-summary.js';

// Your turn holds sessions and owner checks: one session opens its card, one
// check comes into view, more open the lane.
function openYours(sessions, checks) {
  if (sessions.length === 1 && !checks.length) return openBoardCard(sessions[0].session_id);
  const only = !sessions.length && checks.length === 1
    ? '.board-owner [data-ref="' + CSS.escape(checks[0].ref) + '"]' : '';
  return openBoardSection('yours', only);
}

// The lane also counts CI runs and supervised parts, which the Jobs tab does
// not list, so only a lone job leaves the Board.
function openBroken(cards) {
  if (cards.length === 1 && cards[0].kind === 'job') return openJobLastRun(cards[0].job_id);
  return openBoardSection('other', '');
}

// The page header (the header rule): only the exceptions — "N
// questions" (the chief's, unanswered), "N needs you" (Your turn) and
// "N failing" (failed or stuck jobs), two at most. The exceptions are global
// on purpose, whatever the project filter narrows the lanes to: they are the
// Board tab badge's sum, which every tab shows and no filter touches, and a
// job carries no project to filter by. The plain totals shown with nothing
// wrong count what the filter shows. A count that could not be read is said,
// never shown as zero: an unreadable plan adds no question part.
export function renderBoardHead(body, ghLoaded, liveRead, visible) {
  const columns = body.columns || {};
  const questions = openQuestionCount(state.chiefPlan);
  const waiting = (columns.your_turn || []).filter(function (c) { return !isOffBoard(c); });
  const checks = waitingOwnerItems(body);
  const yours = waiting.length + (ownerNeedsCount(body) || 0);
  const broken = (columns.other || []).filter(isFailing);
  const failing = broken.length;
  const exceptions = [];
  if (questions) exceptions.push({ text: plural(questions, 'question', 'questions'), short: questions + ' Q', tone: 'attention',
    target: function () { openBoardSection('chief', ''); }, track: 'board.head-questions',
    label: 'Open ' + plural(questions, 'question', 'questions') + ' in the chief\'s plan' });
  if (yours) exceptions.push({ text: yours + ' needs you', short: yours + ' you', tone: 'attention',
    target: function () { openYours(waiting, checks); }, track: 'board.head-needs-you',
    label: 'Open ' + yours + ' needs you in Your turn' });
  if (failing) exceptions.push({ text: failing + ' failing', short: failing + ' fail', tone: 'danger',
    target: function () { openBroken(broken); }, track: 'board.head-failing',
    label: 'Open ' + failing + ' failing in PRs and jobs' });
  const live = visible.your_turn.length + visible.claude_turn.length;
  // "1 of 2 on Neon" says both counts and still reads whole at phone width.
  const neon = neonCount(visible.your_turn.concat(visible.claude_turn));
  const sessionsTotal = liveRead || live ? plural(live, 'session', 'sessions') : 'sessions unknown';
  const totals = [neon ? neon + ' of ' + live + ' on Neon' : sessionsTotal];
  if (ghLoaded) totals.push(plural(visible.backlog.length, 'issue', 'issues'));
  renderFittedHeadStatus(els.boardHeadStatus, exceptions, totals.join(' · '));
}
