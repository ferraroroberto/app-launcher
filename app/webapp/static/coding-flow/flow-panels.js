/* The Coding page's cards, drawn from GET /api/coding-flow. The words and the
 * series are flow-model.js; the charts are the History sheet's progress-charts.js. */

import { el } from '../widgets/dom-utils.js';
import { chip, stateWord } from '../widgets/glance.js';
import { fullStamp } from '../shared/time-stamp.js';
import { chartPainter } from '../progress/progress-charts.js';
import { fmtN } from '../progress/progress-model.js';
import {
  KINDS, ORDER_LABELS, axisHours, countPoints, flowTiles, focusVerdict, gapsVerdict, gatesVerdict, heatCell,
  hourLabel, hoursText, issueRow, orderVerdict, parallelVerdict, pct, points, rhythmVerdict, sourceRows,
} from './flow-model.js';
import { safeUrl } from '../_vendored/data/safe-link/safe-link.js';

const painter = chartPainter();
const NOTHING = 'none';
const REPOS_LISTED = 8;
const LEVELS = ['1 repo', '2 repos', '3 repos', '4 repos', '5 or more'];

function node(id) { return document.getElementById(id); }
function say(id, text) { node(id).textContent = text; }

function swatch(series) {
  const mark = el('i', 'flow-swatch');
  mark.style.setProperty('--swatch', series.color || series.fill);
  mark.dataset.mark = series.kind === 'bar' ? 'bar' : series.dash ? 'dashed' : 'line';
  return mark;
}

function legend(id, series) {
  node(id).replaceChildren.apply(node(id), series.map(function (s) {
    const item = el('span');
    item.append(swatch(s), s.name);
    return item;
  }));
}

function line(key, name, color, point, dash) {
  return { name: name, kind: 'line', color: color, point: point, dash: dash, get: function (p) { return p[key]; } };
}

function bar(key, name, fill) {
  return { name: name, kind: 'bar', fill: fill, get: function (p) { return p[key]; } };
}

// A chart over the range's buckets, or its sentence when no bucket has a value.
function trend(id, rows, spec, empty) {
  const any = rows.some(function (p) { return spec.series.some(function (s) { return s.get(p) != null; }); });
  painter.paint(node(id), any ? null : empty, function (host) { painter.draw(host, rows, spec); });
}

// A bar chart over named groups rather than dates.
function groups(id, label, names, values, format) {
  const rows = names.map(function (name, i) { return { k: name, n: values[i] }; });
  const named = function (p) { return p.k; };
  painter.paint(node(id), null, function (host) {
    painter.draw(host, rows, {
      label: label, series: [bar('n', label, 'var(--accent)')], tick: named, title: named, format: format,
    });
  });
}

const kindLines = KINDS.map(function (k) { return line(k.key, k.label, k.color, k.point, k.dash); });

// ---------------------------------------------------------------- flow

export function renderFlow(data) {
  node('flowTiles').replaceChildren.apply(node('flowTiles'), flowTiles(data).map(function (tile) {
    const card = el('div', 'progress-tile');
    card.dataset.tile = tile.key;
    card.append(el('div', 'progress-tile-label', tile.label),
      el('span', tile.value === 'unknown' ? 'progress-tile-value progress-missing' : 'progress-tile-value', tile.value),
      el('div', 'progress-tile-sub', tile.sub));
    return card;
  }));

  legend('flowCountsLegend', kindLines);
  trend('flowCountsChart', countPoints(data), { label: 'Issues filed, lanes started and PRs merged', bucket: data.bucket, series: kindLines },
    'Nothing read yet');

  const pace = [line('wait', 'Waiting', 'var(--attention)', 'diamond', '6 3'), line('work', 'Working', 'var(--accent)', 'circle')];
  legend('flowPaceLegend', pace);
  trend('flowPaceChart', points(data, function (i) { return data.pace.trend[i]; }),
    { label: 'Median waiting and working time', bucket: data.bucket, series: pace, format: axisHours, missing: NOTHING },
    'No lane start known in this range');

  say('flowOrderVerdict', orderVerdict(data.order));
  groups('flowOrderChart', 'Lanes started', ORDER_LABELS, data.order.bins, fmtN);
  trend('flowOrderTrend', points(data, function (i) { return { position: (data.order.trend[i] || {}).position }; }),
    { label: 'Typical place in the queue', bucket: data.bucket, max: 1, format: pct, missing: NOTHING,
      series: [line('position', 'Typical pick', 'var(--accent)', 'circle')] },
    'No lane start known in this range');

  say('flowGatesVerdict', gatesVerdict(data.gates));
  const gates = [bar('green', 'Green', 'var(--success)'), bar('red', 'Red', 'url(#flowHatch)')];
  legend('flowGatesLegend', gates);
  trend('flowGatesChart', points(data, function (i) {
    const g = data.gates[i];
    return g ? { green: g.runs - g.red, red: g.red } : { green: null, red: null };
  }), { label: 'Gate runs', bucket: data.bucket, stacked: true, series: gates }, 'Gate runs unknown in this range');
}

