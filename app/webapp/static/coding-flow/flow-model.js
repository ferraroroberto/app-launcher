/* The Coding page's reading of GET /api/coding-flow, with no DOM.
 *
 * Every sentence and series the page shows is worked out here, so
 * tests/js/coding_flow_model.test.mjs pins it under plain Node. A figure that
 * was not measured is null and reads "unknown", never 0.
 */

import { agoText } from '../shared/format.js';

export const KINDS = [
  { key: 'filed', label: 'Filed', color: 'var(--accent)', point: 'circle' },
  { key: 'started', label: 'Started', color: 'var(--attention)', point: 'diamond', dash: '2 3' },
  { key: 'merged', label: 'Merged', color: 'var(--success)', point: 'diamond', dash: '6 3' },
];
const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const NOUNS = { filed: 'filed', started: 'started', merged: 'merged' };
export const UNKNOWN = 'unknown';

export function flowUrl(bucket, range, refresh) {
  const query = new URLSearchParams({ bucket: bucket, from: range.from, to: range.to });
  if (refresh) query.set('refresh', 'true');
  return '/api/coding-flow?' + query;
}

export function issuesUrl(range, filter, offset) {
  const query = new URLSearchParams({ from: range.from, to: range.to, offset: String(offset) });
  if (filter.outcome) query.set('outcome', filter.outcome);
  if (filter.repo) query.set('repo', filter.repo);
  return '/api/coding-flow/issues?' + query;
}

// ------------------------------------------------------------- words

// 0.5 -> "30 min", 5.25 -> "5.3 h", 60 -> "2.5 d".
export function hoursText(hours) {
  if (hours == null) return UNKNOWN;
  if (hours < 1) return Math.round(hours * 60) + ' min';
  if (hours < 48) return (hours < 10 ? hours.toFixed(1) : String(Math.round(hours))) + ' h';
  const days = hours / 24;
  return (days < 10 ? days.toFixed(1) : String(Math.round(days))) + ' d';
}

// An axis stays in hours, so its even steps read as even.
export function axisHours(hours) {
  if (hours > 0 && hours < 1) return hoursText(hours);
  return (Number.isInteger(hours) ? hours : hours.toFixed(1)) + ' h';
}

export function hourLabel(hour) { return String(hour).padStart(2, '0') + ':00'; }
export function pct(share) { return share == null ? UNKNOWN : Math.round(share * 100) + '%'; }
function count(n, one, many) { return n + ' ' + (n === 1 ? one : many); }

function sum(values) {
  const known = (values || []).filter(function (v) { return v != null; });
  return known.length ? known.reduce(function (a, b) { return a + b; }, 0) : null;
}

// ------------------------------------------------------------- series

// One chart point per bucket; `pick(i)` gives that bucket's values.
export function points(data, pick) {
  return data.buckets.map(function (start, i) { return Object.assign({ k: start }, pick(i)); });
}

export function countPoints(data) {
  return points(data, function (i) {
    return { filed: data.counts.filed[i], started: data.counts.started[i], merged: data.counts.merged[i] };
  });
}

// -------------------------------------------------------------- tiles

export function flowTiles(data) {
  const total = function (key) { const n = sum(data.counts[key]); return n == null ? UNKNOWN : n.toLocaleString('en-US'); };
  const partial = data.counts.started.some(function (v) { return v == null; });
  return [
    { key: 'filed', label: 'Filed', value: total('filed'), sub: 'issues' },
    { key: 'started', label: 'Lanes started', value: total('started'), sub: partial ? 'part of the range' : 'lanes' },
    { key: 'merged', label: 'Merged', value: total('merged'), sub: 'pull requests' },
    { key: 'wait', label: 'Waiting', value: hoursText(data.pace.wait), sub: 'filed to lane start' },
    { key: 'work', label: 'Working', value: hoursText(data.pace.work), sub: 'lane start to closed' },
    { key: 'total', label: 'Whole life', value: hoursText(data.pace.total), sub: 'filed to closed' },
  ];
}

// ------------------------------------------------------------ verdicts

export function orderVerdict(order) {
  if (order.position == null) return order.started ? 'Too few open issues to rank' : 'No lane start known in this range';
  const lead = order.position < 0.35 ? 'Mostly oldest first (FIFO)'
    : order.position > 0.65 ? 'Mostly newest first (LIFO)' : 'No clear order';
  return lead + ': the typical pick stands at ' + pct(order.position) + ', filed ' + hoursText(order.age_hours) + ' earlier';
}

export const ORDER_LABELS = ['Oldest', 'Older', 'Middle', 'Newer', 'Newest'];

export function gatesVerdict(gates) {
  const runs = sum(gates.map(function (g) { return g && g.runs; }));
  if (runs == null) return 'Gate runs unknown in this range';
  if (!runs) return 'No gate run in this range';
  const red = sum(gates.map(function (g) { return g && g.red; }));
  return red + ' of ' + count(runs, 'run', 'runs') + ' red (' + pct(red / runs) + ')';
}

function calmestHour(rhythm) {
  const hours = Array.from({ length: 24 }, function (_, h) {
    return sum(KINDS.map(function (k) { return rhythm.kinds[k.key].hours[h]; }));
  });
  return hours.indexOf(Math.min.apply(null, hours));
}

