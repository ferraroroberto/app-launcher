/* A Life OS conversation in words: its name, its date and its summary, shared
 * by its row, its sheet and the Archived and System folds. */

import { calendarDaysFromToday } from '../shared/format.js';

// `<skill>/<file>`: the id a row, a pin and a link share.
export function convoId(r) {
  return (r.skill || '') + '/' + (r.file || '');
}

// What a conversation is called: the owner's title when set, else the
// digest topic, which keeps updating underneath it.
export function convoName(r) {
  return r.title || r.topic || r.slug || r.file || 'untitled';
}

// A day as people say it: Today, Yesterday, "3 days ago" within the week,
// then the short date (with the year only when it is not this one). The
// index's dates are calendar days (YYYY-MM-DD), read in local time. English
// like the words around it: the browser's own locale (es on the owner's
// phone) printed "1 ago" for 1 August, which reads as "1 [day] ago".
export function convoWhen(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso || ''));
  if (!m) return '';
  const day = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
  const days = calendarDaysFromToday(day);
  if (days === 0) return 'Today';
  if (days === 1) return 'Yesterday';
  if (days > 1 && days < 7) return days + ' days ago';
  const format = { month: 'short', day: 'numeric' };
  if (day.getFullYear() !== new Date().getFullYear()) format.year = 'numeric';
  return new Intl.DateTimeFormat('en-GB', format).format(day);
}

// The conversation's summary as one plain paragraph. A newer index
// entry carries it whole; an older one has decisions and
// open loops, which read as consecutive sentences with their labels dropped.
// The digest writes a literal "none" for an empty section: that is noise,
// not a sentence.
export function convoSummary(r) {
  const clean = function (value) {
    const text = String(value || '').trim();
    return text.toLowerCase() === 'none' ? '' : text;
  };
  const whole = clean(r.summary);
  if (whole) return whole;
  return [clean(r.decisions), clean(r.open_loops)].filter(Boolean)
    .map(function (text) { return /[.!?…]$/.test(text) ? text : text + '.'; })
    .join(' ');
}
