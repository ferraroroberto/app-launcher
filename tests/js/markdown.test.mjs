// Unit pin for the shared markdown renderer's GFM table block (#1141). Runs
// under plain Node — no browser — against the real ES module both the Chat
// pane and Life OS import. Invoked by tests/unit/static_ui/test_markdown_tables.py.

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { renderMarkdown } from '../../app/webapp/static/widgets/markdown.js';
import { escapeHtml } from '../../app/webapp/static/widgets/dom-utils.js';

const md = (lines) => renderMarkdown(lines.join('\n'));

// A standard table: wrapper, header, body.
{
  const html = md(['| Name | Count |', '|---|---|', '| alpha | 3 |', '| beta | 12 |']);
  assert.ok(html.startsWith('<div class="md-table-wrap"><table class="md-table">'), html);
  assert.match(html, /<thead><tr><th>Name<\/th><th>Count<\/th><\/tr><\/thead>/);
  assert.match(html, /<tbody><tr><td>alpha<\/td><td>3<\/td><\/tr><tr><td>beta<\/td><td>12<\/td><\/tr><\/tbody>/);
  assert.ok(!html.includes('<p>'), 'a table must not also leave a paragraph behind');
}

// Per-column alignment from the delimiter colons, on header and body cells.
{
  const html = md(['| l | c | r | n |', '|:--|:-:|--:|---|', '| 1 | 2 | 3 | 4 |']);
  assert.match(html, /<th class="md-al-left">l<\/th><th class="md-al-center">c<\/th><th class="md-al-right">r<\/th><th>n<\/th>/);
  assert.match(html, /<td class="md-al-left">1<\/td><td class="md-al-center">2<\/td><td class="md-al-right">3<\/td><td>4<\/td>/);
}

// Inline markdown still renders inside cells; HTML in a cell stays escaped.
{
  const html = md([
    '| a | b |', '|---|---|',
    '| `x()` **bold** | [docs](https://example.com/d) |',
    '| <script>alert(1)</script> | <b>raw</b> |',
  ]);
  assert.match(html, /<td><code>x\(\)<\/code> <strong>bold<\/strong><\/td>/);
  assert.match(html, /<td><a href="https:\/\/example.com\/d" target="_blank" rel="noopener">docs<\/a><\/td>/);
  assert.ok(html.includes('&lt;script&gt;alert(1)&lt;/script&gt;'), html);
  assert.ok(html.includes('&lt;b&gt;raw&lt;/b&gt;'), html);
  assert.ok(!html.includes('<script>') && !html.includes('<b>'), html);
}

// A pipe inside a code span, or escaped as \|, does not split the cell.
{
  const html = md(['| expr | note |', '|---|---|', '| `a|b` | x \\| y |']);
  assert.match(html, /<td><code>a\|b<\/code><\/td><td>x \| y<\/td>/);
}

// Leading/trailing pipes are optional.
{
  const html = md(['a | b', '--- | ---', '1 | 2']);
  assert.match(html, /<th>a<\/th><th>b<\/th>/);
  assert.match(html, /<td>1<\/td><td>2<\/td>/);
}

// Short rows pad with empty cells; extra cells are dropped.
{
  const html = md(['| a | b | c |', '|---|---|---|', '| 1 |', '| 1 | 2 | 3 | 4 |']);
  assert.match(html, /<tr><td>1<\/td><td><\/td><td><\/td><\/tr>/);
  assert.match(html, /<tr><td>1<\/td><td>2<\/td><td>3<\/td><\/tr>/);
  assert.ok(!html.includes('<td>4</td>'), html);
}

// A header-only table is still a table, with no empty <tbody>.
{
  const html = md(['| a | b |', '|---|---|']);
  assert.ok(html.includes('<thead>') && !html.includes('<tbody>'), html);
}

// The table ends at a blank line; a lead-in line before it is its own
// paragraph, and text after it is a paragraph again.
{
  const html = md(['Summary:', '| a | b |', '|---|---|', '| 1 | 2 |', '', 'After the table.']);
  assert.ok(html.startsWith('<p>Summary:</p>\n<div class="md-table-wrap">'), html);
  assert.ok(html.endsWith('</table></div>\n<p>After the table.</p>'), html);
}

