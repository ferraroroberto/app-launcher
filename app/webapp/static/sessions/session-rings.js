/* A session's two rings: its CPU share, then its context use.
 *
 * The one drawing of both, in a Sessions row and in the session view's header.
 * The first ring is the CPU share only while the agent works; otherwise the
 * same track holds an icon for what the session is doing. The context ring is
 * always there. The rings have no click: their words are the tooltip, and a
 * held finger toasts them.
 *
 * An unknown figure is an empty ring with a dash, never 0.
 */

import { contextTier } from '../shared/format.js';
import { bindLongPressHint } from '../widgets/long-press-hint.js';
import { loadText } from './lane-load.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
const SIZE = 26;
const STROKE = 2.5;
const RADIUS = (SIZE - STROKE) / 2;
// Computed rather than set through pathLength, which older iOS WebKit ignores
// for stroke-dasharray.
const LENGTH = 2 * Math.PI * RADIUS;

// Line icons on a 24px grid, by sessionMarkState()'s answer.
const STATE_ICONS = {
  idle: 'M20.985 12.486a9 9 0 1 1-9.473-9.472c.405-.022.617.46.402.803a6 6 0 0 0 8.268 8.268c.344-.215.825-.004.803.401',
  waiting: 'M9 6v12M15 6v12',
  finished: 'M20 6 9 17l-5-5',
  stopping: 'M18 6 6 18M6 6l12 12',
};
const STATE_WORDS = {
  idle: 'Idle',
  waiting: 'Waiting for you',
  finished: 'Finished',
  stopping: 'Quitting',
  unknown: 'Status could not be read',
};

// Why there is no context figure, by the server's reason (plus the states only
// this side knows).
const UNKNOWN_WHY = {
  not_reported: 'not reported yet (new session or just compacted)',
  not_showing: 'no statusline on screen',
  no_indicator: 'agy does not report context use in this session (started before the launcher turned its indicator on)',
  detached: 'a detached session has no screen to read',
  no_screen: 'the terminal screen can’t be read',
  unsupported_agent: 'this agent does not report it',
  session_not_found: 'the session is no longer running',
  session_host_unreachable: 'the session host isn’t answering',
  failed: 'the launcher didn’t answer',
};

function isFigure(value) {
  return typeof value === 'number' && isFinite(value);
}

function svgEl(name, attrs) {
  const el = document.createElementNS(SVG_NS, name);
  Object.keys(attrs).forEach(function (key) { el.setAttribute(key, attrs[key]); });
  return el;
}

function circle(className, extra) {
  return svgEl('circle', Object.assign(
    { class: className, cx: SIZE / 2, cy: SIZE / 2, r: RADIUS, 'stroke-width': STROKE }, extra));
}

// One ring: the track, the filled arc for a known percentage, and what stands
// inside (an icon's path, or text).
function ring(kind, hint, percent, inside) {
  const el = document.createElement('span');
  el.className = 'session-ring';
  el.dataset.ring = kind;
  el.title = hint;
  el.setAttribute('role', 'img');
  el.setAttribute('aria-label', hint);
  const svg = svgEl('svg', { viewBox: '0 0 ' + SIZE + ' ' + SIZE, 'aria-hidden': 'true', focusable: 'false' });
  svg.appendChild(circle('session-ring-track', {}));
  if (isFigure(percent)) {
    const filled = LENGTH * Math.max(0, Math.min(100, percent)) / 100;
    svg.appendChild(circle('session-ring-fill', {
      'stroke-dasharray': filled.toFixed(2) + ' ' + LENGTH.toFixed(2),
      transform: 'rotate(-90 ' + SIZE / 2 + ' ' + SIZE / 2 + ')',
    }));
  }
  el.appendChild(svg);
  if (inside.icon) {
    const glyph = svgEl('svg', { class: 'session-ring-icon', viewBox: '0 0 24 24', 'aria-hidden': 'true', focusable: 'false' });
    glyph.appendChild(svgEl('path', { d: inside.icon }));
    el.appendChild(glyph);
  } else {
    const label = document.createElement('span');
    label.className = 'session-ring-label';
    label.textContent = inside.text;
    el.appendChild(label);
  }
  bindLongPressHint(el);
  return el;
}

function cpuHint(load) {
  return load ? 'CPU ' + loadText(load) : loadText(null);
}

function cpuRing(status, load) {
  if (status === 'working') {
    const el = ring('cpu', cpuHint(load), load ? load.percent : null,
      { text: load ? String(load.percent) : '–' });
    if (load && load.hot) el.dataset.hot = 'true';
    return el;
  }
  const words = STATE_WORDS[status] || STATE_WORDS.unknown;
  const el = ring('state', load ? words + ' · ' + cpuHint(load) : words, null,
    STATE_ICONS[status] ? { icon: STATE_ICONS[status] } : { text: '?' });
  el.dataset.mark = STATE_WORDS[status] ? status : 'unknown';
  return el;
}

function contextRing(percent, stale, reason) {
  const known = isFigure(percent);
  const hint = known
    ? 'Context window ' + percent + '% used' + (stale ? ' (last reported)' : '')
    : 'Context window unknown' + (UNKNOWN_WHY[reason] ? ': ' + UNKNOWN_WHY[reason] : '');
  const el = ring('context', hint, known ? percent : null, { text: known ? String(percent) : '–' });
  el.dataset.tier = known ? contextTier(percent) : 'unknown';
  if (known && stale) el.dataset.stale = 'true';
  return el;
}

/**
 * The pair for one reading.
 *
 * @param {{status: string, load: ?object, percent: ?number, stale?: boolean,
 *   reason?: ?string}} reading `status` is sessionMarkState()'s answer or
 *   'stopping'; `percent` is the context use.
 * @returns {HTMLSpanElement}
 */
export function sessionRings(reading) {
  const pair = document.createElement('span');
  pair.className = 'session-rings';
  pair.append(
    cpuRing(reading.status, reading.load),
    contextRing(reading.percent, reading.stale, reading.reason));
  return pair;
}
