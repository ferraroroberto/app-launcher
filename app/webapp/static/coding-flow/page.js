/* The Coding page: how work moves from filed to merged, and what it shipped.
 *
 * tabs.js shows and hides it; this module reads and draws it. Flow, Rhythm and
 * Issues come from GET /api/coding-flow, Output from GET /api/progress with the
 * History sheet's own renderer, so both show the same figures. Opening reads
 * the saved figures only. Refresh asks the server for both and follows them
 * until they are done, never while the page is hidden or left.
 */

import { AuthRequiredError, jsonApi, logPollFailure, toast } from '../api.js';
import { state } from '../state.js';
import { setTab } from '../tabs.js';
import { failedFetchState, setAsyncState } from '../widgets/async-state.js';
import { startPoll } from '../_vendored/data/poll/poll.js';
import { hideToast } from '../_vendored/surfaces/toast/toast.js';
import { createLoadToast } from '../shared/load-toast.js';
import { el } from '../widgets/dom-utils.js';
import { progressFigures } from '../progress/progress-figures.js';
import {
  DEFAULT_RANGE, progressUrl, rangeDays, rangeText, refreshProgress, refreshSummary, refreshedLine,
} from '../progress/progress-model.js';
import { flowUrl, issuesCaption, issuesUrl, problemLine } from './flow-model.js';
import { issueEl, renderFlow, renderFlowSources, renderRhythm } from './flow-panels.js';

const POLL_MS = 2000;
const COPY = 'flow-';

const view = {
  name: 'flow', bucket: 'day', range: DEFAULT_RANGE, custom: { from: '', to: '' }, kind: 'merged',
  direction: 'in', sort: 'prs_merged',
  data: null, output: null, fetchedAt: null, outputAt: null,
  seq: 0, outputSeq: 0, issueSeq: 0, shown: 0, follow: null,
};
let figures = null;
const loadToast = createLoadToast({ show: toast, hide: function () { hideToast(); } });
let switches = 0;

function node(id) { return document.getElementById(id); }
function range() { return rangeDays(view.range, view.custom, new Date()); }
function isOpen() { return state.tab === 'flow'; }

// ------------------------------------------------------------- reading

async function loadFlow(refresh) {
  const seq = ++view.seq;
  const host = node('flowState');
  if (!view.data) setAsyncState(host, 'loading', { message: 'Reading the work flow…', glyph: 'hourglass' });
  try {
    const data = await jsonApi(flowUrl(view.bucket, range(), refresh));
    if (seq !== view.seq) return;
    view.data = data;
    view.fetchedAt = new Date();
    setAsyncState(host, 'ready');
    render();
  } catch (exc) {
    if (seq !== view.seq || exc instanceof AuthRequiredError) return;
    logPollFailure('coding flow read failed', exc);
    failedFetchState(host, !!view.data, view.fetchedAt, 'the work flow', load);
  }
}

async function loadOutput(refresh) {
  const seq = ++view.outputSeq;
  const span = range();
  const host = node('flowOutputState');
  try {
    const data = await jsonApi(progressUrl(view.bucket, span.from, span.to, refresh));
    if (seq !== view.outputSeq) return;
    view.output = data;
    view.outputAt = new Date();
    setAsyncState(host, 'ready');
    renderOutput();
  } catch (exc) {
    if (seq !== view.outputSeq || exc instanceof AuthRequiredError) return;
    logPollFailure('coding output read failed', exc);
    failedFetchState(host, !!view.output, view.outputAt, 'the totals', load);
  }
}

async function loadIssues(more) {
  const seq = ++view.issueSeq;
  const host = node('flowIssuesState');
  const filter = { outcome: node('flowOutcome').value, repo: node('flowRepo').value };
  try {
    const body = await jsonApi(issuesUrl(range(), filter, more ? view.shown : 0));
    if (seq !== view.issueSeq) return;
    const rows = body.issues.map(function (issue) { return issueEl(issue, body.lanes_since); });
    if (!more) { node('flowIssues').replaceChildren(); view.shown = 0; }
    node('flowIssues').append.apply(node('flowIssues'), rows);
    view.shown += rows.length;
    node('flowIssues').hidden = !view.shown;
    node('flowMore').hidden = view.shown >= body.total;
    node('flowIssuesNote').textContent = issuesCaption(body);
    setAsyncState(host, 'ready');
  } catch (exc) {
    if (seq !== view.issueSeq || exc instanceof AuthRequiredError) return;
    logPollFailure('coding issues read failed', exc);
    failedFetchState(host, view.shown > 0, view.fetchedAt, 'the issues', function () { loadIssues(false); });
  }
}

function load(refresh) {
  const asked = refresh === true;
  const reads = [loadFlow(asked)];
  // Output and Issues are read when they are looked at, or on a refresh.
  if (view.name === 'output' || asked) reads.push(loadOutput(asked));
  if (view.name === 'issues') reads.push(loadIssues(false));
  return Promise.all(reads);
}

// A grouping or range the owner picked: the old figures stay up, so a slow
// read says it is running until the new ones are drawn.
function switchLoad() {
  const seq = ++switches;
  loadToast.begin(seq);
  load().finally(function () { loadToast.drawn(seq); });
}

// ------------------------------------------------------------- refresh

function refreshing() {
  return !!((view.data && view.data.refreshing) || (view.output && view.output.refreshing));
}

function stopFollowing() {
  if (view.follow) view.follow.stop();
  view.follow = null;
  node('flowRefresh').disabled = false;
}

