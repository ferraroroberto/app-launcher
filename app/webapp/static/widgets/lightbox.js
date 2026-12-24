/* Image lightbox: a full-screen overlay for any image the app already holds
 * as a URL — a transcript thumbnail's full size. The caller owns the
 * URL; tap anywhere (or ✕) to dismiss.
 *
 * HTML viewer: a sent HTML document's card preview and its full-size modal.
 * A document never renders same-origin or scriptable: it is shown only
 * through `srcdoc` in a frame whose sandbox attribute is empty (an opaque
 * origin, no script, popup, form, modal or top navigation), and its blob
 * stays application/octet-stream, so no same-origin text/html URL exists.
 * The Changes panel's Preview feeds the same viewer a file's text: HTML in
 * that frame, Markdown as the sanitising renderer's output. A folder view's
 * image shows there too: the lightbox would sit under that dialog.
 */

import { els } from '../state.js';
import { apiFailToast, toast, writeClipboard, writeClipboardRich } from '../api.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { renderMarkdown } from './markdown.js';
import { renderMermaidIn } from '../shared/mermaid-render.js';

export function openImageLightbox(url, alt) {
  if (!url || !els.imageLightbox) return;
  els.imageLightboxImage.src = url;
  els.imageLightboxImage.alt = alt;
  els.imageLightbox.hidden = false;
}

function closeLightbox() {
  if (!els.imageLightbox) return;
  els.imageLightbox.hidden = true;
  els.imageLightboxImage.removeAttribute('src');
}

export function wireImageLightbox() {
  if (els.imageLightbox) {
    els.imageLightbox.addEventListener('click', closeLightbox);
  }
  if (els.imageLightboxClose) {
    els.imageLightboxClose.addEventListener('click', function (ev) {
      ev.stopPropagation();
      closeLightbox();
    });
  }
}

// Above this a card shows a plain tile instead of a live preview, so a phone
// never parses a large document twice; the modal still renders it.
export const HTML_PREVIEW_MAX_BYTES = 5 * 1024 * 1024;

// The server's policy for an HTML file (session_outbox.HTML_CSP) without
// `sandbox`, which a <meta> cannot carry: the frame's empty sandbox attribute
// stands in for it. A srcdoc gets no response headers, so without this a
// document could still load a remote image and tell someone it was opened.
const DOC_CSP = "default-src 'none'; img-src data: blob:; style-src 'unsafe-inline'; font-src data:";

// The document with the policy as its first element, after any doctype so
// it keeps standards mode.
function withCsp(html) {
  const lead = /^﻿?\s*(<!doctype[^>]*>)?/i.exec(html)[0];
  return lead + '<meta http-equiv="Content-Security-Policy" content="' + DOC_CSP + '">' + html.slice(lead.length);
}

function sandboxedFrame(className, title) {
  const frame = document.createElement('iframe');
  frame.className = className;
  frame.setAttribute('sandbox', '');
  frame.title = title;
  return frame;
}

// The card's body once its bytes are in: a scaled-down first screen of the
// document (a plain tile past HTML_PREVIEW_MAX_BYTES) under one button that
// opens the modal, as the head's Open does. `got` is the card's
// {blob, objectUrl}; the blob is octet-stream, so the URL only downloads.
export async function fillHtmlCard(card, got, name) {
  const btn = document.createElement('button');
  btn.dataset.track = 'lightbox.html-open';
  btn.type = 'button';
  btn.className = 'tr-file-html-open';
  btn.setAttribute('aria-label', 'Open ' + name);
  const show = function (ev) {
    ev.stopPropagation();
    openHtmlViewer(name, got, btn, 'html');
  };
  btn.addEventListener('click', show);
  // Wired before the await: the head's Open is already showing.
  card.querySelector('.tr-file-open').addEventListener('click', show);
  const box = document.createElement('div');
  box.className = 'tr-file-html';
  if (got.blob.size > HTML_PREVIEW_MAX_BYTES) {
    box.classList.add('tr-file-html-tile');
    box.innerHTML = icon('code-xml') + '<span>HTML document</span>';
  } else {
    const text = await got.blob.text();
    if (!card.isConnected) return;
    const frame = sandboxedFrame('tr-file-html-frame', name);
    frame.tabIndex = -1;
    frame.setAttribute('aria-hidden', 'true');
    frame.srcdoc = withCsp(text);
    box.appendChild(frame);
  }
  box.appendChild(btn);
  const note = document.createElement('div');
  note.className = 'tr-file-note';
  note.textContent = 'Shown without scripts';
  card.append(box, note);
  card.classList.add('tr-file-loaded');
}

