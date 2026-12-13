/* The parts of a session snapshot that need no DOM, so plain Node can pin them
 * (tests/js/session/snapshot_model.test.mjs): the file's name, the pairing of a
 * decision card with an answer read on another page, the rewrite of the app's
 * data-theme selectors into media queries, and the Terminal view's text.
 */

const NAME_PART_MAX = 60;

function namePart(value, fallback) {
  const clean = String(value || '')
    .replace(/[^\p{L}\p{N}._]+/gu, '-')
    .slice(0, NAME_PART_MAX)
    .replace(/^[-._]+|[-._]+$/g, '');
  return clean || fallback;
}

function two(n) { return String(n).padStart(2, '0'); }

// `<repo>-<session-title>-<YYYYMMDD-HHMM>.html`, in the viewer's local time.
export function snapshotFileName(repo, title, when) {
  const stamp = String(when.getFullYear()) + two(when.getMonth() + 1) + two(when.getDate()) +
    '-' + two(when.getHours()) + two(when.getMinutes());
  return namePart(repo, 'repo') + '-' + namePart(title, 'session') + '-' + stamp + '.html';
}

const DECISIONS = ['AskUserQuestion', 'ask_question', 'ask_user', 'ExitPlanMode'];

// A question or plan whose answer arrived on a later read carries it as a
// separate tool_result. The snapshot keeps no tool results, so the outcome
// moves onto the card's own entry first.
export function pairOutcomes(entries) {
  const results = new Map();
  entries.forEach(function (e) {
    if (e.kind === 'tool_result' && e.tool_use_id) results.set(e.tool_use_id, e);
  });
  return entries.map(function (e) {
    if (e.kind !== 'tool_call' || DECISIONS.indexOf(e.name) === -1 || e.result != null) return e;
    const r = results.get(e.call_id);
    if (!r) return e;
    return Object.assign({}, e, {
      result: '',
      answers: r.answers || null,
      error: r.error === true,
      plan_outcome: r.plan_outcome,
      plan_feedback: r.plan_feedback,
      plan_edited: r.plan_edited,
    });
  });
}

// A selector list split on its top-level commas.
export function splitSelectors(text) {
  const out = [];
  let depth = 0;
  let quote = '';
  let part = '';
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quote) {
      if (ch === quote) quote = '';
    } else if (ch === '"' || ch === "'") quote = ch;
    else if (ch === '(' || ch === '[') depth++;
    else if (ch === ')' || ch === ']') depth--;
    else if (ch === ',' && !depth) {
      out.push(part.trim());
      part = '';
      continue;
    }
    part += ch;
  }
  if (part.trim()) out.push(part.trim());
  return out;
}

// The app picks its theme with a script-stamped html[data-theme]; the file
// runs no script, so each such selector becomes a prefers-color-scheme rule.
// `:root` stands in for the attribute and keeps the selector's specificity.
export function themeSelector(selector) {
  const light = /:not\(\[data-theme=["']?dark["']?\]\)|\[data-theme=["']?light["']?\]/g;
  const dark = /\[data-theme=["']?dark["']?\]/g;
  if (light.test(selector)) {
    return { scheme: 'light', selector: selector.replace(light, ':root') };
  }
  if (dark.test(selector)) {
    return { scheme: 'dark', selector: selector.replace(dark, ':root') };
  }
  return { scheme: '', selector: selector };
}

// A selector with its states and pseudo-elements taken off, to ask whether
// the snapshot holds anything it could ever style.
export function matchableSelector(selector) {
  const bare = selector
    .replace(/::?-(?:webkit|moz)-[a-z-]+(?:\([^)]*\))?/g, '')
    .replace(/::[a-z-]+(?:\([^)]*\))?/g, '')
    .replace(/:(?:hover|active|focus-visible|focus-within|focus|visited|disabled|enabled|checked|target|before|after)\b/g, '')
    .replace(/:not\(\s*\)/g, '')
    .trim();
  if (!bare) return '*';
  return /[>+~]$/.test(bare) ? bare + ' *' : bare;
}

function answerText(e) {
  const values = e.answers ? Object.keys(e.answers).map(function (k) { return e.answers[k]; }) : [];
  if (values.length) return 'Answered: ' + values.join('; ');
  return e.result != null ? 'Not answered' : 'No answer recorded';
}

function questionText(e) {
  const lines = ['Agent asks'];
  if (e.ask_message) lines.push(e.ask_message);
  (e.questions || []).forEach(function (q) {
    lines.push(q.question || '');
    (q.options || []).forEach(function (opt, i) {
      lines.push('  ' + (i + 1) + '. ' + opt.label + (opt.description ? ': ' + opt.description : ''));
    });
  });
  lines.push('└ ' + answerText(e));
  return lines.join('\n');
}

const PLAN_WORDS = {
  approved: 'Approved',
  sent_back: 'Sent back with feedback',
  declined: 'Not approved',
  not_shown: 'Never shown: the agent was not in plan mode',
  answered: 'Answered',
};

function planText(e) {
  const outcome = e.result != null
    ? PLAN_WORDS[e.plan_outcome || (e.error === true ? 'declined' : 'answered')]
    : 'No answer recorded';
  const feedback = e.plan_feedback ? ': ' + e.plan_feedback : '';
  return 'Plan for approval\n' + (e.plan || '') + '\n└ ' + (outcome || 'Answered') + feedback;
}

function fileText(e) {
  const files = e.kind === 'file' ? [e.file] : e.sent_files || [];
  const caption = e.kind === 'file' ? e.file.caption : e.caption;
  const names = files.map(function (f) { return 'Sent file: ' + (f.name || 'file'); });
  return (caption ? caption + '\n' : '') + names.join('\n');
}

// One block per conversation entry for the Terminal view: the mark it opens
// with, its text as written, and how many images came with it.
export function terminalBlock(e) {
  const images = (e.images || []).length;
  if (e.kind === 'user') return { kind: 'user', mark: '>', text: e.text || '', images: images };
  let text = e.text || '';
  if (e.kind === 'file' || e.sent_files) text = fileText(e);
  else if (e.questions) text = questionText(e);
  else if (e.name === 'ExitPlanMode') text = planText(e);
  return { kind: 'assistant', mark: '•', text: text, images: images };
}
