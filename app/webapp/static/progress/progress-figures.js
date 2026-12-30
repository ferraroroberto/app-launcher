/* The fleet's shipped totals drawn from GET /api/progress: the tiles, the four
 * charts, the per-repo table, the per-agent split and the data sources.
 *
 * The History sheet and the Coding page both show them, each in its own copy of
 * the markup (views/progress-sheet.html): progressFigures() takes the function
 * that finds an element by the sheet's id, so one renderer serves both. The
 * maths is progress-model.js; the drawing of a chart is progress-charts.js.
 */

import { brandIconEl, el } from '../widgets/dom-utils.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { chip, stateWord } from '../widgets/glance.js';
import { chartPainter } from './progress-charts.js';
import {
  agentShares, fmtN, githubSeries, repoRows, reposCaption, summary, tiles, tokenSeries,
} from './progress-model.js';

function glyph(name) {
  const span = el('span', 'progress-glyph');
  span.innerHTML = icon(name);
  return span;
}

// The word a missing figure carries: the half's own state when it is not
// readable, else what the metric is.
function missingWord(source, status) {
  if (status.state === 'unavailable') return 'unavailable';
  if (status.state === 'unknown') return 'unknown';
  return source === 'tokens' ? 'not measured' : 'unknown';
}

function signed(prefix, n) {
  return prefix + fmtN(n);
}

function figure(value, className, prefix) {
  const span = el('span', className, value == null ? '' : (prefix || '') + fmtN(value));
  return span;
}

function tileValue(tile, status) {
  const wrap = el('span', 'progress-tile-value');
  const known = tile.pair.filter(function (v) { return v != null; });
  if (!known.length) {
    const word = el('span', 'progress-missing', missingWord(tile.source, status));
    wrap.appendChild(word);
    return wrap;
  }
  if (tile.key === 'lines') {
    wrap.append(
      tile.pair[0] == null ? el('span', 'progress-missing', 'unknown') : el('span', 'progress-pos', signed('+', tile.pair[0])),
      ' ',
      tile.pair[1] == null ? el('span', 'progress-missing', 'unknown') : el('span', 'progress-neg', signed('−', tile.pair[1])),
    );
    return wrap;
  }
  tile.pair.forEach(function (v, i) {
    if (i) wrap.appendChild(el('span', 'progress-sep', '/'));
    wrap.appendChild(v == null ? el('span', 'progress-missing', missingWord(tile.source, status)) : figure(v));
  });
  return wrap;
}

function tileCaption(tile, data) {
  const pair = tile.pair;
  if (tile.key === 'lines' && pair[0] != null && pair[1] != null) {
    const net = pair[0] - pair[1];
    return 'net ' + (net < 0 ? '−' : '') + fmtN(Math.abs(net));
  }
  if (tile.key === 'prs' && pair[0] != null) {
    const days = Math.max(1, Math.round((Date.parse(data.to) - Date.parse(data.from)) / 864e5) + 1);
    return (pair[0] / days).toFixed(1) + ' a day';
  }
  if (tile.key === 'issues') return 'opened / closed';
  if (tile.key === 'tokens') return 'in / out';
  return '';
}

// `colourOnly` is the legend's swatch: the brand colour alone, no icon or letter.
// A row's mark is the icon on a neutral tile, because several brand icons are
// drawn in their own colour and would vanish on that colour.
function agentMark(info, extraClass, colourOnly) {
  const mark = el('span', 'progress-agent-mark ' + (extraClass || ''));
  if (colourOnly) {
    mark.style.background = 'var(' + info.color + ')';
    return mark;
  }
  if (info.brand) mark.appendChild(brandIconEl(info.brand));
  else mark.textContent = (info.name[0] || '?').toUpperCase();
  return mark;
}

function agentMeta(row) {
  if (row.state === 'not_measured') return 'Not measured: its local logs carry no token counts';
  if (row.state === 'unknown') return 'Unknown: no day of the range was measured';
  const gaps = row.unknown_days ? ' · ' + row.unknown_days + (row.unknown_days === 1 ? ' day' : ' days') + ' not measured' : '';
  return fmtN(row.tokens_in) + ' in · ' + fmtN(row.tokens_out) + ' out' + gaps;
}

