/* One list row on the vendored action-row (_vendored/controls/action-row/).
 *
 * The row's text column is its primary action: one `.action-row-main`
 * button the full height of the row. Beside it sit at most a leading
 * favorite star and one trailing kebab, both siblings of the main button,
 * so a tap on one never also fires the row. Everything else goes in the
 * kebab's row menu (the vendored row-menu). Projects, Life OS skills, and
 * the Apps and Trays lists are all built here.
 */

import { icon } from '../_vendored/shell/icons/icons.js';
import { attachSwipe } from './swipe-row.js';

// A snake_case token in a row title (an issue named after a module, a test)
// is the system's word, so it is drawn as the `code-inline` chip, never as
// ordinary text (COMP-11).
const IDENTIFIER_RE = /\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b/g;

export function appendTitleText(host, text) {
  let last = 0;
  for (const m of text.matchAll(IDENTIFIER_RE)) {
    if (m.index > last) host.appendChild(document.createTextNode(text.slice(last, m.index)));
    const code = document.createElement('code');
    code.textContent = m[0];
    host.appendChild(code);
    last = m.index + m[0].length;
  }
  if (last < text.length) host.appendChild(document.createTextNode(text.slice(last)));
}

// opts:
//   id         -> li[data-id]
//   className  -> extra li classes (the list's hook: coding-item, …)
//   title      -> the one-line title; `meta` -> the optional context line
//   userTitle  -> the title is the user's own words (a folder name, an app
//                 name from the registry), shown with their casing
//   chips      -> optional exception chips, after the meta text
//   metaSplit  -> the meta's words in the vendored `.action-row-meta-text`, so
//                 they ellipsize on one line instead of wrapping to two (a
//                 row whose height must not depend on its text)
//   tail       -> a figure that ends the meta line (a count, a duration, a
//                 status, a time): a string, or an array of them, each in the
//                 vendored `.action-row-meta-tail` after the words, so an
//                 ellipsis never cuts it. A tail splits the meta like `metaSplit`
//   label      -> the main button's accessible name (what a tap does)
//   metaNode   -> a ready-built `.action-row-meta` element, for a caller whose
//                 meta line fits itself (the Code tab's session rows)
//   onMain     -> the primary action; `disabled` + `hint` grey it out
//   favorite   -> { on, onToggle } adds the leading star
//   avatar     -> an avatar element (glance.js avatar()) leading the
//                 text column inside the main button, so the tap target
//                 stays the whole row
//   kebabClass / kebabLabel -> the trailing kebab's hook class and name;
//                 no kebabLabel, no kebab
//   trailing   -> an element after the main button and before any kebab: the
//                 row's one other trailing item (a chevron, an Answer button)
//   inert      -> the text column is a plain <div>, not a button: a row that
//                 reports a fact and does nothing on tap (onMain unused)
//   swipe      -> { leading, trailing }, each { label, glyph, tone, onCommit,
//                 disabled, reason }: swipe actions on a touch screen
//                 (swipe-row.js). The row's content moves into one
//                 sliding surface; the actions must also be in the kebab,
//                 the route for a mouse and for assistive tech
// Each of the last three is optional: a row built without them is
// byte-identical to one built before they existed (the golden in
// tests/e2e/life_os/test_life_tab_glance.py).
// Returns { li, main, title, meta, kebab } for the caller to finish.
export function actionRow(opts) {
  const li = document.createElement('li');
  li.className = 'action-row' + (opts.className ? ' ' + opts.className : '');
  if (opts.id != null) li.dataset.id = opts.id;

  if (opts.favorite) li.appendChild(favoriteStar(opts.favorite));

  const main = document.createElement(opts.inert ? 'div' : 'button');
  if (!opts.inert) main.type = 'button';
  main.className = 'action-row-main';
  if (opts.inert) main.classList.add('is-inert');
  // With an avatar the main button lays out as a row: the avatar, then the
  // title and meta stacked in their own column.
  let column = main;
  if (opts.avatar) {
    main.classList.add('has-avatar');
    main.appendChild(opts.avatar);
    column = document.createElement('span');
    column.className = 'action-row-text';
    main.appendChild(column);
  }
  const title = document.createElement('span');
  title.className = 'action-row-title';
  appendTitleText(title, String(opts.title == null ? '' : opts.title));
  title.title = opts.title;
  if (opts.userTitle) title.dataset.userContent = '';
  column.appendChild(title);
  const meta = opts.metaNode ||
    metaLine(opts.meta, opts.chips || [], opts.metaSplit, opts.tail);
  if (meta) column.appendChild(meta);
  if (opts.inert) {
    // Nothing to name: the row's own text is what a reader hears.
  } else if (opts.disabled) {
    main.disabled = true;
    main.setAttribute('aria-label', opts.hint || opts.label);
  } else {
    main.setAttribute('aria-label', opts.label);
    main.addEventListener('click', opts.onMain);
  }
  li.appendChild(main);
  if (opts.trailing) {
    opts.trailing.classList.add('action-row-trailing');
    li.appendChild(opts.trailing);
  }

  // A row with nothing behind a menu (the Jobs tab's Next up fires) passes
  // no kebabLabel and gets no kebab.
  let kebab = null;
  if (opts.kebabLabel) {
    kebab = document.createElement('button');
    kebab.dataset.track = 'row.kebab';
    kebab.type = 'button';
    kebab.className = 'icon-button action-row-kebab' + (opts.kebabClass ? ' ' + opts.kebabClass : '');
    kebab.innerHTML = icon('ellipsis-vertical');
    kebab.title = opts.kebabLabel;
    kebab.setAttribute('aria-label', opts.kebabLabel);
    li.appendChild(kebab);
  }

  if (opts.swipe) {
    // Everything the row shows slides together on one surface, the panes
    // behind it, both inside a track that clips them; the kebab's menu,
    // appended to the row later, stays outside the clip.
    const track = document.createElement('div');
    track.className = 'swipe-track';
    const surface = document.createElement('div');
    while (li.firstChild) surface.appendChild(li.firstChild);
    track.appendChild(surface);
    li.appendChild(track);
    attachSwipe(li, surface, opts.swipe, icon);
  }

  return { li: li, main: main, title: title, meta: meta, kebab: kebab };
}

