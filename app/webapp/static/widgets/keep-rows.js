/* Redraw a polled list without replacing the rows that did not change.
 *
 * The caller still builds every row, off the page, and stamps it with the data
 * it was built from. A drawn row stays when the new one says the same on screen
 * (isEqualNode) and was built from the same data, so a kept row's handlers
 * hold nothing stale. Only the changed rows are inserted, so style and layout
 * are paid for them alone.
 */

const sources = new WeakMap();

// `data` is everything the row's handlers and menu items read.
export function rowFrom(node, data) {
  sources.set(node, JSON.stringify(data));
  return node;
}

// A row's own stamp, or for a group of rows its rows' stamps. Null when nothing
// in it is stamped: such a node is always replaced.
function sourceOf(node) {
  if (sources.has(node)) return sources.get(node);
  const rows = Array.from(node.querySelectorAll('*'))
    .filter(function (el) { return sources.has(el); })
    .map(function (el) { return sources.get(el); });
  return rows.length ? JSON.stringify(rows) : null;
}

// An open menu or drawer is bound to the node the caller has just built.
function inUse(node) {
  return !!node.querySelector('[aria-expanded="true"]');
}

// The row menu gives every attach a new menu id, so a rebuilt kebab never
// reads the same. The drawn kebab's id is lent to the new one for the compare.
function sameRow(drawn, node) {
  const theirs = drawn.querySelectorAll('.row-menu-anchor');
  const mine = Array.from(node.querySelectorAll('.row-menu-anchor'));
  if (mine.length !== theirs.length) return false;
  const own = mine.map(function (anchor) { return anchor.getAttribute('aria-controls'); });
  mine.forEach(function (anchor, i) {
    anchor.setAttribute('aria-controls', theirs[i].getAttribute('aria-controls'));
  });
  if (drawn.isEqualNode(node)) return true;
  mine.forEach(function (anchor, i) { anchor.setAttribute('aria-controls', own[i]); });
  return false;
}

// Set a list's children to `nodes`, keeping the unchanged ones already drawn.
// A node that stays in place is never detached: moving a focused <textarea>
// blurs it, which on a phone drops the keyboard mid-reply.
export function placeRows(list, nodes) {
  const drawn = new Map();
  Array.from(list.children).forEach(function (child) {
    const source = sourceOf(child);
    if (source === null) return;
    if (!drawn.has(source)) drawn.set(source, []);
    drawn.get(source).push(child);
  });
  const next = nodes.map(function (node) {
    if (node.parentNode === list) return node;
    const same = drawn.get(sourceOf(node)) || [];
    const at = same.findIndex(function (old) { return !inUse(old) && sameRow(old, node); });
    return at === -1 ? node : same.splice(at, 1)[0];
  });
  Array.from(list.children).forEach(function (child) {
    if (next.indexOf(child) === -1) child.remove();
  });
  let ref = list.firstChild;
  next.forEach(function (node) {
    if (node === ref) ref = ref.nextSibling;
    else list.insertBefore(node, ref);
  });
}