const SOURCE_COPY = {
  github: {
    what: 'Lines, PRs, issues',
    from: 'Default-branch commits and merged PRs, read once and kept as daily rollups. Refresh reads only what is new.',
  },
  tokens: {
    what: 'Tokens',
    from: 'The hub’s per-day usage history for the agents that log token counts.',
  },
};

const STATE_SENTENCE = {
  stale: 'The last read failed; showing what was kept.',
  unknown: 'Not read yet.',
  unavailable: 'Could not be read right now.',
};

function sourceRow(key, status) {
  const copy = SOURCE_COPY[key];
  const row = el('li');
  row.dataset.source = key;
  row.appendChild(el('span', 'progress-source-what', copy.what));
  const label = key === 'github' ? 'GitHub' : 'LLM hub';
  const tail = status.state === 'ok' || status.state === 'stale'
    ? (status.age || status.word) + (status.state === 'stale' ? ' · stale' : '')
    : status.word;
  const age = label + ' · ' + tail;
  row.appendChild(status.state === 'ok' ? stateWord(age) : chip(age, 'attention'));
  row.appendChild(el('span', 'progress-source-from', STATE_SENTENCE[status.state] || copy.from));
  return row;
}

// `copy` is one copy of the markup: how to find its elements, its hatch, its charts.
function paintChart(copy, id, status, paint, subject) {
  const host = copy.node(id);
  if (host) copy.painter.paint(host, status.readable ? null : (subject || 'GitHub totals') + ' ' + status.word, paint);
}

function renderTiles(copy, data) {
  const sum = summary(data);
  const host = copy.node('progressTiles');
  host.replaceChildren();
  tiles(data).forEach(function (tile) {
    const status = tile.source === 'tokens' ? sum.tokens : sum.github;
    const card = el('div', 'progress-tile');
    card.dataset.tile = tile.key;
    const label = el('div', 'progress-tile-label');
    label.append(glyph(tile.glyph), tile.label);
    card.append(label, tileValue(tile, status));
    const sub = el('div', 'progress-tile-sub');
    const caption = tileCaption(tile, data);
    if (caption) sub.appendChild(el('span', null, caption));
    if (status.state === 'stale') sub.appendChild(chip('stale', 'neutral'));
    card.appendChild(sub);
    host.appendChild(card);
  });
}

function setNote(copy, id, status) {
  const note = copy.node(id);
  if (note) note.textContent = status.state === 'ok' ? '' : status.word;
}

function renderCharts(copy, data, sum) {
  const bucket = data.bucket;
  setNote(copy, 'progressLocNote', sum.github);
  setNote(copy, 'progressPrsNote', sum.github);
  setNote(copy, 'progressIssuesNote', sum.github);
  paintChart(copy, 'progressChartLoc', sum.github, function (host) {
    copy.painter.draw(host, githubSeries(data, ['lines_added', 'lines_removed']), {
      label: 'Lines added and removed', bucket: bucket,
      series: [
        { name: 'Added', kind: 'bar', fill: 'var(--success)', get: function (p) { return p.lines_added; } },
        { name: 'Removed', kind: 'bar', fill: 'url(#' + copy.hatch + ')', get: function (p) { return p.lines_removed == null ? null : -p.lines_removed; } },
      ],
    });
  });
  paintChart(copy, 'progressChartPrs', sum.github, function (host) {
    copy.painter.draw(host, githubSeries(data, ['prs_merged']), {
      label: 'PRs merged', bucket: bucket,
      series: [{ name: 'Merged', kind: 'bar', fill: 'var(--accent)', get: function (p) { return p.prs_merged; } }],
    });
  });
  paintChart(copy, 'progressChartIssues', sum.github, function (host) {
    copy.painter.draw(host, githubSeries(data, ['issues_opened', 'issues_closed']), {
      label: 'Issues opened and closed', bucket: bucket,
      series: [
        { name: 'Opened', kind: 'line', color: 'var(--accent)', point: 'circle', get: function (p) { return p.issues_opened; } },
        { name: 'Closed', kind: 'line', color: 'var(--success)', point: 'diamond', dash: '5 3', get: function (p) { return p.issues_closed; } },
      ],
    });
  });
}

