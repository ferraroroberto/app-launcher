/* How a conversation search hit that is not exact is told apart from one
 * that is. In the server's rank order the weaker tiers read as groups, each
 * under a quiet divider; a date order interleaves them, so there each row
 * carries its tier as a chip. Index rows have no `match_tier` and get neither.
 */

import { chip } from '../widgets/glance.js';

const WEAKER_TIERS = new Map([
  ['partial', { divider: 'Some of your words', mark: 'Partial' }],
  ['similar', { divider: 'Did you mean', mark: 'Similar' }],
  ['closest', { divider: 'Nothing matched exactly — closest conversations', mark: 'Closest' }],
]);

function divider(text) {
  const li = document.createElement('li');
  li.className = 'lifeos-convo-tier';
  li.textContent = text;
  return li;
}

// The list's items for `rows`: `toItem(row, chips)` builds each row's li.
// `byRank` is true when `rows` are in the server's own order.
export function tieredItems(rows, byRank, toItem) {
  const items = [];
  let previous = '';
  rows.forEach(function (r) {
    const weaker = WEAKER_TIERS.get(r.match_tier);
    if (byRank && weaker && r.match_tier !== previous) items.push(divider(weaker.divider));
    previous = r.match_tier;
    items.push(toItem(r, !byRank && weaker ? [chip(weaker.mark)] : []));
  });
  return items;
}
