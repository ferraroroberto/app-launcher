/* A supervised part that is not ok, in PRs and jobs: the session host or a
 * channel bot's plugin server (app/webapp/supervisor.py). A flagged part is
 * danger and counts as failing; one still inside its grace or its one
 * automatic restart, or one whose probe could not tell, is drawn but not
 * counted. A flagged session host carries the restart command to copy: the
 * supervisor never restarts it, because that ends every live session.
 */

import { actionRow } from '../../action-rows.js';
import { chip } from '../../glance.js';
import { icon } from '../../_vendored/icons/icons.js';
import { copyText } from '../../apps/apps-listeners.js';

const PART_CHIPS = {
  flagged: ['needs you', 'danger'],
  down: ['down', 'attention'],
  unknown: ['unknown', 'attention'],
};

export function renderPartCard(card) {
  const c = PART_CHIPS[card.part_state] || PART_CHIPS.unknown;
  let copy = null;
  if (card.recover) {
    copy = document.createElement('button');
    copy.dataset.track = 'board.part-copy-recover';
    copy.type = 'button';
    copy.className = 'icon-button action-row-verb board-part-copy';
    copy.innerHTML = icon('copy');
    copy.title = 'Copy the command that restarts it';
    copy.setAttribute('aria-label', 'Copy the command that restarts the ' + card.title);
    copy.addEventListener('click', function () { copyText(card.recover, 'Command'); });
  }
  const row = actionRow({
    className: 'board-item board-item-part is-' + card.part_state,
    title: card.title || 'part',
    meta: card.reason || '',
    chips: [chip(c[0], c[1], 'board-part-chip')],
    inert: true,
    trailing: copy,
  });
  if (card.recover) row.main.title = card.recover;
  return row.li;
}
