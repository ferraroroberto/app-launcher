/* Settings > Diagnostics: the lane wake trail (GET /api/diagnostics/lane-trail).
 *
 * One entry per chief-managed lane of the Window picker's choice: why it last
 * sat idle (A, a turn end was not published; B, published and handled, then a
 * wait; unknown), and its newest turn ends. Kept to three short lines a lane,
 * so all of them fit one phone screenshot.
 */
import { els } from '../state.js';
import { AuthRequiredError } from '../api.js';
import { el } from '../widgets/dom-utils.js';
import { fmtDuration } from '../shared/format.js';
import { terminalJsonApi, terminalTokenAtHand } from '../shell/webauthn.js';

const RING = { rang: 'rang', none: 'no ring', failed: 'ring failed', unknown: 'ring unknown' };
const CHIEF = {
  handled: 'handled', autopilot: 'closed by the autopilot', claimed: 'claimed',
  none: 'no chief turn', unknown: 'chief unknown',
};

function turnText(turn) {
  // The PC's own clock, as the logs are stamped.
  let text = turn.at.slice(11, 16) + ' ' + turn.verdict;
  if (turn.since_s != null) text += ' (' + turn.since_s + 's)';
  const ring = RING[turn.ring] + (turn.ring_why ? ' (' + turn.ring_why + ')' : '');
  return [text, turn.ring && ring, CHIEF[turn.chief]].filter(Boolean).join(', ');
}

function row(...lines) {
  const li = el('li');
  li.append(...lines);
  return li;
}

function muted(text) {
  return el('div', 'muted', text);
}

function laneRow(lane) {
  const idle = lane.idle_s == null ? '' : fmtDuration(lane.idle_s, { granular: true }) + ' since last turn end';
  const turns = lane.turns.map(turnText);
  if (lane.earlier) turns.push(lane.earlier + ' earlier');
  const out = row(
    el('div', '', [lane.lane, lane.ended || idle].filter(Boolean).join(' · ')),
    el('div', '', lane.cause + ': ' + lane.why),
  );
  if (turns.length) out.append(muted(turns.join(' · ')));
  return out;
}

// "last hour": the picker's own words for a window, so the two always agree.
function windowName(minutes) {
  const option = Array.from(els.diagnosticsWindow.options).find(function (o) {
    return Number(o.value) === minutes;
  });
  return option ? option.text.toLowerCase() : 'last ' + minutes + ' minutes';
}

function trailRows(trail) {
  const rows = [row(muted('Built at ' + trail.built_at.slice(11, 16) + ', covering the ' + windowName(trail.minutes) + '.'))];
  const unread = trail.unreadable.join(', ');
  if (unread) rows.push(row(el('div', '', 'Not readable: ' + unread + '.')));
  rows.push(...trail.lanes.map(laneRow));
  if (trail.more) rows.push(row(muted(trail.more + ' older lanes not shown.')));
  if (!trail.lanes.length) rows.push(row(muted(unread ? 'Lanes unknown.' : 'No lane turns in this window.')));
  return rows;
}

let lastRead = null;
let asked = 0;

function whyNot(exc) {
  if (exc.status) return 'the launcher returned an error (HTTP ' + exc.status + ').';
  if (exc instanceof AuthRequiredError) return 'this device is signed out.';
  if (!terminalTokenAtHand()) return 'the passkey unlock was not completed.';
  return 'the launcher did not answer.';
}

// A failed read says so, and when one last worked: an empty list would claim
// no lane was missed.
function failedRow(exc) {
  const last = lastRead
    ? 'Last read at ' + lastRead.built_at.slice(0, 16).replace('T', ' ') + ', covering the ' + windowName(lastRead.minutes) + '.'
    : 'Not read since this page was opened.';
  return row(muted('Not known: ' + whyNot(exc)), muted(last));
}

// `ask`: whether this read may raise the passkey prompt. Opening the sheet
// already raised it once for the incidents, and a refusal there stands.
export async function loadLaneTrail({ ask }) {
  const mine = ++asked;
  let rows;
  try {
    if (!ask && !terminalTokenAtHand()) throw new Error('locked');
    const trail = await terminalJsonApi('/api/diagnostics/lane-trail?minutes=' + els.diagnosticsWindow.value);
    rows = trailRows(trail);
    lastRead = trail;
  } catch (exc) {
    rows = [failedRow(exc)];
  }
  // The window was changed again meanwhile: the newer read owns the list.
  if (mine === asked) els.laneTrail.replaceChildren(...rows);
}
