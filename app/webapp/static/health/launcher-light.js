/* The header's health light: is the launcher itself all right?
 *
 * One mark per tab header, left of the CPU reading, each state its own shape
 * as well as its own colour: a green dot (all good), an amber triangle (a
 * forced restart or a failed doorbell ring in the last hour), a red
 * square (the webapp or the session host is not answering), a muted ring (not
 * known, never drawn as good).
 *
 * It rides on the CPU reading's poll (system-load.js), which hands it every
 * answer and every failure: a webapp that is down cannot say so, so a poll
 * that got no answer is what turns the light red. The tap's sheet is fetched
 * after the first answer, because it must open while the webapp is down.
 */

import { AuthRequiredError, toast } from '../api.js';
import { fmtCardStamp } from '../shared/format.js';
import { offerReload } from '../shell/stale-chunk.js';

const WORDS = { ok: 'all good', attention: 'needs a look', danger: 'session host not answering', unknown: 'not known' };

// `facts` is the server's answer (src/monitoring/launcher_health.py), null when
// it could not be read; `down` is true while the webapp does not answer.
const view = { level: 'unknown', facts: null, down: false, answeredAt: null };
let sheet = null;

// "15:29" today, "14 Oct, 15:29" on any other day: an hour can span midnight.
export function stamp(value) {
  const short = fmtCardStamp(value);
  if (!short || short.includes(':')) return short;
  return short + ', ' + new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit' }).format(new Date(value));
}

function words() {
  if (!view.down) return WORDS[view.level];
  return 'not answering, ' + (view.answeredAt ? 'last answer at ' + stamp(view.answeredAt) : 'no answer yet');
}

function render() {
  const text = 'Launcher health: ' + words();
  document.querySelectorAll('.health-light').forEach(function (btn) {
    btn.dataset.level = view.level;
    btn.title = text;
    btn.setAttribute('aria-label', text + '. Show details');
  });
  if (sheet) sheet.renderLauncherSheet(view);
}

async function loadSheet() {
  sheet = sheet || await import('./launcher-sheet.js');
}

export function launcherAnswered(facts) {
  view.facts = facts && WORDS[facts.level] ? facts : null;
  view.level = view.facts ? facts.level : 'unknown';
  view.down = false;
  view.answeredAt = Date.now();
  render();
  loadSheet().catch(function () {});
}

export function launcherFailed(exc) {
  // An error the launcher sent is still an answer. A proxy in front of a dead
  // webapp answers 502 or above with a page of its own, never the app's JSON.
  if (exc instanceof AuthRequiredError || (exc.status && (exc.status < 502 || exc.body))) {
    launcherAnswered(null);
    return;
  }
  view.facts = null;
  view.level = 'danger';
  view.down = true;
  render();
}

export function wireLauncherLight() {
  render();
  document.querySelectorAll('.health-light').forEach(function (btn) {
    btn.addEventListener('click', function () {
      loadSheet().catch(offerReload).then(function () { sheet.openLauncherSheet(view); })
        .catch(function () { toast('Launcher ' + words(), 'error'); });
    });
  });
}
