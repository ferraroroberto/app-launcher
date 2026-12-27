/* File chips in a transcript reply. */

import { icon } from '../_vendored/shell/icons/icons.js';
import { fileKey } from './edited-card.js';
import { baseName } from './transcript-text.js';

// --- file chips --------------------------------------------------------
//
// A reply that names a file, in a code span or as a bare path in its prose,
// gets a file chip there: the code chip in the accent, a file glyph and the
// file's name, and a tap opens the chip's menu (chat-file-menu.js). A folder's
// chip has a folder glyph and its tap opens the folder view. Two kinds
// of name chip: a file this session edited, and any other path the server's
// probe says it may show (the session's folder, a worktree of it, a scratch
// root, the machine's temp folder). An edited name links only when it is
// unambiguous: the span must be the file's whole path or a trailing run of
// its folders and name (`styles.css`, `static/styles.css`, the full path)
// that no other edited file ends with. A code span holding a path with a
// folder that the probe refused becomes a muted chip whose menu says why, so
// an out-of-reach, secret or missing file is never read and never silently plain.
// A `file:` link (markdown.js) is judged by its target and keeps the link's
// text as the chip's label. Everything else stays the plain code chip. A
// post-render DOM pass, like
// linkify(), so the markdown renderer stays string-only; the Life OS viewer
// has no session to open a panel against and never runs it. Which files count
// as edited, what the probe said, and what a tap opens, are the Chat pane's
// (chat-turn-cards.js syncFileChips).

// Prose punctuation that is no name of its own: "/", "./", "..".
const NO_NAME_RE = /^[.\\/~:]*$/;
// A line reference after the name: ":12", ":12:3", ":12-20".
const LINE_REF_RE = /:\d+(?:[:-]\d+)?$/;
// A bare path's characters. Loose on purpose: only a run that resolves to an
// edited or probed file becomes a chip.
const PATH_RUN_RE = /[\w.@~+\-/\\:]+/g;
const PATH_TRAIL_RE = /[.,;:!?]+$/;
// An extension: a letter first, so `1.5` or `v2.0` is not a file name.
const EXT_RE = /[^.\\/]\.[a-z][a-z0-9]{0,7}$/i;
const MAX_NAME = 1024;
// Probe refusals worth a muted chip: the file is out of reach, secret or not there.
// Any other (the session ended, the probe failed) leaves the span plain.
const SAYS_WHY = new Set(['out_of_root', 'not_found', 'not_a_file', 'secret_file', 'too_large', 'type_not_allowed']);

// `text` without its line reference: `{name, ref}`, or null when it cannot
// be a path (empty, spaced, a URL, too long). `bare` (prose, not a code span)
// also asks it to look like a path, with a folder or an extension, so an
// extensionless word never links.
function pathName(text, bare) {
  let t = String(text || '').trim();
  if (!t || t.length > MAX_NAME || /\s/.test(t) || t.indexOf('://') >= 0) return null;
  const ref = t.match(LINE_REF_RE);
  if (ref) t = t.slice(0, -ref[0].length);
  if (!t) return null;
  const folder = /[\\/]/.test(t);
  if (bare && ((!folder && !EXT_RE.test(t)) || NO_NAME_RE.test(t))) return null;
  return { name: t, ref: ref ? ref[0] : '', folder: folder };
}

// Worth asking the server about: a folder or an extension, in a span or not.
function probeable(p) {
  return !!p && (p.folder || EXT_RE.test(p.name));
}

// The edited file `name` names, or null.
function editedFile(name, files) {
  const k = fileKey(name).replace(/^(\.\/)+/, '');
  if (!k) return null;
  const hits = files.filter(function (f) { return f.key === k || f.key.endsWith('/' + k); });
  return hits.length === 1 ? hits[0] : null;
}

// What a code element names: a file link's target, a path whatever it holds,
// else its text.
function codeName(code) {
  const target = code.dataset.filePath;
  if (!target) return pathName(code.textContent, false);
  return target.length > MAX_NAME ? null : { name: target, ref: '', folder: true };
}

// What chip, if any, name `p` gets: `{name, ref, edited, probe, off}` or null.
function resolveChip(p, files, probes, bare) {
  if (!p) return null;
  const edited = files.length ? editedFile(p.name, files) : null;
  // An edited file's answer is kept under its own path: the reply's name may
  // be short, and the server takes a short name as a file at the folder's top.
  const probe = probes.get(edited ? edited.path : p.name) || null;
  const shown = !!probe && probe.ok;
  const refused = !!probe && !probe.ok && SAYS_WHY.has(probe.reason);
  if (edited || shown) {
    return { name: p.name, ref: p.ref, edited: edited, probe: shown || refused ? probe : null, off: false };
  }
  if (!bare && p.folder && refused) return { name: p.name, ref: p.ref, edited: null, probe: probe, off: true };
  return null;
}