function renderTokens(copy, data, direction) {
  const sum = summary(data);
  const series = tokenSeries(data, direction);
  const legend = copy.node('progressTokensLegend');
  legend.replaceChildren();
  series.agents.forEach(function (info) {
    const item = el('span');
    item.appendChild(agentMark(info, 'progress-legend-mark', true));
    item.append(info.name.replace(' Code', ''));
    legend.appendChild(item);
  });
  const status = series.agents.length
    ? { readable: true, word: '' }
    : { readable: false, word: missingWord('tokens', sum.tokens) };
  paintChart(copy, 'progressChartTokens', status, function (host) {
    copy.painter.draw(host, series.points, {
      label: 'Tokens ' + direction + ' by agent', bucket: data.bucket, stacked: true,
      series: series.agents.map(function (info) {
        return { name: info.name, kind: 'bar', fill: 'var(' + info.color + ')', get: function (p) { return p[info.id]; } };
      }),
    });
  }, 'Tokens');
}

function renderRepos(copy, data, sort) {
  const rows = repoRows(data, sort);
  const body = copy.node('progressRepos').querySelector('tbody');
  body.replaceChildren();
  if (!rows.length) {
    const row = el('tr');
    const cell = el('td', 'progress-table-empty', 'No repos read yet');
    cell.colSpan = 6;
    row.appendChild(cell);
    body.appendChild(row);
  }
  rows.forEach(function (r) {
    const row = el('tr');
    row.dataset.repo = r.repo;
    const name = el('td', 'progress-repo', r.repo);
    if (r.state === 'stale') name.appendChild(chip('stale', 'neutral'));
    row.appendChild(name);
    row.appendChild(el('td', 'num progress-pos', '+' + fmtN(r.lines_added)));
    row.appendChild(el('td', 'num progress-neg', '−' + fmtN(r.lines_removed)));
    [r.prs_merged, r.issues_opened, r.issues_closed].forEach(function (v) {
      row.appendChild(el('td', 'num', fmtN(v)));
    });
    body.appendChild(row);
  });
  copy.node('progressRepos').querySelectorAll('th button').forEach(function (button) {
    if (button.dataset.sort === sort) button.setAttribute('aria-sort', 'descending');
    else button.removeAttribute('aria-sort');
  });
  copy.node('progressReposMeta').textContent = reposCaption(data);
}

function renderAgents(copy, data, sum) {
  const rows = agentShares(data);
  const split = copy.node('progressSplit');
  const list = copy.node('progressAgents');
  split.replaceChildren();
  list.replaceChildren();
  rows.forEach(function (row) {
    if (row.share) {
      const seg = el('i');
      seg.style.width = (row.share * 100).toFixed(2) + '%';
      seg.style.background = 'var(' + row.info.color + ')';
      seg.title = row.info.name;
      split.appendChild(seg);
    }
    const item = el('div', 'progress-agent-row');
    item.dataset.agent = row.id;
    item.appendChild(agentMark(row.info));
    item.appendChild(el('span', 'progress-agent-name', row.info.name));
    const share = row.share == null ? '–' : (row.share * 100).toFixed(row.share < 0.01 && row.share > 0 ? 1 : 0) + '%';
    item.appendChild(el('span', 'progress-agent-share', share));
    item.appendChild(el('span', 'progress-agent-meta', agentMeta(row)));
    list.appendChild(item);
  });
  if (!rows.length) {
    list.appendChild(el('p', 'progress-note', 'No agent reported tokens: ' + missingWord('tokens', sum.tokens)));
  }
  split.hidden = !split.childElementCount;
}

function renderSources(copy, sum) {
  const host = copy.node('progressSources');
  host.replaceChildren(sourceRow('github', sum.github), sourceRow('tokens', sum.tokens));
}

/**
 * The renderer of one copy of the markup.
 *
 * node(id) finds the element the sheet knows by that id; `hatch` is the id of
 * this copy's "Removed" pattern. `render(data, { direction, sort })` draws
 * everything, `renderTokens` and `renderRepos` only what a control changed,
 * and `dispose()` stops following the charts' size.
 */
export function progressFigures(node, hatch) {
  const copy = { node: node, hatch: hatch, painter: chartPainter() };
  return {
    render: function (data, opts) {
      const sum = summary(data);
      renderTiles(copy, data);
      renderCharts(copy, data, sum);
      renderTokens(copy, data, opts.direction);
      renderRepos(copy, data, opts.sort);
      renderAgents(copy, data, sum);
      renderSources(copy, sum);
    },
    renderTokens: function (data, direction) { renderTokens(copy, data, direction); },
    renderRepos: function (data, sort) { renderRepos(copy, data, sort); },
    dispose: copy.painter.dispose,
  };
}
