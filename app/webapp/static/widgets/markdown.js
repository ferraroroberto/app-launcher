/* The SPA's minimal markdown renderer — feature-agnostic, shared.

Kept separate from `skill-repo.js`: the Coding tab's Chat pane
(`session-transcript.js`) imports the renderer too, so living under the
Life OS module name would be misleading and couples two unrelated tabs
through it. Being its own module also keeps verification honest —
`.fleet.toml`'s `lifeos` e2e surface would otherwise narrow a
`skill-repo.js`-only diff to the Life OS tests, which do NOT include
`test_session_transcript.py`, leaving the renderer's other consumer
unexercised. Unclassified on its own, a diff here escalates to the full
suite and both consumers are covered.

NOT in `dom-utils.js`: that module declares itself dependency-free and ten
modules import it, and a leaf of its own keeps that property intact.
`escapeHtml` lives in `dom-utils.js`; this module imports nothing DOM- or
storage-bound and runs under plain Node, which is how
`tests/js/markdown.test.mjs` pins the parser without a browser.
*/

import { escapeHtml } from './dom-utils.js';
import { icon } from '../_vendored/shell/icons/icons.js';

// Escape-first, then apply a small, safe subset (headings, bold, italic,
// inline code, fenced code, links, bulleted and numbered lists, GFM tables,
// blockquotes, paragraphs). Content comes from the user's own private files over a
// passkey-gated tailnet link, but we still escape every byte before
// formatting so a stray `<script>` in a note can never execute.
//
// `docLinks` (`{href: document id}`, from the Documents reader) turns a
// relative link it names into an in-reader link. Any other link to a file or
// heading shows only its label, since the reader cannot open it; a code span,
// an image and an address with a URL scheme stay as written.
const DOC_LINK = /(<code>.*?<\/code>)|(!?)\[([^\]]+)\]\(([^\s()]+)\)/g;
// Two characters or more before the colon: a single one is a Windows drive.
const URL_SCHEME = /^[a-z][a-z0-9+.-]+:/i;

// A `file:` link, as Antigravity names a file: the label becomes a code chip
// carrying the target's path, which Chat's chip pass (transcript-chips.js)
// turns into a file chip. The first branch steps over a code span, so a quoted
// link stays as written.
const FILE_LINK = /(`[^`]+`)|!?\[((?:`[^`]*`|\[[^\][`]*\]|[^\][`])+)\]\(\s*file:\/\/(?:localhost)?(\/(?:[^()]|\([^()]*\))+)\)/g;

