// Pin for the session snapshot's pure parts: the file name, an answer paired
// with its card from a later read, the theme selectors rewritten for a file
// with no script, and the Terminal view's text.
// Invoked by tests/unit/static_ui/test_snapshot_model.py.

import assert from 'node:assert/strict';

const {
  matchableSelector, pairOutcomes, snapshotFileName, splitSelectors, terminalBlock, themeSelector,
} = await import('../../../app/webapp/static/snapshot/snapshot-model.js');

// <repo>-<session-title>-<YYYYMMDD-HHMM>.html with only safe characters.
const at = new Date(2026, 8, 5, 7, 3);
assert.equal(snapshotFileName('demo-app', 'Fix: the "login" / redirect?', at),
  'demo-app-Fix-the-login-redirect-20260905-0703.html');
assert.equal(snapshotFileName('', '../..', at), 'repo-session-20260905-0703.html');
assert.equal(snapshotFileName('demo', 'Añadir página', at), 'demo-Añadir-página-20260905-0703.html');
assert.ok(snapshotFileName('demo', 'x'.repeat(400), at).length < 90);

// A card with no result takes the one read separately; others are untouched.
const ask = { kind: 'tool_call', name: 'AskUserQuestion', call_id: 'a', result: null };
const plan = { kind: 'tool_call', name: 'ExitPlanMode', call_id: 'p', result: null };
const prompt = { kind: 'user', text: 'hi' };
const [askOut, planOut, promptOut] = pairOutcomes([
  ask, plan, prompt,
  { kind: 'tool_result', tool_use_id: 'a', answers: { Q: 'Yes' } },
  { kind: 'tool_result', tool_use_id: 'p', plan_outcome: 'approved' },
]);
assert.deepEqual([askOut.result, askOut.answers], ['', { Q: 'Yes' }]);
assert.deepEqual([planOut.result, planOut.plan_outcome], ['', 'approved']);
assert.equal(promptOut, prompt);
assert.equal(pairOutcomes([ask])[0], ask);

// Selector lists split on top-level commas only.
assert.deepEqual(splitSelectors('.a, .b:is(.c, .d), [data-x="1,2"]'),
  ['.a', '.b:is(.c, .d)', '[data-x="1,2"]']);

// The app's theme attribute becomes a colour-scheme rule of equal specificity.
assert.deepEqual(themeSelector('[data-theme="dark"]'), { scheme: 'dark', selector: ':root' });
assert.deepEqual(themeSelector('[data-theme="dark"] .chip'), { scheme: 'dark', selector: ':root .chip' });
assert.deepEqual(themeSelector(':root[data-theme="light"]'), { scheme: 'light', selector: ':root:root' });
assert.deepEqual(themeSelector(':root:not([data-theme="dark"])'), { scheme: 'light', selector: ':root:root' });
assert.deepEqual(themeSelector('.tr-bubble'), { scheme: '', selector: '.tr-bubble' });

// States and pseudo-elements come off before asking what a selector matches.
assert.equal(matchableSelector('.a:hover::after'), '.a');
assert.equal(matchableSelector('.a > :focus-visible'), '.a > *');
assert.equal(matchableSelector('::-webkit-scrollbar'), '*');
assert.equal(matchableSelector('.a:not(:disabled)'), '.a');

// The Terminal view: the prompt and reply marks, text as written.
assert.deepEqual(terminalBlock({ kind: 'user', text: 'run it', images: [{}, {}] }),
  { kind: 'user', mark: '>', text: 'run it', images: 2 });
assert.deepEqual(terminalBlock({ kind: 'assistant', text: '**Done.**' }),
  { kind: 'assistant', mark: '•', text: '**Done.**', images: 0 });
assert.equal(terminalBlock({
  kind: 'tool_call', name: 'AskUserQuestion', result: '', answers: { 'Which?': 'Retry' },
  questions: [{ question: 'Which?', options: [{ label: 'Retry', description: 'once' }] }],
}).text, 'Agent asks\nWhich?\n  1. Retry: once\n⎿ Answered: Retry');
assert.equal(terminalBlock({
  kind: 'tool_call', name: 'ExitPlanMode', plan: '## Step', result: '', plan_outcome: 'sent_back',
  plan_feedback: 'smaller',
}).text, 'Plan for approval\n## Step\n⎿ Sent back with feedback: smaller');
assert.equal(terminalBlock({ kind: 'file', file: { name: 'a.pdf', caption: 'The report' } }).text,
  'The report\nSent file: a.pdf');

console.log('snapshot model: ok');
