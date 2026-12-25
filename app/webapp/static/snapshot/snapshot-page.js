/* The snapshot's one HTML file: a header, a Chat / Terminal switch and both
 * views of the conversation.
 *
 * The Chat view is drawn by the app's own transcript renderer and styled by
 * the app's own rules, copied from the page's stylesheets, so it reads as the
 * chat did. Nothing in the file runs or loads: the switch and the image zoom
 * are CSS over radio buttons and checkboxes, images are data URLs, and the
 * file's own Content-Security-Policy refuses scripts and requests.
 */

import { appendEntries } from '../chat/transcript-render.js';
import { foldGroups, syncAutomatic } from '../chat/automatic-fold.js';
import { isSentFile } from '../chat/transcript-media.js';
import { fullStamp } from '../shared/time-stamp.js';
import { matchableSelector, splitSelectors, terminalBlock, themeSelector } from './snapshot-model.js';
import { safeUrl } from '../_vendored/data/safe-link/safe-link.js';

const CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'";

// Controls of the live app that would do nothing in a file.
const DEAD = 'button, input, textarea, select, iframe, script, [hidden], .tr-file-open';
const APP_ATTRS = ['data-track', 'data-sid', 'data-surface', 'data-call-id', 'data-copy', 'data-path'];

// The file's own rules, after the app's so they win: the page scrolls as a
// document, and the two views share one switch.
const PAGE_CSS = `
html, body { height: auto; min-height: 0; overflow: visible; overscroll-behavior: auto; touch-action: auto; }
body { display: block; margin: 0; padding: 0 0 32px; }
/* The nav's fade scrims over the app's viewport have no place in a document. */
html body::before, html body::after { content: none; }
.snap-head, .snap-main { max-width: 860px; margin: 0 auto; padding: 12px; }
.snap-head h1 { margin: 0 0 8px; font-size: var(--font-heading-lg); overflow-wrap: anywhere; }
.snap-facts { display: grid; grid-template-columns: max-content 1fr; gap: 4px 12px; margin: 0; font-size: var(--font-body-sm); }
.snap-facts dt { color: var(--muted); }
.snap-facts dd { margin: 0; overflow-wrap: anywhere; }
.snap-facts a, .snap-main a { color: var(--accent-text); }
.snap-note { margin: 8px 0 0; font-size: var(--font-body-sm); color: var(--attention-text); }
.snap-tab { position: absolute; opacity: 0; width: 1px; height: 1px; }
.snap-switch { position: sticky; top: 0; z-index: 2; display: flex; justify-content: center; gap: 4px; padding: 8px 12px; background: var(--bg); border-bottom: 1px solid var(--line); }
.snap-switch label { display: inline-flex; align-items: center; min-height: 40px; padding: 0 20px; border: 1px solid var(--line); border-radius: var(--radius-md); color: var(--muted); font-weight: 600; cursor: pointer; }
#snap-chat:checked ~ .snap-switch label[for="snap-chat"],
#snap-term:checked ~ .snap-switch label[for="snap-term"] { background: var(--accent-soft); color: var(--fg); }
#snap-chat:focus-visible ~ .snap-switch label[for="snap-chat"],
#snap-term:focus-visible ~ .snap-switch label[for="snap-term"] { outline: 2px solid var(--accent); }
#snap-chat:checked ~ .snap-main .snap-view-term, #snap-term:checked ~ .snap-main .snap-view-chat { display: none; }
.snap-view-chat.transcript-body { display: block; overflow: visible; padding: 0; }
.snap-view-term { padding: 12px; border: 1px solid var(--line); border-radius: var(--radius-md); background: var(--term-bg, #0a0a0a); color: var(--term-fg, #f3f3f3); font-family: var(--font-mono); font-size: var(--font-body-sm); line-height: 1.5; }
.snap-block { display: flex; gap: 8px; margin: 0 0 14px; }
.snap-block-mark { flex: none; width: 1.2em; }
.snap-block-text { min-width: 0; margin: 0; font: inherit; white-space: pre-wrap; overflow-wrap: anywhere; }
.snap-block-user { font-weight: 700; }
.snap-fold > summary { margin: 0 0 12px; text-align: center; font-size: var(--font-body-sm); color: var(--muted); cursor: pointer; }
.snap-fold[open] > summary { margin-bottom: 12px; }
.snap-shot input { position: absolute; opacity: 0; width: 1px; height: 1px; }
.snap-shot label.tr-thumb { display: block; cursor: zoom-in; }
.snap-shot:has(input:checked) { flex: 1 0 100%; }
.snap-shot input:checked + label.tr-thumb { width: 100%; height: auto; max-width: 100%; cursor: zoom-out; }
.snap-shot input:checked + label.tr-thumb img { height: auto; object-fit: contain; }
.snap-shot-lost { font-size: var(--font-body-sm); color: var(--muted); }
`;

