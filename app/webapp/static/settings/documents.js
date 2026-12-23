/* Settings > Documents: the fleet's sources of truth, read on the phone.
 *
 * GET /api/documents lists the configured documents (title, repo, last
 * changed); a tap opens the reading sheet, which fetches
 * GET /api/documents/{id} behind the passkey gate and renders it with the
 * shared Markdown renderer in the same `.tr-md` box the Changed files Preview
 * uses, then draws its Mermaid blocks. The browser only ever sends an id from
 * the list, never a path.
 *
 * A "Copy Markdown" button copies the open document's raw file text, and a
 * row elsewhere in Settings (`data-open-document="<id>"`, e.g. the Chief
 * sheet's Grok Bot directive and Chief prompt) opens the same sheet over its
 * own sheet.
 *
 * A relative link to another listed document (the read's `links`, href to id)
 * opens it in this sheet, and Back returns to the one it was followed from.
 *
 * The server returns the rows already in section order; the page groups them
 * by first appearance. The Chief's section is a fold, closed until opened, so
 * its long notes do not push the rest down. When no row names a section the
 * list is one group with no sub-heading, as before.
 *
 * The group is hidden when nothing is configured. A list that could not be
 * read is a muted row with Retry, never an empty group.
 */

import { els } from '../state.js';
import { apiFailToast, jsonApi, toast, writeClipboard } from '../api.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { renderMarkdown } from '../widgets/markdown.js';
import { renderMermaidIn } from '../shared/mermaid-render.js';
import { agoText } from '../shared/format.js';
import { setInnerBack, showPath } from './settings-sheets.js';

let documents = [];
let listed = false;
// The open document's request number: a slower answer for an earlier tap, or
// for a sheet since closed, is ignored.
let openSeq = 0;
let openId = null;
// The open document's page on github.com, or null when its repo has no GitHub
// remote (the button is then hidden). Only https://github.com links are kept.
let githubUrl = null;
// The open document's raw text, or null until it has been read; the copy
// button is hidden while it is null.
let rawText = null;
// The documents a link was followed from, the nearest last, each with the
// reading position Back returns to.
const trail = [];

function changedText(iso) {
  const ago = agoText(iso);
  return ago ? 'Updated ' + ago : 'Unavailable';
}

function rowFor(doc) {
  const row = els.documentRowTemplate.content.firstElementChild.cloneNode(true);
  row.dataset.docId = doc.id;
  row.querySelector('.settings-row-label').textContent = doc.title;
  row.querySelector('.settings-row-hint').textContent = doc.repo + ' · ' + changedText(doc.updated);
  return row;
}

const OTHER = 'Other';
// Sections shown as a closed fold with a count; a fold the owner opened stays
// open when the list is read again on the next visit to Settings.
const FOLDED = new Set(['Chief']);
const openFolds = new Set();

function foldFor(name, rows) {
  const fold = document.createElement('details');
  fold.className = 'card card--collapsible settings-group document-fold';
  fold.dataset.section = name;
  fold.open = openFolds.has(name);
  const summary = document.createElement('summary');
  summary.className = 'collapse-summary';
  summary.dataset.track = 'settings.documents-fold';
  const main = document.createElement('span');
  main.className = 'collapse-main';
  const title = document.createElement('h3');
  title.className = 'collapse-title';
  title.textContent = name;
  const count = document.createElement('span');
  count.className = 'collapse-count';
  count.textContent = String(rows.length);
  main.append(title, count);
  const chevron = document.createElement('span');
  chevron.className = 'collapse-chevron';
  chevron.setAttribute('aria-hidden', 'true');
  chevron.textContent = '›';
  summary.append(main, chevron);
  const body = document.createElement('div');
  body.className = 'collapse-body';
  body.append(...rows);
  fold.append(summary, body);
  return fold;
}

// One group per section: its label, which says Documents too once there is
// more than one section, over its card.
function cardFor(name, rows, titled) {
  const heading = document.createElement('h3');
  heading.className = 'settings-group-label';
  heading.textContent = titled ? 'Documents \u00b7 ' + name : 'Documents';
  const card = document.createElement('section');
  card.className = 'card settings-group';
  card.dataset.section = name;
  card.setAttribute('aria-label', heading.textContent);
  card.append(...rows);
  return [heading, card];
}

function renderList() {
  const groups = new Map();
  for (const doc of documents) {
    const name = doc.section || OTHER;
    if (!groups.has(name)) groups.set(name, []);
    groups.get(name).push(rowFor(doc));
  }
  // A list with one section and no fold is one group, labelled Documents.
  const titled = groups.size > 1;
  const nodes = [];
  for (const [name, rows] of groups) {
    if (FOLDED.has(name)) nodes.push(foldFor(name, rows));
    else nodes.push(...cardFor(name, rows, titled));
  }
  els.documentsGroup.replaceChildren(...nodes);
  els.documentsSection.hidden = !documents.length;
}

async function fetchList(quiet) {
  try {
    const body = await jsonApi('/api/documents');
    documents = (body && body.documents) || [];
    listed = true;
    els.documentsError.hidden = true;
    renderList();
  } catch (exc) {
    // Rows already on screen stay; a list never read shows the Retry row.
    if (!listed) {
      els.documentsGroup.replaceChildren();
      els.documentsSection.hidden = false;
      els.documentsError.hidden = false;
    }
    if (!quiet) apiFailToast('Documents', exc);
  }
}

