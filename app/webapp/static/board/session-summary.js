/* A session card that explains itself: the lane's issue in the title, its
 * state, one line on what it is doing or why it stopped, what it
 * needs from the owner, and its PR. The server builds `card.summary`
 * (src/board/card_summary.py): `{ kind: 'doing' | 'stopped', text, needs, pr }`,
 * or null for an agent whose conversation it cannot read, whose card keeps
 * the plain row. A `text` it could not establish is null and the card says
 * "No summary", never an older line.
 */

import { chip, stateWord } from '../widgets/glance.js';
import { icon } from '../_vendored/shell/icons/icons.js';

// The lane's issue leads the title unless the session's name already starts
// with it (a chief dispatch is named "<repo>#<N> <title>").
export function laneTitle(card, label) {
  const issue = card.issue ? String(card.issue) : '';
  if (!issue || label.toLowerCase().startsWith(issue.toLowerCase())) return label;
  return issue + ' ' + label;
}

// What the card needs from the owner. The standing chief is routed out of
// Your turn, so its resting stop is never a need.
function ownerNeed(card, chief) {
  return chief ? null : card.summary.needs;
}

// The state: an attention chip when the card needs the owner, else a plain word.
// Null without a summary (the plain row says the state in its meta) or with no
// state word.
export function stateChip(card, statusText, chief) {
  if (!card.summary || !statusText) return null;
  return ownerNeed(card, chief) ? chip(statusText, 'attention', 'board-state-chip')
    : stateWord(statusText, 'board-state-word');
}

function line(cls, text, muted) {
  const el = document.createElement('span');
  el.className = cls + (muted ? ' is-muted' : '');
  el.textContent = text;
  el.title = text;
  return el;
}

// Appends the summary and needs lines under the row's meta; returns their
// text for the row's accessible label.
export function appendSummary(column, card, chief) {
  const s = card.summary;
  if (!s) return [];
  const said = s.text
    ? (s.kind === 'doing' ? 'Doing: ' : 'Stopped: ') + s.text
    : 'No summary';
  const lines = [line('board-card-summary', said, !s.text)];
  const needs = ownerNeed(card, chief);
  if (needs) lines.push(line('board-card-needs', 'Needs you: ' + needs));
  lines.forEach(function (el) { column.appendChild(el); });
  return lines.map(function (el) { return el.textContent; });
}

// Where the lane runs, short enough that it is never cut on a phone: "Neon" on a
// Neon lane (an accent chip), else in plain words its model ("Opus"), else its agent's name. The
// full "agent · model" rides as the tooltip; the avatar carries the agent's mark.
export function modelChip(card, agentId, agentLabel) {
  const text = card.neon ? 'Neon' : (card.model || agentId.charAt(0).toUpperCase() + agentId.slice(1));
  const el = card.neon ? chip(text, 'accent', 'board-model-chip') : stateWord(text, 'board-model-chip');
  el.title = [agentLabel, card.model].filter(Boolean).join(' · ');
  return el;
}

// How many of the cards run on Neon (the Board header's "N on Neon").
export function neonCount(cards) {
  return cards.filter(function (c) { return c.neon === true; }).length;
}

// The PR as a trailing button that opens it on GitHub; null without one.
export function prButton(card) {
  const pr = card.summary && card.summary.pr;
  if (!pr || !pr.url) return null;
  const btn = document.createElement('button');
  btn.dataset.track = 'board.session-pr';
  btn.type = 'button';
  btn.className = 'icon-button action-row-verb board-session-pr';
  btn.title = 'Open PR #' + pr.number + ' on GitHub';
  btn.setAttribute('aria-label', btn.title);
  btn.innerHTML = icon('external-link');
  btn.addEventListener('click', function () { window.open(pr.url, '_blank', 'noopener'); });
  return btn;
}
