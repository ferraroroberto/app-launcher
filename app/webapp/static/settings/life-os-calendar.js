/* Settings > Life OS > Google Calendar: the connection row, the writable
 * calendars and the two switches the life-os calendar helper reads.
 *
 * The row is the vendored google-connection's (GET /api/google/connection).
 * GET /api/life-os/calendar/calendars -> {available, reason, calendars:
 * [{id, name, primary}]}. The picks and the switches are config fields saved
 * through POST /api/config, and the server's answer is what is drawn.
 * Calendar names are private, so listing them takes the passkey.
 *
 * Google is asked when Settings opens and when the sheet opens, never polled.
 */

import { els, state } from '../state.js';
import { jsonApi } from '../api.js';
import { terminalJsonApi } from '../webauthn.js';
import { actionRow } from '../action-rows.js';
import { setSwitch, switchEl } from '../_vendored/switch/switch.js';
import { initGoogleConnection } from '../_vendored/google-connection/google-connection.js';
import { patchConfig, wireConfigSwitch } from './claude-options.js';

// The last listing read. Null until one answered.
let listing = null;
// A slower answer for an earlier opening of the sheet is dropped.
let readSeq = 0;
let saving = false;

function writableIds() {
  const ids = state.config && state.config.life_os_calendar_write_ids;
  return Array.isArray(ids) ? ids : [];
}

/**
 * The rows to draw: every listed calendar, then every picked id the listing
 * does not hold, so a pick can always be turned off. None until a listing
 * answered, so a bare id never flashes where its name is about to be.
 */
function calendarRows() {
  if (!listing) return [];
  const listed = listing.calendars || [];
  const known = new Set(listed.map(function (c) { return c.id; }));
  const unlisted = writableIds()
    .filter(function (id) { return !known.has(id); })
    .map(function (id) {
      const name = id === 'primary' ? 'Primary calendar' : id;
      const meta = listing.available ? 'Not in your writable calendars' : '';
      return { id: id, name: name, meta: meta };
    });
  return listed
    .map(function (c) { return { id: c.id, name: c.name, meta: '' }; })
    .concat(unlisted);
}

async function save(id, on, sw) {
  if (saving) return;
  saving = true;
  setSwitch(sw, on);
  els.lifeOsCalendarsList.querySelectorAll('[role="switch"]').forEach(function (b) { b.disabled = true; });
  const others = writableIds().filter(function (other) { return other !== id; });
  // A failed save toasts, and the redraw below puts the switch back.
  await patchConfig({ life_os_calendar_write_ids: on ? others.concat(id) : others });
  saving = false;
  render();
}

function calendarRow(row) {
  const sw = switchEl(writableIds().indexOf(row.id) !== -1, {
    label: 'Skills may write to ' + row.name,
    onToggle: function (next, btn) { save(row.id, next, btn); },
  });
  sw.dataset.track = 'life-os-calendars.calendar';
  // With no config read, a save would replace picks nobody has seen.
  sw.disabled = !state.config;
  return actionRow({ title: row.name, meta: row.meta, inert: true, trailing: sw }).li;
}

function statusText(rows) {
  if (!listing) return 'Reading your calendars…';
  if (!listing.available) return listing.reason || 'The calendars could not be read.';
  return rows.length ? '' : 'Google lists no calendar this account can write to.';
}

function render() {
  const rows = calendarRows();
  els.lifeOsCalendarsList.replaceChildren(...rows.map(calendarRow));
  els.lifeOsCalendarsList.dataset.state = !listing ? 'loading' : (listing.available ? 'ready' : 'error');
  const status = statusText(rows);
  els.lifeOsCalendarsStatus.textContent = status;
  els.lifeOsCalendarsStatus.hidden = !status;
  els.lifeOsCalendarsRetry.hidden = !(listing && !listing.available);
}

async function readCalendars() {
  const mine = (readSeq += 1);
  listing = null;
  render();
  let answer;
  try {
    answer = await terminalJsonApi('/api/life-os/calendar/calendars');
  } catch (exc) {
    const reason = 'The calendars could not be read: ' + (exc.message || exc);
    answer = { available: false, reason: reason, calendars: [] };
  }
  if (mine !== readSeq) return;
  listing = answer;
  render();
}

/** Paint the two switches from GET /api/config. Only a literal true is on, so
 * a value that was not read shows off. */
export function renderLifeOsCalendar(body) {
  if (!els.lifeOsCalendarCreateToggle) return;
  setSwitch(els.lifeOsCalendarCreateToggle, body.life_os_calendar_allow_create === true);
  setSwitch(els.lifeOsCalendarDeleteToggle, body.life_os_calendar_allow_delete === true);
}

export function wireLifeOsCalendar() {
  wireConfigSwitch(els.lifeOsCalendarCreateToggle, 'life_os_calendar_allow_create',
    { label: 'Skills creating events' });
  wireConfigSwitch(els.lifeOsCalendarDeleteToggle, 'life_os_calendar_allow_delete',
    { label: 'Skills deleting events' });
  const google = initGoogleConnection(els.googleConnection, {
    fetchJson: function (url) { return jsonApi(url); },
    glyphs: { calendar: 'calendar-days' },
  });
  document.addEventListener('launcher:tab', function (e) {
    if (e.detail && e.detail.tab === 'settings') google.refresh();
  });
  document.querySelectorAll('[data-sheet="lifeOsCalendarsSheet"]').forEach(function (btn) {
    btn.addEventListener('click', readCalendars);
  });
  els.lifeOsCalendarsRetry.addEventListener('click', readCalendars);
}