// A sent Markdown file's card body: its opening, drawn by the renderer the
// viewer uses, faded into the card under one button that opens the whole file
// in the viewer, as the head's Open does. Only the opening is rendered, so a
// long report never builds its whole DOM in the transcript.
const MD_PREVIEW_CHARS = 4000;

export async function fillMarkdownCard(card, got, name) {
  const text = await got.blob.text();
  if (!card.isConnected) return;
  const btn = document.createElement('button');
  btn.dataset.track = 'lightbox.markdown-open';
  btn.type = 'button';
  btn.className = 'tr-file-md-open';
  btn.setAttribute('aria-label', 'Open ' + name);
  const show = function (ev) {
    ev.stopPropagation();
    openTextPreview(name, text, 'markdown', btn);
  };
  btn.addEventListener('click', show);
  card.querySelector('.tr-file-open').addEventListener('click', show);
  const cut = text.length > MD_PREVIEW_CHARS;
  const box = document.createElement('div');
  box.className = 'tr-file-md-box';
  const body = document.createElement('div');
  body.className = 'tr-file-md tr-md';
  body.innerHTML = renderMarkdown(cut ? text.slice(0, MD_PREVIEW_CHARS) : text);
  box.append(body, btn);
  card.appendChild(box);
  card.classList.add('tr-file-loaded');
}

// The element focus goes back to on close (Safari does not restore it from a
// showModal() on its own), whether the back-gesture marker is ours, and the
// download URL a text-fed viewer made for itself and so must revoke.
let viewerReturn = null;
let viewerPushed = false;
let viewerOwnUrl = null;
// What the copy buttons put on the clipboard: the file's source text, and the
// rendered Markdown box when the file is Markdown. Null until the text is in.
let viewerCopy = null;

// The viewer's body for a document: a frame carrying its srcdoc (HTML), or the
// renderer's escaped output in a scrolling box (Markdown).
function viewerNode(kind, name, text) {
  if (kind === 'markdown') {
    const box = document.createElement('div');
    box.className = 'html-viewer-md tr-md';
    box.innerHTML = renderMarkdown(text);
    return box;
  }
  const frame = sandboxedFrame('html-viewer-frame', name);
  frame.srcdoc = withCsp(text);
  return frame;
}

// An image in the viewer, over whatever dialog asked for it.
export function openImageViewer(name, got, returnTo) {
  openHtmlViewer(name, got, returnTo, 'image');
}

// The copy buttons for a document: Copy raw + Copy rendered for Markdown, one
// Copy for anything else, none for an image. They stay disabled until the
// text is in. `source` is a text file's own text when the viewer shows it as
// a Markdown listing, so Copy gives the file and not the listing.
function setCopyButtons(kind, source) {
  const rendered = kind === 'markdown' && source === undefined;
  viewerCopy = null;
  els.htmlViewerCopyRow.hidden = kind === 'image';
  els.htmlViewerCopy.disabled = true;
  els.htmlViewerCopyLabel.textContent = rendered ? 'Copy raw' : 'Copy';
  els.htmlViewerCopyRendered.hidden = !rendered;
  els.htmlViewerCopyRendered.disabled = true;
}

function enableCopy(text, source, node, kind) {
  const rendered = kind === 'markdown' && source === undefined;
  viewerCopy = { raw: source === undefined ? text : source, node: rendered ? node : null };
  els.htmlViewerCopy.disabled = false;
  els.htmlViewerCopyRendered.disabled = !rendered;
}

