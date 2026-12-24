/* A supervised part that is not ok, in PRs and jobs: the session host, a
 * channel bot's plugin server or a coding session that died without a clean
 * end (app/webapp/supervisor.py). A flagged part is danger and counts as
 * failing; one still inside its grace or its one automatic restart, or one
 * whose probe could not tell, is drawn but not counted. A flagged session host
 * carries the restart command to copy: the supervisor never restarts it,
 * because that ends every live session. A flagged dead coding session carries
 * a Restart that resumes its conversation once the owner confirms: a dead
 * process looks the same whether the owner typed /exit or it crashed.
 */

import { actionRow } from '../../widgets/action-rows.js';
import { chip } from '../../widgets/glance.js';
import { icon } from '../../_vendored/shell/icons/icons.js';
import { copyText } from '../../apps/apps-listeners.js';
import { confirmAndRestart } from '../../shared/session-restart.js';
import { fetchBoard } from '../board.js';

const PART_CHIPS = {
  flagged: ['needs you', 'danger'],
  down: ['down', 'attention'],
  unknown: ['unknown', 'attention'],
};

export function renderPartCard(card) {
  const c = PART_CHIPS[card.part_state] || PART_CHIPS.unknown;
  let trailing = null;
  if (card.recover) {
    trailing = document.createElement('button');
    trailing.dataset.track = 'board.part-copy-recover';
    trailing.type = 'button';
    trailing.className = 'icon-button action-row-verb board-part-copy';
    trailing.innerHTML = icon('copy');
    trailing.title = 'Copy the command that restarts it';
    trailing.setAttribute('aria-label', 'Copy the command that restarts the ' + card.title);
    trailing.addEventListener('click', function () { copyText(card.recover, 'Command'); });
  }
  if (card.restart) {
    trailing = document.createElement('button');
    trailing.dataset.track = 'board.part-restart';
    trailing.type = 'button';
    trailing.className = 'icon-button action-row-verb board-part-restart';
    trailing.innerHTML = icon('rotate-ccw');
    trailing.title = 'Resume this conversation in a new session';
    trailing.setAttribute('aria-label', 'Restart ' + card.restart.name);
    trailing.addEventListener('click', async function () {
      trailing.disabled = true;
      await confirmAndRestart(card.restart.session_id, card.restart.name);
      trailing.disabled = false;
      fetchBoard.fresh().catch(function () {});
    });
  }
  const row = actionRow({
    className: 'board-item board-item-part is-' + card.part_state,
    title: card.title || 'part',
    meta: card.reason || '',
    chips: [chip(c[0], c[1], 'board-part-chip')],
    inert: true,
    trailing: trailing,
  });
  if (card.recover) row.main.title = card.recover;
  return row.li;
}