export function rhythmVerdict(rhythm, kind) {
  const row = rhythm.kinds[kind];
  if (!row || !row.total) return 'Nothing ' + NOUNS[kind] + ' in this range';
  const quiet = rhythm.quiet
    ? ' Quiet ' + hourLabel(rhythm.quiet.from) + ' to ' + hourLabel(rhythm.quiet.to) + ' across all three.'
    : ' No hour is quiet; the calmest is ' + hourLabel(calmestHour(rhythm)) + ' across all three.';
  return 'Busiest on ' + DAYS[row.peak_day] + 's and at ' + hourLabel(row.peak_hour) + '.' + quiet;
}

export function heatCell(rhythm, kind, day, hour) {
  return DAYS[day] + ' ' + hourLabel(hour) + ' to ' + hourLabel((hour + 1) % 24) + ': '
    + rhythm.kinds[kind].grid[day][hour] + ' ' + NOUNS[kind];
}

export function gapsVerdict(gaps) {
  if (!gaps.count) return 'No gap of 3 hours or more';
  return count(gaps.count, 'gap', 'gaps') + ' of 3 hours or more';
}

export function parallelVerdict(parallel) {
  if (parallel.average == null) return 'No running lane known in this range';
  return parallel.average.toFixed(1) + ' repos on average while work runs, ' + parallel.most + ' at most';
}

export function focusVerdict(focus) {
  if (!focus.total) return 'Nothing merged in this range';
  return 'The busiest repo took ' + pct(focus.top1) + ' of merges, the top two ' + pct(focus.top2) +
    ', across ' + count(focus.repos, 'repo', 'repos');
}

// ------------------------------------------------------------- sources

const SOURCES = [
  { key: 'github', what: 'Issues and pull requests', from: 'GitHub, each repo from where the last read stopped.' },
  { key: 'lane_log', what: 'Finished lanes', from: 'The fleet lane log. A lane is matched to an issue by number.' },
  { key: 'chief_map', what: 'Dispatched lanes', from: 'The chief’s recent dispatches, for lanes not finished yet.' },
  { key: 'lane_events', what: 'Gate runs', from: 'The lane events file, which keeps 30 days.' },
];

export function sourceRows(sources, now) {
  return SOURCES.map(function (info) {
    const s = sources[info.key];
    const since = s.since ? ' Known from ' + s.since.slice(0, 10) + '.' : '';
    const unread = s.unread_repos && s.unread_repos.length ? ' Not read: ' + s.unread_repos.join(', ') + '.' : '';
    return {
      key: info.key, what: info.what, ok: s.state === 'ok',
      chip: s.state === 'unknown' ? UNKNOWN : agoText(s.read_at, now) + (s.state === 'stale' ? ' · stale' : ''),
      detail: (s.reason ? s.reason + unread : info.from) + since,
    };
  });
}

// The one line over the page when a source is not whole; '' when all are.
export function problemLine(sources) {
  const bad = SOURCES.filter(function (info) { return sources[info.key].state !== 'ok'; });
  if (!bad.length) return '';
  return bad.map(function (info) { return info.what + ': ' + sources[info.key].state; }).join(' · ');
}

// -------------------------------------------------------------- issues

const OUTCOMES = {
  merged: { label: 'Merged', tone: 'accent' },
  closed: { label: 'Closed, no PR', tone: 'neutral' },
  not_planned: { label: 'Not planned', tone: 'neutral' },
  duplicate: { label: 'Duplicate', tone: 'neutral' },
  open: { label: 'Open', tone: 'attention' },
};

// One row: its steps in order, each with the time since the one before.
// `lanesSince` is when lanes began to be recorded: before it, whether an
// issue had a lane is unknown; after it, it had none.
export function issueRow(issue, lanesSince) {
  const outcome = OUTCOMES[issue.outcome];
  const known = lanesSince && (!issue.closed_at || issue.closed_at >= lanesSince);
  const steps = [{ label: 'Opened', at: issue.opened_at, after: null }];
  if (issue.started_at) steps.push({ label: 'Lane started', at: issue.started_at, after: issue.hours.wait });
  else steps.push({ label: known ? 'No lane recorded' : 'Lane start unknown', at: null, after: null });
  if (issue.closed_at) {
    steps.push({ label: outcome.label, at: issue.closed_at, after: issue.started_at ? issue.hours.work : issue.hours.total });
  }
  return {
    ref: issue.repo + '#' + issue.number, title: issue.title, url: issue.url,
    prUrl: issue.pr && issue.url ? issue.url.replace(/\/issues\/\d+$/, '/pull/' + issue.pr) : null,
    pr: issue.pr, outcome: outcome, steps: steps,
    total: issue.closed_at ? hoursText(issue.hours.total) + ' in all' : '',
  };
}

export function issuesCaption(body) {
  const c = body.counts;
  return count(body.total, 'issue', 'issues') + ' opened, started or closed in this range. ' +
    c.merged + ' merged · ' + c.closed + ' closed without a PR · ' + (c.not_planned + c.duplicate) + ' not planned · ' + c.open + ' open';
}