function setGithub(url) {
  githubUrl = typeof url === 'string' && url.startsWith('https://github.com/') ? url : null;
  els.documentGithub.hidden = !githubUrl;
}

function setRaw(text) {
  rawText = typeof text === 'string' ? text : null;
  els.documentCopy.hidden = rawText === null;
}

// iOS allows a clipboard write only inside the tap: the write starts
// synchronously from the click, never after an await.
function copyRaw() {
  if (rawText === null) return;
  writeClipboard(rawText).then(
    function () { toast('Markdown copied', 'good', { icon: 'clipboard' }); },
    function (exc) { apiFailToast('Couldn’t copy the Markdown', exc); }
  );
}

function showState(message, withRetry) {
  els.documentBody.replaceChildren();
  els.documentState.hidden = false;
  els.documentStateMessage.textContent = message;
  els.documentRetry.hidden = !withRetry;
}

// The sheet's scroll box: the body's parent, not the body itself.
function scroller() {
  return els.documentBody.parentElement;
}

function setBackLabel() {
  const button = els.documentSheet.querySelector('[data-sheet-back]');
  const label = trail.length ? 'Back to the previous document' : 'Back to Settings';
  button.setAttribute('aria-label', label);
  button.title = label;
}

// A fresh open from a row, which forgets any followed links.
function openDocument(id) {
  trail.length = 0;
  loadDocument(id);
}

function followLink(id) {
  trail.push({ id: openId, top: scroller().scrollTop });
  loadDocument(id);
}

function stepBack() {
  const previous = trail.pop();
  if (!previous) return false;
  loadDocument(previous.id, previous.top);
  return true;
}

async function loadDocument(id, top) {
  const mine = (openSeq += 1);
  openId = id;
  setBackLabel();
  const doc = documents.find(function (d) { return d.id === id; });
  els.documentSheetTitle.textContent = doc ? doc.title : 'Document';
  els.documentUpdated.textContent = '';
  setGithub(null);
  setRaw(null);
  showState('Loading…', false);
  let body;
  try {
    body = await terminalJsonApi('/api/documents/' + encodeURIComponent(id));
  } catch (exc) {
    if (mine !== openSeq) return;
    // An id this PC's settings don't list stays unlisted on a retry, so it gets none.
    if (exc && exc.body && exc.body.kind === 'unlisted') {
      showState(exc.message, false);
      return;
    }
    showState("Couldn't read this document: " + (exc.message || exc), true);
    return;
  }
  if (mine !== openSeq) return;
  els.documentState.hidden = true;
  els.documentSheetTitle.textContent = body.title || els.documentSheetTitle.textContent;
  els.documentUpdated.textContent = changedText(body.updated) + ' · ' + body.repo;
  setGithub(body.github_url);
  setRaw(body.content || '');
  els.documentBody.innerHTML = renderMarkdown(body.content || '',
    { hideComments: true, frontmatter: true, docLinks: body.links });
  scroller().scrollTop = 0;
  await renderMermaidIn(els.documentBody);
  // Restored after the diagrams, which change the document's height.
  if (top && mine === openSeq) scroller().scrollTop = top;
}

function closeDocument() {
  openSeq += 1;
  openId = null;
  trail.length = 0;
  setGithub(null);
  setRaw(null);
  els.documentBody.replaceChildren();
}

export function wireDocuments() {
  if (!els.documentsGroup || !els.documentSheet) return;
  els.documentsGroup.addEventListener('click', function (ev) {
    const row = ev.target.closest('[data-doc-id]');
    if (!row) return;
    showPath(['documentSheet']);
    openDocument(row.dataset.docId);
  });
  // A row outside the list (the Chief sheet's) opens a document by its id,
  // stacked on its own sheet so Back returns there.
  document.addEventListener('click', function (ev) {
    const opener = ev.target.closest('[data-open-document]');
    if (!opener) return;
    const sheetId = opener.closest('dialog.settings-sheet').id;
    showPath([sheetId, 'documentSheet']);
    openDocument(opener.dataset.openDocument);
  });
  els.documentBody.addEventListener('click', function (ev) {
    const link = ev.target.closest('[data-doc-link]');
    if (!link) return;
    ev.preventDefault();
    followLink(link.dataset.docLink);
  });
  setInnerBack('documentSheet', stepBack);
  els.documentCopy.addEventListener('click', copyRaw);
  els.documentRetry.addEventListener('click', function () {
    if (openId) loadDocument(openId);
  });
  els.documentGithub.addEventListener('click', function () {
    if (githubUrl) window.open(githubUrl, '_blank', 'noopener,noreferrer');
  });
  els.documentsRetry.addEventListener('click', function () { fetchList(false); });
  // `toggle` does not bubble, so one capturing listener on the group keeps
  // which folds the owner opened.
  els.documentsGroup.addEventListener('toggle', function (ev) {
    const fold = ev.target.closest('details[data-section]');
    if (!fold) return;
    if (fold.open) openFolds.add(fold.dataset.section);
    else openFolds.delete(fold.dataset.section);
  }, true);
  els.documentSheet.addEventListener('close', closeDocument);
  // Read on each visit to Settings, so a row's time is never older than the file.
  document.addEventListener('launcher:tab', function (e) {
    if (e.detail && e.detail.tab === 'settings') fetchList(true);
  });
}