// A tap's write: the clipboard call starts inside the handler (iOS refuses it
// anywhere else) and the toast sits in the dialog, above the page's own.
function copyViewer(rendered) {
  const held = viewerCopy;
  if (!held) return;
  const opts = { host: els.htmlViewerToast };
  let write;
  if (rendered && held.node) {
    // The live box's text keeps its line breaks; the markup is the sanitised
    // renderer output, minus any diagram's drawing.
    const copy = held.node.cloneNode(true);
    copy.querySelectorAll('svg').forEach(function (n) { n.remove(); });
    write = writeClipboardRich(copy.innerHTML, held.node.innerText, { host: els.htmlViewerCopy });
  } else {
    write = writeClipboard(held.raw, { host: els.htmlViewerCopy });
  }
  write.then(
    function () { toast('Copied', 'good', Object.assign({ icon: 'copy' }, opts)); },
    function (exc) { apiFailToast('Copy failed', exc, opts); }
  );
}

function openHtmlViewer(name, got, returnTo, kind, source) {
  const dlg = els.htmlViewer;
  if (!dlg || dlg.open) return;
  viewerReturn = returnTo;
  setCopyButtons(kind, source);
  els.htmlViewerName.textContent = name;
  els.htmlViewerDownload.href = got.objectUrl;
  els.htmlViewerDownload.download = name;
  dlg.showModal();
  // The phone's back gesture closes the viewer instead of leaving the app.
  history.pushState({ htmlViewer: true }, '');
  viewerPushed = true;
  // Only a document is shown under the no-script policy the note states.
  els.htmlViewerNote.hidden = kind === 'image';
  if (kind === 'image') {
    const img = document.createElement('img');
    img.className = 'html-viewer-image';
    img.alt = name;
    img.src = got.objectUrl;
    els.htmlViewerBody.replaceChildren(img);
    return;
  }
  // A new frame carrying its srcdoc before it is inserted: re-pointing one
  // frame would add a joint-history entry, which the back gesture would then
  // step through instead of closing the viewer.
  got.blob.text().then(function (text) {
    if (!dlg.open || viewerReturn !== returnTo) return;
    const node = viewerNode(kind, name, text);
    els.htmlViewerBody.replaceChildren(node);
    // Same renderer as the Documents sheet; a Markdown file's Mermaid fences
    // become diagrams once the box is in the page.
    if (kind === 'markdown') renderMermaidIn(node);
    enableCopy(text, source, node, kind);
  });
}

// Preview a file's text in the viewer: `kind` is 'html' or 'markdown'. The
// download is the source as octet-stream, so it saves rather than renders.
// A caller showing a file as a Markdown listing passes the file's own text as
// `source`, which Copy then gives instead of the listing.
export function openTextPreview(name, text, kind, returnTo, source) {
  if (!els.htmlViewer || els.htmlViewer.open) return;
  const blob = new Blob([text], { type: 'application/octet-stream' });
  viewerOwnUrl = URL.createObjectURL(blob);
  openHtmlViewer(name, { blob: blob, objectUrl: viewerOwnUrl }, returnTo, kind, source);
}

function onViewerClosed() {
  els.htmlViewerBody.replaceChildren();
  viewerCopy = null;
  els.htmlViewerToast.hidden = true;
  els.htmlViewerDownload.removeAttribute('href');
  if (viewerOwnUrl) {
    URL.revokeObjectURL(viewerOwnUrl);
    viewerOwnUrl = null;
  }
  if (viewerPushed) {
    viewerPushed = false;
    if (history.state && history.state.htmlViewer) history.back();
  }
  if (viewerReturn && viewerReturn.isConnected) viewerReturn.focus();
  viewerReturn = null;
}

export function wireHtmlViewer() {
  const dlg = els.htmlViewer;
  if (!dlg) return;
  dlg.addEventListener('close', onViewerClosed);
  // A click on the dialog element itself is the backdrop: the card covers
  // the rest of it.
  dlg.addEventListener('click', function (ev) {
    if (ev.target === dlg) dlg.close();
  });
  els.htmlViewerClose.addEventListener('click', function () { dlg.close(); });
  els.htmlViewerCopy.addEventListener('click', function () { copyViewer(false); });
  els.htmlViewerCopyRendered.addEventListener('click', function () { copyViewer(true); });
  window.addEventListener('popstate', function () {
    if (!viewerPushed) return;
    viewerPushed = false;
    if (dlg.open) dlg.close();
  });
}