// -------------------------------------------------------------- rhythm

const HEAT_LEVELS = 5;

function renderHeat(data, kind) {
  const host = node('flowHeat');
  const grid = data.rhythm.kinds[kind].grid;
  const most = Math.max.apply(null, grid.flat());
  host.replaceChildren();
  host.setAttribute('aria-label', rhythmVerdict(data.rhythm, kind));
  ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].forEach(function (name, day) {
    host.appendChild(el('span', 'flow-heat-day', name));
    grid[day].forEach(function (n, hour) {
      const cell = el('i');
      cell.dataset.level = n ? String(Math.ceil(n / most * HEAT_LEVELS)) : '0';
      cell.dataset.day = String(day);
      cell.dataset.hour = String(hour);
      host.appendChild(cell);
    });
  });
  host.appendChild(el('span'));
  [0, 6, 12, 18].forEach(function (hour) { host.appendChild(el('span', 'flow-heat-hour', hourLabel(hour))); });
  const show = function (ev) {
    const cell = ev.target.closest('i[data-day]');
    if (cell) say('flowHeatCell', heatCell(data.rhythm, kind, Number(cell.dataset.day), Number(cell.dataset.hour)));
  };
  host.onpointerover = show;
  host.onpointerdown = show;
  say('flowHeatVerdict', rhythmVerdict(data.rhythm, kind));
  say('flowHeatCell', 'Point at or tap an hour for its count.');
}

function row(main, side, share) {
  const item = el('li');
  item.append(el('span', 'flow-list-main', main), el('span', 'flow-list-side', side));
  if (share != null) {
    const track = el('span', 'flow-share');
    const fill = el('i');
    fill.style.width = (share * 100).toFixed(1) + '%';
    track.appendChild(fill);
    item.appendChild(track);
  }
  return item;
}

function renderGaps(data) {
  say('flowGapsVerdict', gapsVerdict(data.gaps));
  node('flowGapsList').replaceChildren.apply(node('flowGapsList'), data.gaps.longest.map(function (gap) {
    return row(fullStamp(gap.from) + ' to ' + (gap.ongoing ? 'now' : fullStamp(gap.to)), hoursText(gap.hours));
  }));
  trend('flowGapsChart', points(data, function (i) { return { hours: data.gaps.trend[i] }; }),
    { label: 'Longest gap', bucket: data.bucket, format: axisHours, missing: 'under 3 h', series: [bar('hours', 'Longest gap', 'var(--accent)')] },
    'No gap of 3 hours or more');
}

function renderParallel(data) {
  say('flowParallelVerdict', parallelVerdict(data.concurrency));
  groups('flowParallelChart', 'Time', LEVELS, data.concurrency.levels_hours, axisHours);
  const series = [line('average', 'Average', 'var(--accent)', 'circle'), line('most', 'Most', 'var(--attention)', 'diamond', '6 3')];
  legend('flowParallelLegend', series);
  trend('flowParallelTrend', points(data, function (i) { return data.concurrency.trend[i] || {}; }),
    { label: 'Repos active at once', bucket: data.bucket, series: series, missing: NOTHING }, 'No running lane known in this range');
}

