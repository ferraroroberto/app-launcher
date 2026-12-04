// Pin for the Board plan card's pure parts: the steps read out of a plan
// (static/board/plan-steps.js) and the rule turning a plan-picker read into a
// card state (static/board/plan-gate-state.js). A read that does not show an
// answerable picker is never READY, and a detached card is BLOCKED before any
// read. Prints the declared states for the Python side.
// Invoked by tests/unit/static_ui/test_plan_gate.py.

import assert from 'node:assert/strict';

const { planSteps } = await import('../../../app/webapp/static/board/plan-steps.js');
const { PlanGateState, readState, answerOptions, readPermissionState } =
  await import('../../../app/webapp/static/board/plan-gate-state.js');

// Numbered headings win over the lists under them.
assert.deepEqual(planSteps([
  '# Plan', '## Step 1: Build the **digest**', '- detail', '## Step 2: Show it after 05:00',
  '### 3. Tests and proof', '1. not a step',
].join('\n')), ['Build the digest', 'Show it after 05:00', 'Tests and proof']);
// A numbered list at its outermost indent; nested items and fences are not steps.
assert.deepEqual(planSteps([
  'Intro.', '1. First `thing`', '   1. nested', '2) Second [link](http://x)', '```', '3. in a fence', '```',
].join('\n')), ['First thing', 'Second link']);
// Bullets when there is no numbered list.
assert.deepEqual(planSteps('- a\n- b\n  - c'), ['a', 'b']);
// Section headings under the one title.
assert.deepEqual(planSteps('# Title\n## Context\ntext\n## Approach:\n'), ['Context', 'Approach']);
// One item is no list; nothing at all is no steps.
assert.deepEqual(planSteps('- only one'), []);
assert.deepEqual(planSteps(''), []);
assert.deepEqual(planSteps(null), []);
// A long step is cut to one line.
assert.equal(planSteps('- ' + 'x'.repeat(300) + '\n- y')[0].length, 120);

assert.ok(Object.isFrozen(PlanGateState));
const pty = { kind: 'pty' };
const picker = { showing: true, answerable: true, options: [
  { n: 1, label: 'Yes, and bypass', kind: 'approve' },
  { n: 2, label: 'Yes, manually approve edits', kind: 'approve' },
  { n: 3, label: 'Tell Claude what to change', kind: 'feedback' },
] };
assert.equal(readState({ kind: 'remote' }, null).state, PlanGateState.BLOCKED);
assert.match(readState({ kind: 'remote' }, picker).reason, /PC console/);
assert.equal(readState(pty, null).state, PlanGateState.READING);
assert.equal(readState(pty, picker).state, PlanGateState.READY);
assert.equal(readState(pty, Object.assign({}, picker, { answerable: false })).state, PlanGateState.BLOCKED);
for (const reason of ['not_showing', 'no_screen', 'session_not_found', 'read_failed', 'anything']) {
  const got = readState(pty, { showing: false, reason: reason });
  assert.equal(got.state, PlanGateState.BLOCKED, reason);
  assert.ok(got.reason, reason);
}
// Approve is the first "Yes"; Refine and Stop share the feedback field.
assert.deepEqual(answerOptions(picker), { approve: picker.options[0], feedback: picker.options[2] });
assert.deepEqual(answerOptions(null), { approve: null, feedback: null });

// The permission card: READY only on a prompt the launcher read whole, with
// both answers; an unfamiliar one is BLOCKED and says it needs you.
const prompt = { showing: true, recognised: true, allow: { n: 1, label: 'Yes' }, deny: { n: 2, label: 'No' } };
assert.equal(readPermissionState(pty, null).state, PlanGateState.READING);
assert.equal(readPermissionState(pty, prompt).state, PlanGateState.READY);
assert.match(readPermissionState(pty, Object.assign({}, prompt, { recognised: false })).reason, /Needs you/);
assert.equal(readPermissionState(pty, Object.assign({}, prompt, { deny: null })).state, PlanGateState.BLOCKED);
assert.match(readPermissionState({ kind: 'remote' }, prompt).reason, /PC console/);
assert.match(readPermissionState(pty, { showing: false, reason: 'not_owner' }).reason, /your own/);
assert.equal(readPermissionState(pty, { showing: false, reason: 'x', detail: 'This is a chief lane' }).reason,
  'This is a chief lane');

console.log('STATES ' + JSON.stringify(Object.values(PlanGateState).sort()));
console.log('OK');