function make(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}

let shotCount = 0;

// One image: a thumbnail that a tap widens to the full column.
function shot(url) {
  if (!url) return make('div', 'snap-shot-lost', '[image could not be read]');
  const wrap = make('div', 'snap-shot');
  const box = make('input');
  box.type = 'checkbox';
  box.id = 'snap-shot-' + (++shotCount);
  box.setAttribute('aria-label', 'Show the image full width');
  const label = make('label', 'tr-thumb');
  label.htmlFor = box.id;
  const img = make('img');
  img.src = url;
  img.alt = 'Image';
  label.appendChild(img);
  wrap.append(box, label);
  return wrap;
}

function shots(urls) {
  const wrap = make('div', 'tr-thumbs');
  urls.forEach(function (url) { wrap.appendChild(shot(url)); });
  return wrap;
}

// The renderer draws no images without a session to ask; the bytes read for
// the snapshot go where its thumbnails would have been.
function addImages(list, entries) {
  list.querySelectorAll('.tr-prompt-item, .tr-reply').forEach(function (node) {
    const e = node._trEntry;
    if (!e || !e.snapImages) return;
    const host = node.classList.contains('tr-reply') ? node : node.querySelector('.tr-bubble:not(summary)');
    host.appendChild(shots(e.snapImages));
  });
  // A sent-file card carries no entry; the cards come in the entries' order.
  const sent = entries.filter(isSentFile);
  list.querySelectorAll('.tr-file-item').forEach(function (item, i) {
    fillFileCards(item, (sent[i] && sent[i].snapImages) || []);
  });
}

// A sent image fills its card as it does in Chat. Any other file keeps its
// name and size only, and says so.
function fillFileCards(item, urls) {
  let n = 0;
  item.querySelectorAll('.tr-file-card').forEach(function (card) {
    if (card.dataset.kind !== 'image') {
      card.appendChild(make('div', 'tr-file-note', 'The file itself is not in the snapshot'));
      return;
    }
    const url = urls[n++];
    if (!url) {
      card.appendChild(make('div', 'tr-file-note', 'The image could not be read'));
      return;
    }
    const box = make('div', 'tr-file-image');
    const img = make('img');
    img.src = url;
    img.alt = 'Image';
    box.appendChild(img);
    card.appendChild(box);
  });
}

// An answered question keeps its options, picked one marked, as plain boxes.
function boxOptions(root) {
  root.querySelectorAll('button.tr-ask-opt').forEach(function (btn) {
    const box = make('div', btn.className);
    Array.prototype.forEach.call(btn.attributes, function (a) {
      if (a.name !== 'type' && a.name !== 'disabled' && a.name !== 'class') box.setAttribute(a.name, a.value);
    });
    while (btn.firstChild) box.appendChild(btn.firstChild);
    btn.replaceWith(box);
  });
}

function makeInert(root) {
  boxOptions(root);
  root.querySelectorAll(DEAD).forEach(function (node) { node.remove(); });
  root.querySelectorAll('a').forEach(function (a) {
    if (!/^https?:/i.test(a.getAttribute('href') || '')) {
      a.removeAttribute('href');
      return;
    }
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
  });
  root.querySelectorAll('.tr-trunc').forEach(function (note) {
    note.textContent = '(cut short: the rest could not be read)';
  });
  root.querySelectorAll('*').forEach(function (node) {
    APP_ATTRS.forEach(function (name) { node.removeAttribute(name); });
  });
}

function foldLabel(turns) {
  return turns + ' automatic turn' + (turns === 1 ? '' : 's');
}

function fold(summary, holder, nodes) {
  const details = make('details', 'snap-fold');
  details.appendChild(make('summary', null, summary));
  nodes[0].parentNode.insertBefore(holder, nodes[0]);
  nodes.forEach(function (n) { details.appendChild(n); });
  holder.appendChild(details);
  return details;
}