async function refresh() {
  if (view.follow) return;
  const before = ((view.data && view.data.run) || {}).started_at || null;
  node('flowRefresh').disabled = true;
  node('flowStatus').textContent = refreshProgress(null, before);
  await load(true);
  const step = async function () {
    if (!isOpen()) { stopFollowing(); return; }
    if (refreshing()) {
      node('flowStatus').textContent = refreshProgress(view.data && view.data.run, before);
      await Promise.all([loadFlow(false), loadOutput(false)]);
      if (refreshing()) return;
    }
    stopFollowing();
    if (view.name === 'issues') loadIssues(false);
    const done = refreshSummary(view.data && view.data.run, before);
    node('flowStatus').textContent = done ? done.text : '';
  };
  view.follow = startPoll(step, POLL_MS);
}

// -------------------------------------------------------------- render

// This page's own copy of the History sheet's figures: the same markup with
// each id prefixed, so both can be in the document at once.
function mountOutput() {
  const copy = node('progressContent').cloneNode(true);
  copy.hidden = false;
  const own = [copy].concat(Array.from(copy.querySelectorAll('[id]')));
  own.forEach(function (n) { if (n.id) n.id = COPY + n.id; });
  copy.querySelectorAll('[aria-labelledby]').forEach(function (n) {
    n.setAttribute('aria-labelledby', COPY + n.getAttribute('aria-labelledby'));
  });
  const sources = el('ul', 'progress-sources');
  sources.id = COPY + 'progressSources';
  const card = el('section', 'card progress-sources-card');
  card.append(el('h3', 'card-title', 'Sources of these totals'), sources);
  node('flowOutput').append(copy, card);
  // A pattern inside a closed dialog does not paint, so the page has its own.
  const defs = document.querySelector('#progressSheet .progress-defs').cloneNode(true);
  defs.querySelector('pattern').id = 'flowHatch';
  node('paneFlow').appendChild(defs);
  copy.querySelectorAll('[style*="progressHatch"]').forEach(function (n) { n.style.fill = 'url(#flowHatch)'; });
  figures = progressFigures(function (id) { return node(COPY + id); }, 'flowHatch');
}

function renderOutput() {
  figures.render(view.output, { direction: view.direction, sort: view.sort });
  node('flowOutputAge').textContent = refreshedLine(view.output.github);
}

function fillRepos(repos) {
  const select = node('flowRepo');
  const chosen = select.value;
  const options = repos.map(function (repo) { return new Option(repo, repo); });
  select.replaceChildren.apply(select, [new Option('All repos', '')].concat(options));
  select.value = repos.indexOf(chosen) === -1 ? '' : chosen;
}

function render() {
  const data = view.data;
  node('flowRange').textContent = rangeText(data.from, data.to);
  const problem = problemLine(data.sources);
  node('flowProblem').textContent = problem;
  node('flowProblem').hidden = !problem;
  showView();
  renderFlow(data);
  renderRhythm(data, view.kind);
  renderFlowSources(data.sources);
  fillRepos(data.repos);
}

function showView() {
  node('paneFlow').querySelectorAll('[data-flow-view]').forEach(function (part) {
    part.hidden = part.dataset.flowView !== view.name || !view.data;
  });
}

// ------------------------------------------------------------ controls

function press(button) {
  button.parentElement.querySelectorAll('button').forEach(function (b) {
    b.setAttribute('aria-pressed', String(b === button));
  });
}

function syncCustom() {
  const custom = view.range === 'custom';
  node('flowCustom').hidden = !custom;
  if (custom && !view.custom.from) {
    const last = rangeDays(DEFAULT_RANGE, null, new Date());
    view.custom = { from: last.from, to: last.to };
  }
  node('flowFrom').value = view.custom.from;
  node('flowTo').value = view.custom.to;
}

function onClick(ev) {
  const button = ev.target.closest('button');
  if (!button) return;
  const set = button.dataset;
  if (set.view) {
    view.name = set.view;
    press(button);
    showView();
    if (set.view === 'output') loadOutput(false);
    if (set.view === 'issues') loadIssues(false);
  } else if (set.bucket || set.range) {
    if (set.bucket) view.bucket = set.bucket;
    else view.range = set.range;
    press(button);
    syncCustom();
    switchLoad();
  } else if (set.kind) {
    view.kind = set.kind;
    press(button);
    if (view.data) renderRhythm(view.data, view.kind);
  } else if (set.direction) {
    view.direction = set.direction;
    press(button);
    if (view.output) figures.renderTokens(view.output, view.direction);
  } else if (set.sort) {
    view.sort = set.sort;
    if (view.output) figures.renderRepos(view.output, view.sort);
  }
}

function onCustomChange() {
  view.custom = { from: node('flowFrom').value, to: node('flowTo').value };
  if (rangeDays('custom', view.custom, new Date()).valid) switchLoad();
}

export function wireFlowPage() {
  mountOutput();
  node('paneFlow').addEventListener('click', onClick);
  node('flowBack').addEventListener('click', function () { setTab('claude'); });
  node('flowRefresh').addEventListener('click', refresh);
  node('flowMore').addEventListener('click', function () { loadIssues(true); });
  [node('flowFrom'), node('flowTo')].forEach(function (n) { n.addEventListener('change', onCustomChange); });
  [node('flowOutcome'), node('flowRepo')].forEach(function (n) {
    n.addEventListener('change', function () { loadIssues(false); });
  });
  document.addEventListener('launcher:tab', function (ev) {
    if (ev.detail.tab === 'flow') load();
  });
}

// The first read, once the page is wired; a second call while it runs is the same read.
export function openFlowPage() {
  return view.seq ? Promise.resolve() : load();
}
