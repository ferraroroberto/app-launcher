/* Settings > Notifications: web push for this device.
 *
 * Read when Settings opens, never polled. The browser decides whether this
 * device can receive push at all; the server decides whether this instance
 * sends (a worktree or the gate's webapp does not). Either "no" hides every
 * switch and shows the reason, so no switch looks on and does nothing. The
 * device switch subscribes through the service worker at /push-sw.js; the kind,
 * quiet and urgent switches are this device's own, saved server-side and honoured
 * there. A switch paints the server's answer, never an optimistic flip, and one
 * the server has not answered for reads UNKNOWN.
 */
import { apiFailToast, jsonApi, toast } from '../api.js';
import { setSwitch } from '../_vendored/controls/switch/switch.js';
import { usage } from '../shell/usage.js';
import { activeRegistration } from './push-worker.js';
import { terminalJsonApi, terminalTokenAtHand } from '../shell/webauthn.js';

const SW_URL = '/push-sw.js';

function el(id) { return document.getElementById(id); }

function kindRows() {
  return Array.prototype.slice.call(document.querySelectorAll('[data-web-push-kind]'));
}

function urgentRows() {
  return Array.prototype.slice.call(document.querySelectorAll('[data-web-push-urgent]'));
}

function showStatus(text) {
  const status = el('webPushStatus');
  if (!status) return;
  status.textContent = text || '';
  status.hidden = !text;
}

function isIos() {
  return /iPad|iPhone|iPod/.test(navigator.userAgent) ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
}

function standalone() {
  return (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) ||
    navigator.standalone === true;
}

// Why this browser cannot receive push, or '' when it can.
export function browserBlocker(env) {
  if (!env.secure) return 'Notifications need the app opened over HTTPS.';
  if (env.ios && !env.standalone) {
    return 'On iPhone, add the app to the Home Screen and open it from there to get notifications.';
  }
  if (!env.push) return 'This browser cannot receive push notifications.';
  if (env.permission === 'denied') {
    return 'Notifications are blocked for this app; allow them in the browser or phone settings.';
  }
  return '';
}

function browserEnv() {
  return {
    secure: window.isSecureContext === true,
    ios: isIos(),
    standalone: standalone(),
    push: 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window,
    permission: 'Notification' in window ? Notification.permission : 'default',
  };
}

function keyBytes(b64url) {
  const pad = '='.repeat((4 - (b64url.length % 4)) % 4);
  const raw = atob((b64url + pad).replace(/-/g, '+').replace(/_/g, '/'));
  return Uint8Array.from(raw, function (c) { return c.charCodeAt(0); });
}

const view = { server: null, sub: null, prefs: null };

function paintSwitch(btn, value) {
  if (!btn) return;
  if (value === null) {
    setSwitch(btn, false);
    btn.setAttribute('aria-checked', 'mixed');
    btn.querySelector('.toggle-label').textContent = 'UNKNOWN';
  } else {
    setSwitch(btn, value);
  }
}

function render() {
  el('webPushHelp').hidden = false;
  const subscribed = !!view.sub;
  const known = subscribed && !!view.prefs;
  el('webPushGroup').hidden = false;
  el('webPushDeviceRow').hidden = false;
  paintSwitch(el('webPushDeviceToggle'), subscribed);
  kindRows().forEach(function (row) {
    row.hidden = !subscribed;
    paintSwitch(row.querySelector('.toggle'), known ? !!view.prefs.kinds[row.dataset.webPushKind] : null);
  });
  el('webPushQuietRow').hidden = !subscribed;
  if (known) {
    const q = view.prefs.quiet;
    el('webPushQuietLabel').textContent = 'Quiet ' + q.start + ' to ' + q.end;
  }
  paintSwitch(el('webPushQuietToggle'), known ? !!view.prefs.quiet.on : null);
  // An urgent switch means nothing while quiet hours are off, so it shows only while they are on.
  urgentRows().forEach(function (row) {
    row.hidden = !(known && view.prefs.quiet.on);
    paintSwitch(row.querySelector('.toggle'), known ? view.prefs.urgent.indexOf(row.dataset.webPushUrgent) >= 0 : null);
  });
  showStatus(subscribed && !known ? 'Tap a switch to unlock with your passkey and see this device\'s choices.' : '');
}

// No switch can work here: the card goes (an empty card draws as a stray
// line) and only the reason shows.
function hideAll(reason) {
  el('webPushHelp').hidden = true;
  el('webPushGroup').hidden = true;
  el('webPushDeviceRow').hidden = true;
  kindRows().forEach(function (row) { row.hidden = true; });
  el('webPushQuietRow').hidden = true;
  urgentRows().forEach(function (row) { row.hidden = true; });
  showStatus(reason);
}

// A step that fails says which one, so a repeat failure is diagnosable from the console.
async function step(name, work) {
  try {
    return await work();
  } catch (exc) {
    console.warn('[web-push] ' + name + ' failed:', exc);
    throw exc;
  }
}