// Chat's automatic groups, as <details> that open without the app's script.
function foldChat(list) {
  syncAutomatic(list, true, new Set());
  let group = null;
  const groups = [];
  Array.prototype.forEach.call(list.children, function (li) {
    if (li.classList.contains('tr-auto-host')) groups.push(group = [li]);
    else if (group && li.classList.contains('tr-auto-member')) group.push(li);
    else group = null;
  });
  groups.forEach(function (lis) {
    const label = lis[0].querySelector('.tr-auto-label').textContent;
    lis.forEach(function (li) {
      li.classList.remove('tr-auto-host', 'tr-auto-member', 'tr-auto-closed');
    });
    const inner = make('ol', 'transcript-list');
    const holder = make('li');
    fold(label, holder, lis);
    lis.forEach(function (li) { inner.appendChild(li); });
    holder.firstChild.appendChild(inner);
  });
}

function chatView(data) {
  const view = make('section', 'snap-view-chat transcript-body');
  view.setAttribute('aria-label', 'Chat');
  const list = make('ol', 'transcript-list');
  appendEntries(list, data.entries, {
    toolErrors: data.toolErrors, answering: null, agent: data.agent,
    pending: false, edited: false, session: null, live: null,
  });
  if (data.foldAutomatic) foldChat(list);
  // A file is read on a later day than it was made: "today" would turn false.
  list.querySelectorAll('time.tr-stamp').forEach(function (el) { el.textContent = fullStamp(el.dateTime); });
  makeInert(list);
  // After the inert pass, which would take the zoom's checkboxes with it.
  addImages(list, data.entries);
  view.appendChild(list);
  return view;
}

function terminalRow(e) {
  const block = terminalBlock(e);
  const row = make('div', 'snap-block snap-block-' + block.kind);
  row.appendChild(make('span', 'snap-block-mark', block.mark));
  const images = block.images ? '\n[' + block.images + (block.images === 1 ? ' image]' : ' images]') : '';
  row.appendChild(make('pre', 'snap-block-text', block.text + images));
  return row;
}

// The fold's reading of one entry, mirroring what Chat keeps visible.
function foldItem(e) {
  if (e.kind === 'user') return e.auto ? { kind: 'auto' } : { kind: 'other' };
  return { kind: 'agent', keep: e.kind !== 'assistant' };
}

function terminalView(data) {
  const view = make('section', 'snap-view-term');
  view.setAttribute('aria-label', 'Terminal');
  const rows = data.entries.map(terminalRow);
  rows.forEach(function (row) { view.appendChild(row); });
  if (!data.foldAutomatic) return view;
  foldGroups(data.entries.map(foldItem)).forEach(function (g) {
    fold(foldLabel(g.turns), make('div'), rows.slice(g.start, g.end + 1));
  });
  return view;
}

function fact(list, name, value, href) {
  if (!value) return;
  list.appendChild(make('dt', null, name));
  const dd = make('dd');
  if (href) {
    const a = make('a', null, value);
    a.href = safeUrl(href);
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    dd.appendChild(a);
  } else dd.textContent = value;
  list.appendChild(dd);
}

function header(meta, notes) {
  const head = make('header', 'snap-head');
  head.appendChild(make('h1', null, meta.title));
  const facts = make('dl', 'snap-facts');
  fact(facts, 'Repo', meta.repo);
  fact(facts, 'Agent', meta.agentName);
  fact(facts, 'Model', meta.model || 'Not reported');
  fact(facts, 'Started', meta.started);
  fact(facts, 'Ended', meta.ended);
  fact(facts, 'Snapshot', 'Taken ' + meta.taken + '. Later messages are not in it.');
  fact(facts, 'Session', 'Open in the launcher', meta.launcherUrl);
  if (meta.webUrl) fact(facts, 'Web', 'Open on ' + meta.webName, meta.webUrl);
  head.appendChild(facts);
  notes.forEach(function (note) { head.appendChild(make('p', 'snap-note', note)); });
  return head;
}

function tab(id, checked) {
  const radio = make('input', 'snap-tab');
  radio.type = 'radio';
  radio.name = 'snap-view';
  radio.id = id;
  if (checked) radio.setAttribute('checked', '');
  return radio;
}