// ...and at the first pipe-less line.
{
  const html = md(['| a | b |', '|---|---|', '| 1 | 2 |', 'plain text']);
  assert.ok(html.endsWith('</table></div>\n<p>plain text</p>'), html);
}

// Non-table pipe text is unchanged.
{
  assert.equal(md(['a | b']), '<p>a | b</p>');
  assert.equal(md(['use `a | b` here']), '<p>use <code>a | b</code> here</p>');
  // A header whose "delimiter" row has the wrong cell count is not a table.
  assert.equal(md(['| a | b |', '|---|']), '<p>| a | b | |---|</p>');
  // A second line of dashes-and-words is not a delimiter.
  assert.equal(md(['a | b', 'c | d']), '<p>a | b c | d</p>');
  // Pipes inside a fence stay literal code.
  const fenced = md(['```', '| a | b |', '|---|---|', '| 1 | 2 |', '```']);
  assert.ok(!fenced.includes('<table'), fenced);
  assert.ok(fenced.includes('| a | b |\n|---|---|\n| 1 | 2 |'), fenced);
}

// Numbered lists (#1202): an <ol>, not one run-on paragraph -- a numbered plan
// in the Chat plan card (#1151) rendered as `<p>1. a 2. b</p>`.
{
  assert.equal(md(['1. Add the route', '2. Wire the button']),
    '<ol>\n<li>Add the route</li>\n<li>Wire the button</li>\n</ol>');
  // A list that doesn't start at 1 keeps its number; `1)` works like `1.`.
  assert.ok(md(['3. c', '4. d']).startsWith('<ol start="3">'), md(['3. c', '4. d']));
  assert.ok(md(['1) a', '2) b']).startsWith('<ol>\n<li>a</li>'), md(['1) a', '2) b']));
  // Inline markdown renders and HTML stays escaped inside an item.
  assert.equal(md(['1. `x()` <b>raw</b>']),
    '<ol>\n<li><code>x()</code> &lt;b&gt;raw&lt;/b&gt;</li>\n</ol>');
  // Switching kinds closes one list and opens the other.
  assert.equal(md(['- a', '1. b']), '<ul>\n<li>a</li>\n</ul>\n<ol>\n<li>b</li>\n</ol>');
  // A lead-in line is its own paragraph.
  assert.equal(md(['Plan:', '1. a']), '<p>Plan:</p>\n<ol>\n<li>a</li>\n</ol>');
}

