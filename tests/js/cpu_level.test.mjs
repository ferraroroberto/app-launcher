// Unit pin for the header CPU number's colour (#3412): the worse of the
// server's CPU level and the hub's verdict. Invoked by
// tests/unit/static_ui/test_cpu_level.py.

import assert from 'node:assert/strict';

const { headerLevel } = await import('../../app/webapp/static/shell/cpu-level.js');

// watch is yellow, act is red.
assert.equal(headerLevel('normal', 'watch'), 'attention');
assert.equal(headerLevel('normal', 'act'), 'danger');
// The worse of the two wins, whichever side it comes from.
assert.equal(headerLevel('danger', 'watch'), 'danger');
assert.equal(headerLevel('attention', 'act'), 'danger');
assert.equal(headerLevel('attention', 'ok'), 'attention');
// A verdict that is not watch or act never colours.
for (const verdict of ['ok', 'unknown', 'pending', undefined]) {
  assert.equal(headerLevel('normal', verdict), 'normal');
}
// An unread CPU stays gray whatever the verdict says.
assert.equal(headerLevel('unknown', 'act'), 'unknown');

console.log('OK');