function renderFocus(data) {
  say('flowFocusVerdict', focusVerdict(data.focus));
  node('flowFocusList').replaceChildren.apply(node('flowFocusList'), data.focus.by_repo.slice(0, REPOS_LISTED).map(function (r) {
    const share = r.merged / data.focus.total;
    return row(r.repo, r.merged + ' · ' + pct(share), share);
  }));
  const series = [line('top1', 'Busiest repo', 'var(--accent)', 'circle'), line('top2', 'Top two', 'var(--success)', 'diamond', '6 3')];
  legend('flowFocusLegend', series);
  trend('flowFocusChart', points(data, function (i) { return data.focus.trend[i]; }),
    { label: 'Share of merges', bucket: data.bucket, max: 1, format: pct, missing: NOTHING, series: series }, 'Nothing merged in this range');
}

export function renderRhythm(data, kind) {
  renderHeat(data, kind);
  const kinds = data.rhythm.kinds;
  const byHour = Array.from({ length: 24 }, function (_, hour) {
    return { k: hour, filed: kinds.filed.hours[hour], started: kinds.started.hours[hour], merged: kinds.merged.hours[hour] };
  });
  const hourOf = function (p) { return hourLabel(p.k); };
  legend('flowHoursLegend', kindLines);
  trend('flowHoursChart', byHour, { label: 'Events by hour of the day', series: kindLines, tick: hourOf, title: hourOf }, '');
  legend('flowPeakLegend', kindLines);
  trend('flowPeakChart', points(data, function (i) {
    return { filed: kinds.filed.trend[i], started: kinds.started.trend[i], merged: kinds.merged.trend[i] };
  }), { label: 'Busiest hour', bucket: data.bucket, max: 24, format: hourLabel, missing: NOTHING, series: kindLines }, 'Nothing in this range');
  renderGaps(data);
  renderParallel(data);
  renderFocus(data);
}

// ------------------------------------------------------ issues, sources

function link(url, text) {
  const a = el('a', null, text);
  a.href = safeUrl(url);
  a.target = '_blank';
  a.rel = 'noopener';
  return a;
}

function stepEl(step) {
  const item = el('li');
  item.append(el('span', null, step.label));
  if (step.after != null) item.append(el('b', null, hoursText(step.after) + ' later'));
  if (step.at) item.append(el('span', 'flow-step-at', fullStamp(step.at)));
  return item;
}

export function issueEl(issue, lanesSince) {
  const r = issueRow(issue, lanesSince);
  const item = el('li', 'flow-issue');
  item.dataset.ref = r.ref;
  const head = el('div', 'flow-issue-head');
  const title = r.url ? link(r.url, r.title || r.ref) : el('span', null, r.title || r.ref);
  title.classList.add('flow-issue-title');
  if (r.url) title.dataset.track = 'flow.issue-open';
  head.append(title, chip(r.outcome.label, r.outcome.tone));
  const meta = el('p', 'flow-note', r.ref + (r.total ? ' · ' + r.total : ''));
  if (r.prUrl) {
    const pr = link(r.prUrl, 'PR #' + r.pr);
    pr.dataset.track = 'flow.pr-open';
    meta.append(' · ', pr);
  }
  const steps = el('ol', 'flow-steps');
  steps.append.apply(steps, r.steps.map(stepEl));
  item.append(head, meta, steps);
  return item;
}

export function renderFlowSources(sources) {
  node('flowSources').replaceChildren.apply(node('flowSources'), sourceRows(sources).map(function (s) {
    const item = el('li');
    item.dataset.source = s.key;
    item.append(el('span', 'progress-source-what', s.what), s.ok ? stateWord(s.chip) : chip(s.chip, 'attention'),
      el('span', 'progress-source-from', s.detail));
    return item;
  }));
}
