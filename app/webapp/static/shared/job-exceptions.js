/* What counts as a job in trouble: the one rule behind the Jobs header's
 * "N failing" / "N not firing" and the list a tap on either opens.
 *
 * Pure, with no imports, so the page header can use it without pulling in the
 * Jobs view, which loads on the tab's first open.
 */

// A failed last run, or a stuck one, as the Board counts them.
export function jobFailing(job) {
  const last = job.last_run || {};
  return !!job.stuck || (!job.running && (last.outcome || last.status) === 'failed');
}

// A schedule that should have fired and has no runs.
export function jobNotFiring(job) {
  return !!job.coverage && job.coverage.state === 'problem';
}
