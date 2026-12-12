/* A session log's message time: how old it is, in the viewer's local day.
 *
 * Today is the clock alone, yesterday says so, anything older is its date.
 * Hovering shows the full date and time; on a touch screen a long-press puts
 * it in place of the label for a few seconds (iOS never shows a `title`).
 * stampLabel() is a plain function of the timestamp and "now", pinned under
 * Node by tests/js/chat/time_stamp.test.mjs.
 */

const PRESS_MS = 500;
const PRESS_SLOP_PX = 8;
const SHOWN_MS = 4000;

const SHAPES = {
  time: { hour: '2-digit', minute: '2-digit' },
  day: { month: 'short', day: 'numeric' },
  dayYear: { month: 'short', day: 'numeric', year: 'numeric' },
  fullDay: { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric' },
};
const formats = {};

// One formatter per shape for every entry. Building the first one loads the
// locale's data (~50 ms on a throttled phone), so boot warms it in idle time
// rather than the first chat paying for it.
function format(shape, date) {
  // The clock is the viewer's own; a date's words are English like the rest of
  // the app, so "Yesterday" never sits beside another language's month.
  if (!formats[shape]) {
    formats[shape] = new Intl.DateTimeFormat(shape === 'time' ? [] : 'en-US', SHAPES[shape]);
  }
  return formats[shape].format(date);
}

export function warmTimeFormat() {
  format('time', 0);
}

function parse(ts) {
  if (!ts) return null;
  const d = new Date(ts);
  return Number.isNaN(d.getTime()) ? null : d;
}

// Calendar days, not 24-hour spans: a clock change leaves midnight where it is.
function dayStart(date, back) {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate() - (back || 0)).getTime();
}

// '' for a value that can't be read, so the caller drops the part.
export function stampLabel(ts, now) {
  const d = parse(ts);
  if (!d) return '';
  const ref = now || new Date();
  if (d.getTime() >= dayStart(ref)) return format('time', d);
  if (d.getTime() >= dayStart(ref, 1)) return 'Yesterday · ' + format('time', d);
  return format(d.getFullYear() === ref.getFullYear() ? 'day' : 'dayYear', d);
}

export function fullStamp(ts) {
  const d = parse(ts);
  return d ? format('fullDay', d) + ' · ' + format('time', d) : '';
}

function relabel(el, now) {
  el.dataset.day = String(dayStart(now));
  el.textContent = stampLabel(el.dateTime, now);
}

function wireLongPress(el) {
  let timer = null;
  let back = null;
  let from = null;
  let held = false;
  function cancel() {
    clearTimeout(timer);
    timer = null;
  }
  el.addEventListener('pointerdown', function (ev) {
    held = false;
    if (ev.pointerType === 'mouse') return;
    from = { x: ev.clientX, y: ev.clientY };
    cancel();
    timer = setTimeout(function () {
      held = true;
      el.textContent = el.title;
      clearTimeout(back);
      back = setTimeout(function () { relabel(el, new Date()); }, SHOWN_MS);
    }, PRESS_MS);
  });
  el.addEventListener('pointermove', function (ev) {
    if (timer && Math.hypot(ev.clientX - from.x, ev.clientY - from.y) > PRESS_SLOP_PX) cancel();
  });
  el.addEventListener('pointerup', cancel);
  el.addEventListener('pointercancel', cancel);
  el.addEventListener('contextmenu', function (ev) {
    if (timer || held) ev.preventDefault();
  });
  // The release of a long-press still clicks: it must not fold the turn whose
  // header holds the time.
  el.addEventListener('click', function (ev) {
    if (!held) return;
    held = false;
    ev.preventDefault();
    ev.stopPropagation();
  });
}

// The time as an element, or null for a value that can't be read.
export function timeEl(ts) {
  const d = parse(ts);
  if (!d) return null;
  const el = document.createElement('time');
  el.className = 'tr-stamp';
  el.dateTime = d.toISOString();
  el.title = fullStamp(d);
  relabel(el, new Date());
  wireLongPress(el);
  return el;
}

// A view left open past midnight: relabel what was drawn on an earlier day.
export function restamp(root) {
  const now = new Date();
  const today = String(dayStart(now));
  root.querySelectorAll('time.tr-stamp').forEach(function (el) {
    if (el.dataset.day !== today) relabel(el, now);
  });
}
