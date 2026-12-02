/* The Board poll's read, with a time budget. */

import { jsonApi } from '../api.js';

// A read past this is a failure, not a wait: the single-flight read would
// otherwise hold every later poll behind one stalled request (a phone whose
// tunnel dropped it) with no sign that the Board is not current. Well over a
// cold server build, which waits on the session-host and every state file.
const BOARD_READ_BUDGET_MS = 20000;

// jsonApi() with the read budget above. A plain timer, not
// AbortSignal.timeout(), so a test's fake clock can run it out.
export async function budgetedJsonApi(path, opts) {
  const ctrl = new AbortController();
  const timer = window.setTimeout(function () { ctrl.abort(); }, BOARD_READ_BUDGET_MS);
  try {
    return await jsonApi(path, Object.assign({}, opts, { signal: ctrl.signal }));
  } finally {
    window.clearTimeout(timer);
  }
}