function fileLink(label, target) {
  const path = target.trim()
    .replace(/#L\d+(?:-L?\d+)?$/, '')
    .replace(/(?:%[0-9a-f]{2})+/gi, function (run) {
      try { return escapeHtml(decodeURIComponent(run)); } catch (_) { return run; }
    })
    .replace(/^\/(?=[a-z]:)/i, '');
  return '<code class="md-file-link" data-file-path="' + path + '" title="' + path + '">'
    + label.replace(/`/g, '') + '</code>';
}

// An agent's hard wrap can break a `file:` target; it is rejoined before the
// lines are walked. A fenced listing (the first branch) is not touched.
const SPLIT_TARGET = /^([ \t]*```[\s\S]*?(?:^[ \t]*```|(?![\s\S])))|\]\(\s*file:(?:[^()\r\n]|\([^()\r\n]*\)|\r?\n(?![ \t]*\r?\n))*\)/gm;

function joinSplitTargets(text) {
  return String(text).replace(SPLIT_TARGET, function (whole, fence) {
    return fence || whole.replace(/\s*\n\s*/g, '');
  });
}

function inlineMd(s, docLinks) {
  // File links are held out while the other rules run, so none of them can
  // rewrite a path inside its attribute.
  const held = [];
  const rest = s.replace(FILE_LINK, function (whole, code, label, target) {
    return code || '\u0000' + (held.push(fileLink(label, target)) - 1) + '\u0000';
  });
  const restore = function (html) {
    return html.replace(/\u0000(\d+)\u0000/g, function (whole, i) { return held[i] || ''; });
  };
  const html = rest
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/\*([^*]+)\*/g, '<em>$1</em>')
    .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
      '<a href="$2" target="_blank" rel="noopener">$1</a>');
  if (!docLinks) return restore(html);
  return restore(html.replace(DOC_LINK, function (whole, code, bang, label, href) {
    if (code || bang) return whole;
    if (!Object.prototype.hasOwnProperty.call(docLinks, href)) {
      return URL_SCHEME.test(href) ? whole : label;
    }
    return '<a href="#" class="md-doc-link" data-track="document.link" data-doc-link="'
      + escapeHtml(docLinks[href]) + '">' + label + '</a>';
  }));
}

// GFM tables. A row's cells split on `|`, except inside a backtick
// code span or when escaped as `\|`; one optional leading and trailing pipe
// is dropped. Runs on already-escaped text, so every cell stays escaped.
function splitRow(line) {
  let body = line.trim();
  if (body.startsWith('|')) body = body.slice(1);
  if (body.endsWith('|') && !body.endsWith('\\|')) body = body.slice(0, -1);
  const cells = [];
  let cell = '';
  let inSpan = false;
  for (let i = 0; i < body.length; i++) {
    const ch = body[i];
    if (ch === '\\' && body[i + 1] === '|') { cell += '|'; i++; continue; }
    if (ch === '`') inSpan = !inSpan;
    if (ch === '|' && !inSpan) { cells.push(cell.trim()); cell = ''; continue; }
    cell += ch;
  }
  cells.push(cell.trim());
  return cells;
}

// The delimiter row decides both "is this a table" and each column's
// alignment: `---` none, `:--` left, `--:` right, `:-:` center.
function parseDelimiter(line) {
  if (!line.includes('-')) return null;
  const cells = splitRow(line);
  const aligns = [];
  for (const c of cells) {
    const m = c.match(/^(:?)-+(:?)$/);
    if (!m) return null;
    aligns.push(m[1] && m[2] ? 'center' : m[2] ? 'right' : m[1] ? 'left' : '');
  }
  return aligns;
}

function renderCell(tag, content, align, docLinks) {
  const cls = align ? ' class="md-al-' + align + '"' : '';
  return '<' + tag + cls + '>' + inlineMd(content, docLinks) + '</' + tag + '>';
}

// Wrapped so a table wider than its container scrolls sideways inside it --
// the page never does (styles/chat.css `.md-table-wrap`).
function renderTable(header, aligns, rows, docLinks) {
  const width = header.length;
  const row = function (cells, tag) {
    let html = '<tr>';
    for (let i = 0; i < width; i++) html += renderCell(tag, cells[i] || '', aligns[i], docLinks);
    return html + '</tr>';
  };
  let html = '<div class="md-table-wrap"><table class="md-table"><thead>'
    + row(header, 'th') + '</thead>';
  if (rows.length) {
    html += '<tbody>' + rows.map(function (r) { return row(r, 'td'); }).join('') + '</tbody>';
  }
  return html + '</table></div>';
}

// A `>` line, already escaped: one marker and one optional space come off.
// Null for anything that is not a quote line.
const QUOTE_LINE = /^\s*&gt; ?(.*)$/;

// Blockquotes. A quote is usually a draft the owner will paste
// somewhere else, so its single line breaks are kept (`<br>`) rather than
// joined into a paragraph, a bare `>` line is a paragraph break, and the
// quote carries a copy button whose `data-copy` is its plain text: markers
// stripped, breaks and blank-line gaps kept. `inner` is already escaped, so
// the attribute is safe as-is and `getAttribute` hands back the source text;
// `&#10;` carries each newline through the attribute. Runs of blank lines
// collapse to one gap, and leading/trailing ones are dropped.
function renderQuote(inner, docLinks) {
  const lines = [];
  for (const l of inner) {
    const blank = !l.trim();
    if (blank && (!lines.length || !lines[lines.length - 1].trim())) continue;
    lines.push(blank ? '' : l);
  }
  while (lines.length && !lines[lines.length - 1].trim()) lines.pop();
  const paras = [];
  let cur = [];
  for (const l of lines) {
    if (l) { cur.push(inlineMd(l, docLinks)); continue; }
    paras.push(cur); cur = [];
  }
  if (cur.length) paras.push(cur);
  const body = paras.map(function (p) { return '<p>' + p.join('<br>') + '</p>'; }).join('');
  return '<blockquote class="md-quote"><div class="md-quote-body">' + body + '</div>'
    + '<button type="button" class="icon-button md-quote-copy" aria-label="Copy quote"'
    + ' data-copy="' + lines.join('&#10;') + '">' + icon('copy') + '</button></blockquote>';
}

// A fenced block: a card-surface frame whose small header carries the
// fence's language and a copy button. `lang` is the first word of the info
// string, kept only when it is a plain token -- it lands in element text, and
// everything on the line was escaped already. `codeLines` is the
// already-escaped listing; the same text rides `data-copy` (newlines as
// `&#10;`) so the click handler in `quote-copy.js` hands back the source
// exactly as fenced.
const FENCE_LANG = /^[A-Za-z0-9_+#.-]{1,20}$/;

function renderFence(info, codeLines) {
  const word = info.trim().split(/\s+/)[0] || '';
  const lang = FENCE_LANG.test(word) ? word : '';
  return '<div class="md-block"><div class="md-block-head">'
    + '<span class="md-block-lang">' + lang + '</span>'
    + '<button type="button" class="icon-button md-block-copy" aria-label="Copy code"'
    + ' data-copy="' + codeLines.join('&#10;') + '">' + icon('copy') + '</button></div>'
    + '<pre class="md-code"><code>' + codeLines.join('\n') + '</code></pre></div>';
}

// A whole line that is one HTML comment, already escaped. A repo document
// carries generated-section markers this way; they read as noise on a page.
const COMMENT_LINE = /^\s*&lt;!--.*--&gt;\s*$/;

// The open list while the lines are walked. A hard-wrapped item continues on
// indented lines, so an item is held until the next one or the list's end.
// Numbered items open an <ol>, keeping a first number other than 1; a change
// of list kind closes the open list first.
function listBuilder(out, docLinks) {
  // The open list's tag, 'ul' or 'ol'; null outside a list.
  let tag = null;
  let item = null;

  function flushItem() {
    if (item) { out.push('<li>' + inlineMd(item.join(' '), docLinks) + '</li>'); item = null; }
  }
  function close() {
    flushItem();
    if (tag) { out.push('</' + tag + '>'); tag = null; }
  }
  // `bullet` / `numbered` are the line's match, exactly one of them set.
  function add(bullet, numbered) {
    const kind = bullet ? 'ul' : 'ol';
    if (tag !== kind) {
      close();
      const start = numbered && numbered[1] !== '1' ? ' start="' + Number(numbered[1]) + '"' : '';
      out.push('<' + kind + start + '>');
      tag = kind;
    }
    flushItem();
    item = [bullet ? bullet[1] : numbered[2]];
  }
  // True when `line` is the open item's indented continuation.
  function wrap(line) {
    if (!item || !/^\s/.test(line)) return false;
    item.push(line.trim());
    return true;
  }
  return { add, wrap, close };
}

// `opts.hideComments` drops such a line as a blank one; Chat leaves it off, so
// a reply that quotes a comment still shows it. `opts.frontmatter` shows a
// leading `---` block as a YAML listing instead of one run-on paragraph.
// `opts.docLinks` is `inlineMd`'s.
export function renderMarkdown(text, opts) {
  const hideComments = !!(opts && opts.hideComments);
  const docLinks = (opts && opts.docLinks) || null;
  // A file saved with Windows line endings must read like any other: a stray
  // `\r` would stop every line pattern below (a heading's `.*$`) from matching.
  const lines = escapeHtml(joinSplitTargets(text)).split(/\r\n|\r|\n/);
  const out = [];
  let inCode = false;
  let fenceInfo = '';
  let codeLines = [];
  const list = listBuilder(out, docLinks);
  let para = [];

  function flushPara() {
    if (para.length) {
      out.push('<p>' + inlineMd(para.join(' '), docLinks) + '</p>');
      para = [];
    }
  }

  let first = 0;
  if (opts && opts.frontmatter && lines[0] === '---') {
    const end = lines.indexOf('---', 1);
    if (end > 0) { out.push(renderFence('yaml', lines.slice(1, end))); first = end + 1; }
  }

  for (let i = first; i < lines.length; i++) {
    const line = lines[i];
    if (line.trim().startsWith('```')) {
      flushPara(); list.close();
      if (inCode) { out.push(renderFence(fenceInfo, codeLines)); inCode = false; }
      else { fenceInfo = line.trim().slice(3); codeLines = []; inCode = true; }
      continue;
    }
    if (inCode) { codeLines.push(line); continue; }
    if (hideComments && COMMENT_LINE.test(line)) { flushPara(); list.close(); continue; }

    // A table needs a piped header row followed by a delimiter row with the
    // same cell count; anything short of that stays a paragraph. Body rows
    // run to the first blank or pipe-less line.
    if (line.includes('|') && i + 1 < lines.length) {
      const header = splitRow(line);
      const aligns = parseDelimiter(lines[i + 1]);
      if (aligns && aligns.length === header.length) {
        flushPara(); list.close();
        const rows = [];
        i += 2;
        while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
          rows.push(splitRow(lines[i]));
          i++;
        }
        i--;
        out.push(renderTable(header, aligns, rows, docLinks));
        continue;
      }
    }

    if (QUOTE_LINE.test(line)) {
      flushPara(); list.close();
      const inner = [];
      while (i < lines.length && QUOTE_LINE.test(lines[i])) {
        inner.push(lines[i].match(QUOTE_LINE)[1]);
        i++;
      }
      i--;
      out.push(renderQuote(inner, docLinks));
      continue;
    }

    const h = line.match(/^(#{1,6})\s+(.*)$/);
    if (h) {
      flushPara(); list.close();
      const level = h[1].length;
      out.push('<h' + level + '>' + inlineMd(h[2], docLinks) + '</h' + level + '>');
      continue;
    }
    const bullet = line.match(/^\s*[-*]\s+(.*)$/);
    const numbered = bullet ? null : line.match(/^\s*(\d+)[.)]\s+(.*)$/);
    if (bullet || numbered) {
      flushPara();
      list.add(bullet, numbered);
      continue;
    }
    if (!line.trim()) { flushPara(); list.close(); continue; }
    if (list.wrap(line)) continue;
    list.close();
    para.push(line.trim());
  }
  if (inCode) out.push(renderFence(fenceInfo, codeLines));
  flushPara(); list.close();
  return out.join('\n');
}
