/* A plan's steps, for the Board's plan card (board/plan-gate.js).
 *
 * A plan is free markdown, so the steps are read from the first shape that
 * has at least two of them: numbered headings ("## Step 1: ..." or
 * "### 2. ..."), then a numbered list at its outermost indent, then a bullet
 * list at its outermost indent, then plain section headings after the title.
 * A plan with none of those has no steps, and the card offers only Read in full.
 * Pure, so tests/js/board/plan_steps.test.mjs pins it under plain Node.
 */

// One step's text on the card: inline markdown dropped, cut to one line.
const STEP_CAP = 120;

const NUMBERED_HEADING = /^#{1,6}\s+(?:step\s+)?\d+\s*[.:)\-–]?\s+(.+)$/i;
const NUMBERED_ITEM = /^(\s*)\d+[.)]\s+(.+)$/;
const BULLET_ITEM = /^(\s*)[-*+]\s+(.+)$/;
const HEADING = /^(#{1,6})\s+(.+)$/;

function clean(text) {
  const plain = text
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/[*_`]+/g, '')
    .replace(/\s+/g, ' ')
    .trim()
    .replace(/:$/, '');
  return plain.length > STEP_CAP ? plain.slice(0, STEP_CAP - 1).trimEnd() + '…' : plain;
}

// The items of `re` at the outermost indent any of them uses.
function outermost(lines, re) {
  const hits = lines.map(function (line) { return re.exec(line); }).filter(Boolean);
  if (!hits.length) return [];
  const indent = Math.min.apply(null, hits.map(function (m) { return m[1].length; }));
  return hits.filter(function (m) { return m[1].length === indent; }).map(function (m) { return m[2]; });
}

function headings(lines) {
  const hits = lines.map(function (line) { return HEADING.exec(line); }).filter(Boolean);
  if (!hits.length) return [];
  // The plan's own title is its one shallowest heading; its sections sit under it.
  const top = Math.min.apply(null, hits.map(function (m) { return m[1].length; }));
  const titled = hits.filter(function (m) { return m[1].length === top; }).length === 1;
  return hits.filter(function (m) { return !titled || m[1].length > top; }).map(function (m) { return m[2]; });
}

// Outside fenced code: a fence's lines are never steps.
function proseLines(text) {
  let fenced = false;
  return String(text || '').split(/\r?\n/).filter(function (line) {
    if (/^\s*(```|~~~)/.test(line)) {
      fenced = !fenced;
      return false;
    }
    return !fenced;
  });
}

// Every step the plan names, in order, as one-line text.
export function planSteps(text) {
  const lines = proseLines(text);
  const shapes = [
    function () { return lines.map(function (l) { const m = NUMBERED_HEADING.exec(l); return m && m[1]; }).filter(Boolean); },
    function () { return outermost(lines, NUMBERED_ITEM); },
    function () { return outermost(lines, BULLET_ITEM); },
    function () { return headings(lines); },
  ];
  for (const shape of shapes) {
    const steps = shape().map(clean).filter(Boolean);
    if (steps.length >= 2) return steps;
  }
  return [];
}