// The leading favorite star: { on, onToggle }.
function favoriteStar(favorite) {
  const fav = document.createElement('button');
  fav.dataset.track = 'row.favorite';
  fav.type = 'button';
  // `star-btn` stays as the hook the e2e suite has always used.
  fav.className = 'icon-button action-row-fav star-btn';
  fav.setAttribute('aria-pressed', favorite.on ? 'true' : 'false');
  fav.title = favorite.on ? 'Clear favorite' : 'Add to favorites';
  fav.setAttribute('aria-label', fav.title);
  fav.innerHTML = icon('star', 'action-row-fav-off') + icon('star-fill', 'action-row-fav-on');
  fav.addEventListener('click', favorite.onToggle);
  return fav;
}

// The context line: the plain meta text, its tail words (glance.js stateWord()
// among them), then any exception chips (chip()) after it, so a chip never
// ellipsizes away and a wrapped line never starts with a word's own dot. Null
// when there is neither.
function metaLine(text, chips, split, tail) {
  const tails = [].concat(tail || []).filter(Boolean);
  if (!text && !chips.length && !tails.length) return null;
  const meta = document.createElement('span');
  meta.className = 'action-row-meta';
  if (chips.length || split || tails.length) {
    if (chips.length) meta.classList.add('has-chips');
    const span = document.createElement('span');
    span.className = 'action-row-meta-text';
    span.textContent = text || '';
    meta.appendChild(span);
    tails.forEach(function (t) {
      const el = document.createElement('span');
      el.className = 'action-row-meta-tail';
      el.textContent = t;
      meta.appendChild(el);
    });
    const isWord = function (c) { return c.classList.contains('action-row-meta-tail'); };
    chips.filter(isWord).forEach(function (c) { meta.appendChild(c); });
    chips.filter(function (c) { return !isWord(c); }).forEach(function (c) { meta.appendChild(c); });
  } else {
    meta.textContent = text;
  }
  return meta;
}

// Where an action-row's kebab menu opens (the vendored row-menu's
// `placement`): below the row, 2px off it, its right edge 4px in from
// the row's, which is the row's own right padding, so the menu lines up
// under the kebab.
export const ACTION_ROW_MENU = {
  against: function (kebab) { return kebab.closest('.action-row'); },
  offset: 2,
  inset: 4,
};
