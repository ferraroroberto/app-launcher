/* The Jobs list narrowed to what the page header counts, "failing" or "not
 * firing", with a line above it that says so and gives the whole list back.
 *
 * The narrowing ends by itself once no job matches, so a list never sits empty
 * because the trouble it was opened for is over.
 */

import { plural } from '../shared/format.js';
import { jobFailing, jobNotFiring } from '../shared/job-exceptions.js';

const FOCUS = {
  failing: { match: jobFailing, words: 'failing' },
  'not-firing': { match: jobNotFiring, words: 'not firing' },
};

let focus = null;

export function jobsInFocus(kind, jobs) {
  return jobs.filter(FOCUS[kind].match);
}

// Null gives the whole list back; the caller redraws it.
export function setJobsFocus(kind) {
  focus = kind;
  if (!kind) document.getElementById('jobsFocus').hidden = true;
}

// The rows the list draws, and the line above them brought in step.
export function focusJobs(jobs) {
  const hits = focus ? jobsInFocus(focus, jobs) : [];
  if (!hits.length) focus = null;
  document.getElementById('jobsFocus').hidden = !focus;
  if (!focus) return jobs;
  document.getElementById('jobsFocusText').textContent =
    'Showing ' + plural(hits.length, 'job', 'jobs') + ' ' + FOCUS[focus].words;
  return hits;
}