// register() resolves while the worker is still installing; the subscribe needs it active.
async function registration() {
  await step('register', function () { return navigator.serviceWorker.register(SW_URL, { scope: '/' }); });
  return step('worker start', function () { return activeRegistration(navigator.serviceWorker.ready); });
}

async function loadPrefs() {
  const body = await terminalJsonApi('/api/web-push/device', { method: 'POST', body: { endpoint: view.sub.endpoint } });
  if (!body.subscribed) {
    // The server forgot this device (its subscription was dropped as gone):
    // subscribe again so the switches mean something.
    const again = await terminalJsonApi('/api/web-push/subscribe', { method: 'POST', body: { subscription: view.sub.toJSON() } });
    view.prefs = again.prefs;
  } else {
    view.prefs = body.prefs;
  }
}

export async function refreshWebPush() {
  if (!el('webPushGroup')) return;
  const blocker = browserBlocker(browserEnv());
  if (blocker) { hideAll(blocker); return; }
  try {
    view.server = await jsonApi('/api/web-push');
  } catch (exc) {
    hideAll('Notifications could not be checked: the launcher did not answer.');
    return;
  }
  if (!view.server.sends || !view.server.public_key) {
    hideAll('This copy of the launcher (' + (view.server.reason || 'not the installed one') +
      ') sends no notifications; subscribe from the installed app.');
    return;
  }
  try {
    // Only a subscribe registers the worker; opening Settings just looks.
    const reg = await navigator.serviceWorker.getRegistration('/');
    view.sub = reg ? await reg.pushManager.getSubscription() : null;
    view.prefs = null;
    if (view.sub && terminalTokenAtHand()) await loadPrefs();
  } catch (exc) {
    hideAll('Notifications could not be set up on this device: ' + ((exc && exc.message) || 'unknown error') + '.');
    return;
  }
  render();
}

async function subscribeDevice() {
  const permission = await Notification.requestPermission();
  if (permission !== 'granted') {
    hideAll(browserBlocker(Object.assign(browserEnv(), { permission: 'denied' })));
    return;
  }
  const reg = await registration();
  const sub = await step('subscribe', function () {
    return reg.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: keyBytes(view.server.public_key),
    });
  });
  const body = await terminalJsonApi('/api/web-push/subscribe', { method: 'POST', body: { subscription: sub.toJSON() } });
  view.sub = sub;
  view.prefs = body.prefs;
  usage.track('push.subscribed');
  toast('Board notifications are on for this device.', 'good');
}

async function unsubscribeDevice() {
  const endpoint = view.sub.endpoint;
  await terminalJsonApi('/api/web-push/unsubscribe', { method: 'POST', body: { endpoint: endpoint } });
  usage.track('push.unsubscribed');
  await view.sub.unsubscribe();
  view.sub = null;
  view.prefs = null;
  toast('Board notifications are off for this device.', 'good');
}

async function onDevice() {
  try {
    if (view.sub) await unsubscribeDevice(); else await subscribeDevice();
  } catch (exc) {
    apiFailToast('Notifications change failed', exc);
  }
  render();
}

async function savePrefs(changes) {
  try {
    if (!view.prefs) {
      // The first tap unlocks: it reads the saved choices instead of guessing them.
      await loadPrefs();
    } else {
      const body = await terminalJsonApi('/api/web-push/prefs', {
        method: 'POST', body: Object.assign({ endpoint: view.sub.endpoint }, changes),
      });
      view.prefs = body.prefs;
    }
  } catch (exc) {
    apiFailToast('Notifications change failed', exc);
  }
  render();
}

export function wireWebPush() {
  if (!el('webPushGroup')) return;
  el('webPushDeviceToggle').addEventListener('click', onDevice);
  kindRows().forEach(function (row) {
    row.querySelector('.toggle').addEventListener('click', function () {
      const kind = row.dataset.webPushKind;
      const kinds = {};
      kinds[kind] = !(view.prefs && view.prefs.kinds[kind]);
      savePrefs({ kinds: kinds });
    });
  });
  el('webPushQuietToggle').addEventListener('click', function () {
    savePrefs({ quiet: { on: !(view.prefs && view.prefs.quiet.on) } });
  });
  urgentRows().forEach(function (row) {
    row.querySelector('.toggle').addEventListener('click', function () {
      const kind = row.dataset.webPushUrgent;
      // The server takes the whole set, so send it with this kind flipped.
      const held = view.prefs ? view.prefs.urgent : [];
      savePrefs({ urgent: held.indexOf(kind) >= 0 ? held.filter(function (k) { return k !== kind; }) : held.concat([kind]) });
    });
  });
  document.addEventListener('launcher:tab', function (e) {
    if (e.detail && e.detail.tab === 'settings') refreshWebPush();
  });
}