// Every name in reply `body` worth probing, as the chips will look it up.
export function pathCandidates(body) {
  const out = new Set();
  body.querySelectorAll('code').forEach(function (code) {
    if (code.closest('pre, a, button')) return;
    const p = codeName(code);
    if (probeable(p)) out.add(p.name);
  });
  textNodes(body).forEach(function (node) {
    let m;
    PATH_RUN_RE.lastIndex = 0;
    while ((m = PATH_RUN_RE.exec(node.nodeValue))) {
      const p = pathName(m[0].replace(PATH_TRAIL_RE, ''), true);
      if (probeable(p)) out.add(p.name);
    }
  });
  return Array.from(out);
}

// `orig` is the node the chip stands in for, put back when the chips are redone.
// `onChip(chip, hit)` wires the chip's menu.
function fileChip(hit, orig, onChip) {
  const path = hit.edited ? hit.edited.path : (hit.probe && hit.probe.path) || hit.name;
  const base = hit.label || baseName(path);
  const folder = !!hit.probe && hit.probe.ok && hit.probe.kind === 'folder';
  const chip = document.createElement('button');
  chip.dataset.track = 'chat.file-chip';
  chip.type = 'button';
  chip.className = 'tr-file-chip' + (hit.off ? ' tr-file-chip-off' : '');
  chip.title = hit.off ? path + ' — ' + hit.probe.message : path;
  chip.setAttribute('aria-label', hit.off ? 'Why ' + base + ' can’t be opened'
    : (folder ? 'Open folder ' + base : 'Actions for ' + base));
  chip.setAttribute('aria-haspopup', folder ? 'dialog' : 'menu');
  chip.dataset.path = path;
  chip.dataset.userContent = '';
  chip.innerHTML = icon(folder ? 'folder' : 'file-text');
  const name = document.createElement('span');
  name.className = 'tr-file-chip-name';
  name.textContent = base + hit.ref;
  chip.appendChild(name);
  chip._trOrig = orig;
  onChip(chip, hit);
  return chip;
}

// Text a bare path may sit in: prose, never a link, a code span or listing,
// a fenced block's header or a control.
function chipText(node) {
  const p = node.parentElement;
  return !!p && !p.closest('a, code, pre, button, .md-block');
}

function textNodes(body) {
  const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT, {
    acceptNode: function (node) { return chipText(node) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT; },
  });
  const nodes = [];
  let n;
  while ((n = walker.nextNode())) nodes.push(n);
  return nodes;
}

// Chip every name in reply `body` that resolves to one of `files` (as
// edited-card.js's foldEdits names them) or to a `probes` answer (a Map of
// asked path to the server's probe result; an edited file's is its `path`).
export function chipFiles(body, files, probes, onChip) {
  body.querySelectorAll('code').forEach(function (code) {
    if (code.closest('pre, a, button')) return;
    const hit = resolveChip(codeName(code), files, probes, false);
    if (!hit) return;
    if (code.dataset.filePath) hit.label = code.textContent;
    code.replaceWith(fileChip(hit, code, onChip));
  });
  textNodes(body).forEach(function (textNode) {
    const text = textNode.nodeValue;
    const frag = document.createDocumentFragment();
    let last = 0;
    let m;
    PATH_RUN_RE.lastIndex = 0;
    while ((m = PATH_RUN_RE.exec(text))) {
      const run = m[0].replace(PATH_TRAIL_RE, '');
      const hit = run && resolveChip(pathName(run, true), files, probes, true);
      if (!hit) continue;
      if (m.index > last) frag.appendChild(document.createTextNode(text.slice(last, m.index)));
      frag.appendChild(fileChip(hit, document.createTextNode(run), onChip));
      last = m.index + run.length;
    }
    if (!last) return;
    if (last < text.length) frag.appendChild(document.createTextNode(text.slice(last)));
    textNode.parentNode.replaceChild(frag, textNode);
  });
}

export function unchipFiles(body) {
  body.querySelectorAll('.tr-file-chip').forEach(function (chip) { chip.replaceWith(chip._trOrig); });
  body.normalize();
}