// Blockquotes (#1326): a `>` run is one quote, markers gone, single breaks
// kept as <br>, a bare `>` a paragraph break, and a copy button whose
// `data-copy` decodes (as `getAttribute` would) to the plain pasteable text.
{
  const decodeAttr = (s) => s.replace(/&#10;/g, '\n').replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, '&');
  const copyOf = (html) => decodeAttr(html.match(/ data-copy="([^"]*)"/)[1]);

  const html = md([
    '> Hello,', '>', '> The installation was finished in August.', '>',
    '> Best regards,', '> Name',
  ]);
  assert.ok(html.startsWith('<blockquote class="md-quote"><div class="md-quote-body">'), html);
  assert.ok(html.includes(
    '<p>Hello,</p><p>The installation was finished in August.</p><p>Best regards,<br>Name</p>'), html);
  assert.ok(!html.includes('&gt;'), 'no literal > marker may survive: ' + html);
  assert.ok(html.includes('class="icon-button md-quote-copy" aria-label="Copy quote"'), html);
  assert.equal(copyOf(html),
    'Hello,\n\nThe installation was finished in August.\n\nBest regards,\nName');

  // Escaping holds inside a quote, in the body and in the copy text.
  const esc = md(['> <script>alert(1)</script> "q" & \'s\'']);
  assert.ok(esc.includes('&lt;script&gt;alert(1)&lt;/script&gt;'), esc);
  assert.ok(!esc.includes('<script>'), esc);
  assert.equal(copyOf(esc), '<script>alert(1)</script> "q" & \'s\'');

  // Indented markers and no space after `>` both count; inline markdown
  // renders in the body while the copy text keeps the source.
  const inl = md(['  >**bold** line', '> `code`']);
  assert.ok(inl.includes('<p><strong>bold</strong> line<br><code>code</code></p>'), inl);
  assert.equal(copyOf(inl), '**bold** line\n`code`');

  // Blank runs collapse to one gap; leading/trailing blanks are dropped.
  assert.equal(copyOf(md(['>', '> a', '>', '>', '> b', '>'])), 'a\n\nb');

  // The quote ends at the first non-`>` line; neighbours render unchanged.
  const mixed = md(['Intro', '> quoted', 'After', '', '- item']);
  assert.ok(mixed.startsWith('<p>Intro</p>\n<blockquote class="md-quote">'), mixed);
  assert.ok(mixed.includes('</blockquote>\n<p>After</p>\n<ul>\n<li>item</li>\n</ul>'), mixed);

  // A `>` inside a code fence stays code.
  assert.ok(md(['```', '> not a quote', '```']).includes(
    '<pre class="md-code"><code>&gt; not a quote</code></pre>'));
}

// Fenced blocks (#1474): a header carrying the language and a copy button
// whose `data-copy` is the listing as fenced; no stray blank first/last line.
{
  const decodeAttr = (s) => s.replace(/&#10;/g, '\n').replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, '&');
  const html = md(['```python', 'a = 1', '', 'b = "<x>"', '```']);
  assert.ok(html.startsWith('<div class="md-block"><div class="md-block-head">'
    + '<span class="md-block-lang">python</span>'), html);
  assert.ok(html.includes('class="icon-button md-block-copy" aria-label="Copy code"'), html);
  assert.ok(html.endsWith(
    '<pre class="md-code"><code>a = 1\n\nb = &quot;&lt;x&gt;&quot;</code></pre></div>'), html);
  assert.equal(decodeAttr(html.match(/ data-copy="([^"]*)"/)[1]), 'a = 1\n\nb = "<x>"');
  // No language, or a non-token info string, leaves the label empty.
  assert.ok(md(['```', 'x', '```']).includes('<span class="md-block-lang"></span>'));
  assert.ok(md(['```<b>"x"', 'x', '```']).includes('<span class="md-block-lang"></span>'));
  // An unterminated fence still renders as a block.
  assert.ok(md(['```js', 'x']).includes('<pre class="md-code"><code>x</code></pre></div>'));
}

console.log('markdown tables + lists + quotes: OK');

// A whole-line HTML comment is dropped only when asked (Settings > Documents);
// by default, and inside a fence, it renders as the text it is.
{
  const src = ['before', '<!-- generated: do not edit -->', 'after', '```', '<!-- kept -->', '```'].join('\n');
  const shown = renderMarkdown(src);
  assert.ok(shown.includes('&lt;!-- generated: do not edit --&gt;'), shown);
  const hidden = renderMarkdown(src, { hideComments: true });
  assert.ok(!hidden.includes('generated'), hidden);
  assert.ok(hidden.includes('&lt;!-- kept --&gt;'), 'a fenced comment is code, kept');
  assert.ok(hidden.includes('<p>before</p>') && hidden.includes('<p>after</p>'), hidden);
  // Text beside a comment on the same line is not a comment line.
  assert.ok(renderMarkdown('see <!-- x --> here', { hideComments: true }).includes('see'));
}
console.log('markdown hideComments: OK');

// A document saved with Windows line endings renders like one saved with \n.
{
  const src = ['# Title', '', 'one', '- a', '- b', '', '```mermaid', 'graph TD', '```', '| h |', '|---|', '| c |'];
  assert.equal(renderMarkdown(src.join('\r\n')), renderMarkdown(src.join('\n')));
  assert.ok(renderMarkdown(src.join('\r\n')).includes('<h1>Title</h1>'));
  assert.equal(renderMarkdown(src.join('\r')), renderMarkdown(src.join('\n')));
}
console.log('markdown CRLF: OK');

// A quote in a link target stays inside the href: the escape pass runs before
// the link rule interpolates the target into an attribute, so the quote is
// &quot; and nothing after it can become another attribute on the <a>.
{
  const html = renderMarkdown('[label](https://example.com/a"data-extra="1)');
  assert.equal(
    html,
    '<p><a href="https://example.com/a&quot;data-extra=&quot;1" target="_blank" rel="noopener">label</a></p>',
  );
  assert.equal(escapeHtml('say "hi"'), 'say &quot;hi&quot;');
  assert.equal(escapeHtml("it's"), 'it&#39;s');
  assert.equal(escapeHtml('<b>&</b>'), '&lt;b&gt;&amp;&lt;/b&gt;');
}
console.log('markdown link attribute: OK');

// A hard-wrapped list item keeps its indented lines, so bold and links that
// wrap still render; an unindented line after a list is its own paragraph.
{
  const html = md(['- one **bold', '  across** the wrap', '- two', '', '1. first', '   continued', 'after']);
  assert.equal(html, [
    '<ul>', '<li>one <strong>bold across</strong> the wrap</li>', '<li>two</li>', '</ul>',
    '<ol>', '<li>first continued</li>', '</ol>', '<p>after</p>',
  ].join('\n'));
}
console.log('markdown wrapped list items: OK');

// docLinks turns the links it names into in-reader links; any other relative
// link shows only its label.
{
  const src = 'see [the notes](notes.md) and [elsewhere](other.md) and [away](../x/y.md#z)';
  const docLinks = { 'notes.md': 'demo-notes' };
  const html = renderMarkdown(src, { docLinks });
  assert.ok(html.includes('data-doc-link="demo-notes">the notes</a>'), html);
  assert.ok(html.endsWith(' and elsewhere and away</p>'), html);
  assert.equal(renderMarkdown(src), '<p>' + src + '</p>');
  assert.equal(
    renderMarkdown('[a](toString) [part](#part) [note](E:/sample/note.md)', { docLinks: {} }),
    '<p>a part note</p>',
  );
  assert.equal(renderMarkdown('[`gone.md`](gone.md)', { docLinks }), '<p><code>gone.md</code></p>');
  // Not links to a document: a code span, an image and an address stay as written.
  assert.equal(
    renderMarkdown('`run[name](arg)` ![shot](a.png) [mail](mailto:a@example.com)', { docLinks }),
    '<p><code>run[name](arg)</code> ![shot](a.png) [mail](mailto:a@example.com)</p>',
  );
}
console.log('markdown docLinks: OK');

// A leading frontmatter block is a YAML listing when asked for, and an
// unclosed one is left as text.
{
  const src = '---\nname: demo\n---\n# Title';
  const html = renderMarkdown(src, { frontmatter: true });
  assert.ok(html.includes('<span class="md-block-lang">yaml</span>') && html.includes('<code>name: demo</code>'), html);
  assert.ok(html.includes('<h1>Title</h1>') && !html.includes('---'), html);
  assert.ok(!renderMarkdown(src).includes('md-block'));
  assert.ok(!renderMarkdown('---\nno end', { frontmatter: true }).includes('md-block'));
}
console.log('markdown frontmatter: OK');

// A `file:` link, as Antigravity writes one, is one code label carrying its
// path, never raw markdown. The fixture's link shapes come from an agy log.
{
  const link = (path, label) => '<code class="md-file-link" data-file-path="' + path
    + '" title="' + path + '">' + label + '</code>';
  const [plain, ticked, split] = readFileSync(new URL('../fixtures/agy_file_links.jsonl', import.meta.url), 'utf8')
    .trim().split('\n').map((line) => renderMarkdown(JSON.parse(line).content));
  for (const html of [plain, ticked, split]) assert.ok(!html.includes('](') && !html.includes('file:'), html);
  assert.ok(plain.includes('<strong>' + link('E:/x/demo/assets', 'assets') + '</strong>'), plain);
  assert.ok(plain.includes('(' + link('E:/x/demo/out/preview.html', 'preview.html') + ', '), plain);
  assert.ok(ticked.includes(link('E:/x/name.md', 'name.md') + ' and ' + link('E:/x/name.log', 'name.log')), ticked);
  assert.ok(split.includes(link('E:/x/demo/lora_output/char_v1/train_log.log', 'train_log.log')), split);

  // Escapes are decoded and re-escaped; a line anchor is no part of the path.
  assert.ok(renderMarkdown('[a](file:///E:/My%20Files/a%22.ts#L3-L9)')
    .includes('data-file-path="E:/My Files/a&quot;.ts"'));
  assert.ok(renderMarkdown('[h](file:///srv/C#/a(1).cs)').includes(link('/srv/C#/a(1).cs', 'h')));
  // Quoted as code, the markdown stays as written.
  assert.ok(renderMarkdown('`[a](file:///E:/x/a)`').includes('<code>[a](file:///E:/x/a)</code>'));
  assert.ok(renderMarkdown('```\n[a](file:///E:/x/\na)\n```').includes('[a](file:///E:/x/\na)</code>'));
}
console.log('markdown file links: OK');