function switchBar() {
  const bar = make('nav', 'snap-switch');
  [['snap-chat', 'Chat'], ['snap-term', 'Terminal']].forEach(function (pair) {
    const label = make('label', null, pair[1]);
    label.htmlFor = pair[0];
    bar.appendChild(label);
  });
  return bar;
}

// The sprite symbols the snapshot's icons point at, and any gradient or clip
// those symbols point at in turn.
function sprite(root) {
  const wanted = new Set();
  root.querySelectorAll('use').forEach(function (use) {
    const ref = use.getAttribute('href') || '';
    if (ref.charAt(0) === '#') wanted.add(ref.slice(1));
  });
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('style', 'position:absolute;width:0;height:0;overflow:hidden');
  wanted.forEach(function (id) {
    const source = document.getElementById(id);
    if (!source) return;
    svg.appendChild(source.cloneNode(true));
    (source.outerHTML.match(/url\(#[^)"']+/g) || []).forEach(function (ref) {
      wanted.add(ref.slice(5));
    });
  });
  return svg;
}

function matches(doc, selector) {
  try {
    return !!doc.querySelector(matchableSelector(selector));
  } catch (_) {
    return true; // a selector this check cannot read is kept, never dropped
  }
}

function styleRule(doc, rule) {
  const body = rule.cssText.slice(rule.selectorText.length)
    .replace(/url\(\s*(?!['"]?(?:data:|#))[^)]*\)/g, 'none');
  const bySchemes = { '': [], light: [], dark: [] };
  splitSelectors(rule.selectorText).forEach(function (part) {
    const themed = themeSelector(part);
    if (matches(doc, themed.selector)) bySchemes[themed.scheme].push(themed.selector);
  });
  return Object.keys(bySchemes).map(function (scheme) {
    if (!bySchemes[scheme].length) return '';
    const css = bySchemes[scheme].join(', ') + body;
    return scheme ? '@media (prefers-color-scheme: ' + scheme + ') { ' + css + ' }\n' : css + '\n';
  }).join('');
}

// The app's rules that can style something in `doc`, in cascade order.
function appRules(doc, rules) {
  return Array.prototype.map.call(rules, function (rule) {
    if (rule.selectorText != null) return styleRule(doc, rule);
    if (rule.styleSheet) return appRules(doc, rule.styleSheet.cssRules);
    if (rule.conditionText == null || !rule.cssRules) return '';
    const inner = appRules(doc, rule.cssRules);
    const kind = rule.cssText.slice(0, rule.cssText.indexOf(' '));
    return inner ? kind + ' ' + rule.conditionText + ' {\n' + inner + '}\n' : '';
  }).join('');
}

function stylesFor(doc) {
  return Array.prototype.map.call(document.styleSheets, function (sheet) {
    let rules;
    try {
      rules = sheet.cssRules;
    } catch (exc) {
      console.warn('snapshot skipped a stylesheet it cannot read', exc);
      return '';
    }
    return appRules(doc, rules);
  }).join('');
}

// `data` is `{ meta, notes, entries, toolErrors, agent, foldAutomatic }`.
export function buildSnapshotHtml(data) {
  shotCount = 0;
  const doc = document.implementation.createHTMLDocument(data.meta.title);
  const textSize = document.documentElement.dataset.textsize;
  if (textSize) doc.documentElement.dataset.textsize = textSize;
  doc.documentElement.lang = 'en';

  const main = make('main', 'snap-main');
  main.append(chatView(data), terminalView(data));
  const parts = [
    tab('snap-chat', true), tab('snap-term', false),
    header(data.meta, data.notes), switchBar(), main,
  ];
  parts.unshift(sprite(main));
  parts.forEach(function (node) { doc.body.appendChild(doc.importNode(node, true)); });

  const style = doc.createElement('style');
  style.textContent = stylesFor(doc) + PAGE_CSS;
  const metas = [
    ['charset', 'utf-8'],
    ['http-equiv', 'Content-Security-Policy', CSP],
    ['name', 'viewport', 'width=device-width, initial-scale=1, viewport-fit=cover'],
    ['name', 'referrer', 'no-referrer'],
  ].map(function (m) {
    const node = doc.createElement('meta');
    node.setAttribute(m[0], m[1]);
    if (m[2]) node.setAttribute('content', m[2]);
    return node;
  });
  doc.head.prepend.apply(doc.head, metas);
  doc.head.appendChild(style);
  return '<!DOCTYPE html>\n' + doc.documentElement.outerHTML;
}
