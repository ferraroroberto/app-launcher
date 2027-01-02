/* Entry point: wires every module together, runs boot(), drives polls.
 *
 * Modules export named functions; this file is the only place that
 * sequences them. Each wireX() attaches DOM listeners exactly once;
 * each fetchX() refreshes its slice of state and re-renders.
 */

import { els, state, BOARD_POLL_MS, GIT_STATUS_POLL_MS, JOBS_POLL_MS, LISTENERS_POLL_MS, RUNNING_APPS_POLL_MS, SESSIONS_POLL_MS, SYSTEM_LOAD_POLL_MS, TUNNEL_POLL_MS, WEBAUTHN_POLL_MS } from './state.js';
import { AuthRequiredError, apiFailToast, authHeaders, consumeUrlParam, jsonApi, setSignInHandler, toast, writeToken } from './api.js';
import { flowPageAsked, openFlowPage, setTab, wireTabs } from './tabs.js';
import { wireUsageLog } from './shell/usage.js';
import { initPerfTiming } from './shell/perf-timing.js';
import { initBuildWatch } from './_vendored/shell/build-watch/build-watch.js';
import { bindTextSize } from './_vendored/shell/text-size/text-size.js';
import { buildReadoutText } from './_vendored/shell/page-foot/page-foot.js';
import { wireAutoUpdate, wireBuildRestart, wireStartupUpdate } from './shared/build-restart.js';
import { fetchConfig, wireClaudeOptions, wireConfigSwitch } from './settings/claude-options.js';
import { fetchRateLimits, fetchSessions, openSessionAwaitsLink, paintLastKnownSessions, redrawSessions, renderSessions, wireSessions } from './sessions/sessions.js';
import { wireChannelSessions } from './sessions/channel-sessions.js';
import { fetchContextFilter } from './settings/context-filter.js';
import { wireUsageMeter } from './widgets/usage-meter.js';
import { wireProgressSheet } from './progress/progress-sheet.js';
import { wireUsageMenu } from './progress/usage-menu.js';
import { fetchSystemLoad, wireSystemLoad } from './shell/system-load.js';
import { fetchAgents, fetchApps, fetchRunningApps, wireApps } from './apps/apps.js';
import { refreshGitStatus } from './apps/apps-coding.js';
import { fetchListeners } from './apps/apps-listeners.js';
import { fetchChannels, fetchSkills, openConvoByLink, wireLifeOs } from './skill-repo/skill-repo.js';
import { ifViewLoaded, loadView, openView, wireLazyViews } from './shared/lazy-views.js';
import { wireHtmlViewer, wireImageLightbox } from './widgets/lightbox.js';
import { wireFolderView } from './chat/folder-view.js';
import { fetchGates } from './sessions/gates-card.js';
import { fetchNextStart, NEXT_START_POLL_MS } from './sessions/next-start.js';
import { openScreenWindow, wireScreenView } from './screen/screen-view.js';
import { wireTokens } from './settings/tokens.js';
import { wireTunnels } from './settings/tunnels.js';
import { wireVoiceConnector } from './settings/voice-connector.js';
import { wireFleetScope } from './settings/fleet-scope.js';
import { wireInspiration } from './settings/inspiration.js';
import { wireDiagnostics } from './settings/diagnostics.js';
import { wireDataStructure } from './settings/data-structure.js';
import { wireSecurity } from './settings/security.js';
import { wireWebPush } from './settings/web-push.js';
import { wireDocuments } from './settings/documents.js';
import { wireLifeOsCalendar } from './settings/skill-repo-calendar.js';
import { showPath, wireSettingsSheets } from './settings/settings-sheets.js';
import { wireRemotePowerGuard } from './settings/remote-power-guard.js';
import { wireLidKeepAwake } from './settings/lid-keep-awake.js';
import { wireTelegramBots } from './settings/telegram-bots.js';
import { wireScreenTime } from './screen/screen-time.js';
import { wireActivityUsage } from './settings/activity-usage.js';
import { openTerminal, wireTerminal } from './terminal/terminal.js';
import { forgetSessionOrigin } from './sessions/session-overlay.js';
import { redrawModelPicker } from './terminal/model-chip.js';
import { wireChatPane } from './chat/session-transcript.js';
import { wireQuoteCopy } from './composer/quote-copy.js';
import { wireChanges } from './changes/changes-overlay.js';
import { wireBackgroundTasks } from './background-tasks/background-tasks-sheet.js';
import { wireLinks } from './links/links-sheet.js';
import { wireChiefLane } from './chief-lane/chief-lane.js';
import { wireSnapshot } from './snapshot/snapshot-sheet.js';
import { markMirrorWindowEarly } from './terminal/terminal-mirror.js';
import { readStatus } from './shared/voice-gate.js';
import { loadXtermScripts } from './terminal/xterm-loader.js';
import { warmTimeFormat } from './shared/time-stamp.js';
import { openResumeLink, pendingResumeLink, wireResumeLink } from './shared/conversation-link.js';
import { fetchWebauthnStatus, wireWebauthn, writeTerminalToken } from './shell/webauthn.js';
import { renderSettingsHead } from './shell/home-head.js';
import { isWideLayout } from './shell/layout.js';
import { icon } from './_vendored/shell/icons/icons.js';
import { startPoll, viewChanged } from './_vendored/data/poll/poll.js';

// --------------------------------------------------------- settings panel
// No Edit mode: Add, Edit and Remove are always one tap away, so there is
// no edit-mode switch or persisted key. A device that still holds the
// stale key drops it here, once per boot.
try { localStorage.removeItem('launcher.editMode'); } catch (_) { /* storage blocked */ }

// Boot-autostart is its own dedicated endpoint, not a
// patchConfig() field — enabling/disabling it writes/removes a Startup-folder
// wrapper bat (a real filesystem side effect), so the click re-fetches
// /api/config for the actual on-disk state rather than optimistically
// flipping aria-checked.
async function toggleBootAutostart() {
  const next = els.bootAutostartToggle.getAttribute('aria-checked') !== 'true';
  try {
    await jsonApi('/api/settings/boot-autostart', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: next }),
    });
    await fetchConfig();
    toast(
      next ? 'App-launcher will start at log on.' : 'Boot autostart disabled.',
      'good'
    );
  } catch (exc) {
    apiFailToast('Boot autostart failed', exc);
  }
}

function wireSettings() {
  if (els.bootAutostartToggle) {
    els.bootAutostartToggle.addEventListener('click', toggleBootAutostart);
  }
  wireRemotePowerGuard(function () { return fetchConfig(); });
  wireLidKeepAwake(function () { return fetchConfig(); });
  // Every other Settings field saves as it changes: settings-sheets.js.
  wireSettingsSheets();
  wireScreenTime();
  wireActivityUsage();
}

// The Board repaints under a new setting only once its tab has loaded it.
function redrawBoard() {
  ifViewLoaded('board', function (v) { v.board.renderBoard(); });
}

// Telegram channel sessions: the switch saves at once like every other
// Settings switch, then both lists repaint under the new setting.
function wireChannelHide() {
  wireConfigSwitch(els.hideChannelSessionsToggle, 'hide_channel_sessions', {
    after: function () {
      renderSessions();
      redrawBoard();
    },
  });
}

// Start Telegram sessions automatically: saves at once; the server
// reads it when the webapp next starts, so nothing here repaints.
function wireChannelAutostart() {
  wireConfigSwitch(els.autostartChannelSessionsToggle, 'autostart_channel_sessions');
}

// --------------------------------------------------------- theme toggle
function wireTheme() {
  // The pre-paint boot script in index.html already stamped
  // html[data-theme] (localStorage override, prefers-color-scheme
  // fallback); the button just flips it. The sun/moon glyph swap is pure
  // CSS keyed on the attribute, so there is nothing to re-render here —
  // the terminal screen follows the app theme via
  // terminal.js's own data-theme observer, which restyles any open
  // terminal. Every page header carries one (the home-head toggle
  // slot); they all flip the same attribute.
  document.querySelectorAll('.theme-toggle-btn').forEach(function (btn) {
    btn.addEventListener('click', function () {
      const dark = document.documentElement.dataset.theme !== 'dark';
      document.documentElement.dataset.theme = dark ? 'dark' : 'light';
      localStorage.setItem('app-launcher.theme', dark ? 'dark' : 'light');
    });
  });
}

// --------------------------------------------------------- status readout
// Renders a sprite-icon span + a trailing text node — data (tunnel_url,
// etc.) always rides a text node, never innerHTML, even though it's
// locally-sourced.
async function fetchStatus() {
  try {
    const body = await readStatus();
    // Said twice: the Settings page is modal and covers the page's banner.
    [els.configError, els.settingsConfigError].forEach(function (banner) {
      banner.textContent = body.config_error || '';
      banner.hidden = !body.config_error;
    });
    // No TLS badge or tunnel URL render here: exposing the tunnel hostname
    // in the UI is needless, and not information the user needs day to
    // day. The reachability warning stays; it's actionable (fix by
    // switching to the Tailscale URL), not just informational.
    els.statusReadout.innerHTML = '';
    if (body.terminal && body.terminal.reachable === false) {
      const ic = document.createElement('span');
      ic.className = 'inline-icon';
      ic.innerHTML = icon('triangle-alert');
      els.statusReadout.appendChild(ic);
      els.statusReadout.appendChild(document.createTextNode(' terminal needs the Tailscale URL'));
    }
  } catch (_) {
    els.statusReadout.textContent = '';
  }
}

// --------------------------------------------------------- build identity
async function fetchVersion() {
  // Visible proof of which build the PWA is running. Catches stale-cache
  // confusion before it costs a debugging session. Uses jsonApi so the
  // bearer token is attached — /api/version is auth-gated like the rest.
  // A transient failure is retried on boot's backoff: one dropped
  // request used to leave the readout blank until a reload. No toast — it is
  // a readout; after the last attempt it stays blank.
  for (let attempt = 0; ; attempt++) {
    try {
      const body = await jsonApi('/api/version');
      const sha = body.git_sha || 'unknown';
      els.buildReadout.textContent = buildReadoutText(sha, body.built_at || '');
      // The Settings header carries the sha too, without the time.
      state.buildSha = sha;
      renderSettingsHead();
      return;
    } catch (exc) {
      els.buildReadout.textContent = '';
      if (exc instanceof AuthRequiredError || attempt >= BOOT_RETRY_MS.length) return;
      console.warn('boot: /api/version failed, retrying', exc);
      await new Promise(function (resolve) {
        setTimeout(resolve, BOOT_RETRY_MS[attempt]);
      });
    }
  }
}

// --------------------------------------------------------- boot
// A transient /api/config failure (a dropped connection on the phone, or a
// loopback socket error on a loaded box) used to end boot() for good:
// no session list, and none of the polls armed at the end of boot(), so the
// app stayed empty until a manual reload. Non-auth failures are
// retried on this backoff before the toast. A 401 is not retried: it has
// already raised the sign-in sheet, whose success handler calls boot() again.
// fetchVersion() above retries on the same backoff.
const BOOT_RETRY_MS = [500, 1000, 2000, 4000];

async function fetchConfigForBoot() {
  for (let attempt = 0; ; attempt++) {
    try {
      await fetchConfig();
      return true;
    } catch (exc) {
      if (exc instanceof AuthRequiredError) return false;
      if (attempt >= BOOT_RETRY_MS.length) {
        apiFailToast('Boot failed', exc);
        return false;
      }
      console.warn('boot: /api/config failed, retrying', exc);
      await new Promise(function (resolve) {
        setTimeout(resolve, BOOT_RETRY_MS[attempt]);
      });
    }
  }
}

// The Screen view's pop-out window opens on ?screen=1. Read once, at
// the first boot: a login in between re-runs boot() after the param is gone.
let screenWindow = null;

// Each boot fetch past the config fills one panel — none is load-bearing for
// the rest of the app, so a single failure must not abort boot() and take the
// deep-link branch down with it: the PC mirror window's title marker +
// terminal connect depend on reaching it.
function safe(fn) {
  return fn().catch(function (exc) {
    console.warn('boot: non-critical fetch failed', exc);
  });
}

// The session list never waits on the config round trip: it draws what this
// device last saw at once, and its live read goes out beside the config's.
// It renders safely before the config lands (hidden channels stay hidden
// until it says otherwise). A reload on the Board or Jobs tab imports that
// view and reads its data here too (lazy-views.js), or it would wait for its
// first poll; the Board paints its last-known lanes as soon as it loads.
function startListReads() {
  paintLastKnownSessions();
  return {
    sessions: fetchSessions(),
    view: safe(function () { return openView(state.tab); }),
  };
}

// Once the config is in: redraw under the real hidden-channels setting, read
// again a first session list that failed (not on the next poll), and fetch
// the project list after the agents its rows draw icons from. The agents read
// stays behind the config: it draws the agent switches and the favourite
// picker from it.
function listsAfterConfig(early) {
  redrawSessions();
  redrawBoard();
  redrawModelPicker();
  const sessions = early.sessions.then(function (ok) {
    return ok ? null : safe(fetchSessions);
  });
  return safe(fetchAgents).then(function () {
    // Session rows carry agent icons too, drawn from the fallback until now.
    redrawSessions();
    return Promise.all([safe(fetchApps), sessions]);
  }).then(function () {
    // A Board opened before the project list landed drew its issue actions
    // without it (they key on the registered projects). git-status used to
    // redraw it by coming last in the serial chain; now nothing else would.
    if (state.tab === 'board') redrawBoard();
  });
}

// Life OS is read at boot only when it is on screen or a ?convo=<skill>/<file>
// link needs it: otherwise its tab and Settings read it when they open.
// The link (a copied Life OS conversation) reopens that capture in the viewer, over the Life OS tab, as soon as the skills land, never
// behind the rest of boot: the git-status fan-out alone took 1–7 s on an
// idle box, which is what timed the link out. Switching tab first lets the
// tab's read and this one share a single request.
function bootLifeOs(convo) {
  const cut = convo ? convo.indexOf('/') : -1;
  if (cut > 0) setTab('lifeos');
  else if (state.tab !== 'lifeos') return Promise.resolve();
  return safe(fetchSkills).then(function () {
    if (cut <= 0) return;
    openConvoByLink(convo.slice(0, cut), convo.slice(cut + 1)).catch(function (exc) {
      console.warn('boot: conversation link failed', exc);
    });
  });
}

async function boot() {
  if (screenWindow === null) screenWindow = consumeUrlParam('screen') !== null;
  consumePushMarker();
  const { mirrorSid, sharedSessionSid } = consumeSessionParams();
  // /?page=coding lands on the Coding page, unless a session link names a session.
  if (!screenWindow && !mirrorSid && !sharedSessionSid && flowPageAsked()) openFlowPage();
  const early = screenWindow ? null : startListReads();

  if (!(await fetchConfigForBoot())) return;

  // The pop-out is the viewer alone: it needs the passkey gate's state
  // (reachability + whether a passkey is set up) and nothing else, so none of
  // the panel fetches or polls below start in it.
  if (screenWindow) {
    await Promise.all([safe(fetchStatus), safe(fetchWebauthnStatus)]);
    openScreenWindow();
    return;
  }

  // A PC mirror (?terminal=) or human-shared link (?session=) drops straight
  // into the same session; only the former set state.isMirrorWindow above.
  // ?board=<sid> lands a Slack ping on that session's Board
  // card, drawer open — mutually exclusive with the session links by
  // construction (each link carries one param).
  const deepLinkSid = mirrorSid || sharedSessionSid;
  // #resume/<conversation-id> (another fleet app's link to a conversation)
  // yields to a session link, which names its session outright.
  const resumeLink = deepLinkSid ? null : pendingResumeLink();
  const boardSid = deepLinkSid ? null : consumeUrlParam('board');
  const convo = deepLinkSid ? null : consumeUrlParam('convo');

  // Every panel fetch starts at once: awaited one by one they cost
  // the phone ~13 serial round trips over the tunnel before the git flags
  // (last in line) painted. Only real reads are chained. The session and
  // project lists render agent icons from state.agents, and fetchAgents
  // re-renders neither, so both wait for it.
  const lists = listsAfterConfig(early);
  const skills = bootLifeOs(boardSid ? null : convo);
  // The terminal deep link reads both: reachability and the passkey gate.
  const status = safe(fetchStatus);
  const webauthn = safe(fetchWebauthnStatus);
  // Git flags fill without a tap: one fetch at boot when Coding (the one
  // tab that draws them) is on screen, else on its first open
  // (wireGitOnOpen), then the slow poll below keeps them current while it is.
  const git = state.tab !== 'claude' ? Promise.resolve()
    : safe(function () { return refreshGitStatus({ quiet: true }); });
  const usage = Promise.all([safe(fetchRateLimits), safe(fetchContextFilter)]);
  const listeners = safe(fetchListeners);
  const running = safe(fetchRunningApps);
  const load = safe(fetchSystemLoad);
  // The readout's restart sheet reads /api/restart once; no targets, no button.
  // The startup toast and the auto-update row read the server's once-per-start check.
  const others = [
    safe(fetchVersion),
    safe(function () { return wireBuildRestart(els.buildReadout); }),
    safe(wireStartupUpdate),
    safe(function () { return wireAutoUpdate(els.autoUpdateRow); }),
    safe(function () { return wireSecurity(els.securityPasswordRow); }),
  ];
  // The Board card link fetches the Board itself, so it needs none of these.
  if (boardSid) {
    loadView('board').then(function (v) { return v.board.openBoardCard(boardSid); })
      .catch(function () {});
  }

  armPolls({ lists, usage, listeners, running, webauthn, load, git });

  // The resume link needs only the passkey gate's state, never the lists: its
  // one resolve call carries the session row, so it opens ahead of them.
  const resumed = resumeLink
    ? Promise.all([status, webauthn]).then(function () { return openResumeLink(resumeLink); })
    : Promise.resolve();

  if (deepLinkSid) {
    await Promise.all([lists, status, webauthn]);
    const found = state.sessions.find(function (s) {
      return s.session_id === deepLinkSid;
    });
    openTerminal(found || { session_id: deepLinkSid, name: deepLinkSid });
    forgetSessionOrigin();
  }
  // safe() never rejects, so neither does this: boot() resolves once every
  // boot fetch has settled.
  await Promise.all([lists, skills, status, webauthn, git, usage, listeners, running, load,
    resumed, early.view].concat(others));
  perfTiming.bootDone();
  warmSessionOpen();
}

// Once boot has settled, pay in idle time for what opening a session would
// otherwise pay for on the tap: the chat's time formatter and the terminal
// scripts (~95 KB gzipped, ~200 ms on a phone link, plus their parse). A terminal
// this origin cannot reach never opens, so it gets no stack. A failed load is
// left for the terminal open to retry.
function warmSessionOpen() {
  const unreachable = !!(state.status && state.status.terminal &&
    state.status.terminal.reachable === false);
  const run = function () {
    warmTimeFormat();
    if (!unreachable) loadXtermScripts().catch(function () {});
  };
  if (window.requestIdleCallback) window.requestIdleCallback(run, { timeout: 5000 });
  else window.setTimeout(run, 1000);
}

// A tapped notification opened this page (push-sw.js): strip its marker at once,
// so a reload cannot count it again, and load the counter only then.
function consumePushMarker() {
  if (consumeUrlParam('from') !== 'push') return;
  const kind = consumeUrlParam('kind');
  import('./push/push-open.js')
    .then(function (m) { m.trackPushOpen(kind); })
    .catch(function (exc) { console.warn('push open not counted', exc); });
}

// Cache the URL's tokens and read its session links: ?terminal=<sid> (the
// launcher-spawned PC mirror) and ?session=<sid> (a shared link).
function consumeSessionParams() {
  const fromUrl = consumeUrlParam('token');
  if (fromUrl) writeToken(fromUrl);
  // A launcher-spawned PC mirror window on the ts.net URL carries a
  // server-minted passkey terminal token — cache it like a
  // ceremony-minted one. TTL mirrors the server's 12 h _TERMINAL_TOKEN_TTL.
  const ttFromUrl = consumeUrlParam('tt');
  if (ttFromUrl) writeTerminalToken(ttFromUrl, 12 * 3600);
  const mirrorSid = consumeUrlParam('terminal');
  const sharedSessionSid = consumeUrlParam('session');
  // Only the launcher-spawned PC mirror window uses ?terminal=<sid>.
  // Human-copyable links use ?session=<sid>, so opening one on a phone does
  // not claim mirror ownership or surrender the phone's PTY-size authority.
  // Recording only the former here is what lets terminal.js tell a real
  // mirror apart from an ordinary browser.
  state.isMirrorWindow = !!mirrorSid;
  // Mark the window closable before the first network call: a mirror whose
  // /api/config 401s returns from boot() and never reaches announceMirrorWindow
  // ?session= links stay unmarked.
  if (mirrorSid) markMirrorWindowEarly(mirrorSid);
  return { mirrorSid, sharedSessionSid };
}

// Each poll arms once its own first fetch has settled, so it never
// overlaps it, and never waits on a slower, unrelated one: a git scan
// still running must not hold back the Jobs poll. A second boot (a sign-in
// after a 401) arms nothing more: the polls already running carry on.
let pollsArmed = false;
function armPolls(first) {
  if (pollsArmed) return;
  pollsArmed = true;
  document.addEventListener('launcher:tab', viewChanged);
  first.lists.then(function () {
    startPoll(function () { return fetchApps(); }, TUNNEL_POLL_MS,
      { inView: function () { return state.tab === 'claude' || state.tab === 'apps'; } });
    startPoll(function () {
      // Pause the session poll while the session overlay is open (either
      // mode) — it would re-render the list under the overlay for no
      // reason. The open view reads its own row (session-overlay.js).
      // Not on the wide layout: the view docks beside the list
      // so the list is on screen and must keep updating — a session
      // that ends there would otherwise keep its card until a reload.
      // Nor while the open session still lacks its provider link.
      if (!state.sessionView || isWideLayout() || openSessionAwaitsLink()) {
        return fetchSessions();
      }
    }, SESSIONS_POLL_MS);
    // The Gates card sits under Sessions and reads at its pace.
    const onCode = function () { return state.tab === 'claude'; };
    if (onCode()) fetchGates();
    startPoll(fetchGates, SESSIONS_POLL_MS, { inView: onCode });
    if (onCode()) fetchNextStart();
    startPoll(fetchNextStart, NEXT_START_POLL_MS, { inView: onCode });
  });
  first.usage.then(function () {
    // Context filter rides the same cadence as the usage meter: no
    // dedicated poll for one more lightweight GET.
    startPoll(function () {
      return Promise.all([fetchRateLimits(), fetchContextFilter()]);
    }, SESSIONS_POLL_MS,
    // Shown by Code's Usage card and the Settings row.
    { inView: function () { return state.tab === 'claude' || state.tab === 'settings'; } });
  });
  first.listeners.then(function () {
    startPoll(function () { return fetchListeners(); }, LISTENERS_POLL_MS);
  });
  first.running.then(function () {
    // fetchRunningApps() self-gates: it no-ops unless the Apps tab is up.
    startPoll(function () { return fetchRunningApps(); }, RUNNING_APPS_POLL_MS);
  });
  first.webauthn.then(function () {
    startPoll(function () { return fetchWebauthnStatus(); }, WEBAUTHN_POLL_MS);
  });
  first.load.then(function () {
    // Every tab's header shows it.
    startPoll(function () { return fetchSystemLoad(); }, SYSTEM_LOAD_POLL_MS);
  });
  first.git.then(function () {
    startPoll(function () {
      // Always-on git flags: refresh only while the tab that shows
      // them (Code; the Board's Backlog doesn't draw them) is up.
      if (state.tab !== 'claude') return;
      return refreshGitStatus({ quiet: true });
    }, GIT_STATUS_POLL_MS);
  });
  // Both self-gate to their tab, and poll nothing until it first opened.
  startPoll(function () {
    return ifViewLoaded('jobs', function (v) { return v.jobs.fetchJobs(); });
  }, JOBS_POLL_MS);
  startPoll(function () {
    return ifViewLoaded('board', function (v) { return v.board.fetchBoard(); });
  }, BOARD_POLL_MS);
}

// The first open of Coding reads git status when boot did not, and so does a
// return to it once the answer is a whole poll old, rather than leave the
// flags blank or old until the slow poll's next tick.
function wireGitOnOpen() {
  document.addEventListener('launcher:tab', function (ev) {
    if (ev.detail && ev.detail.tab === 'claude' &&
        (!state.gitStatus || Date.now() - state.gitStatusAt >= GIT_STATUS_POLL_MS)) {
      refreshGitStatus({ quiet: true });
    }
  });
}

// --------------------------------------------------------- wire + go
setSignInHandler(boot);
wireUsageLog();
const perfTiming = initPerfTiming({ headers: function () { return authHeaders(); } });
wireTabs();
wireGitOnOpen();
wireClaudeOptions();
wireChannelHide();
wireChannelAutostart();
wireTelegramBots({ refresh: fetchChannels, showSheets: showPath });
wireChannelSessions();
wireSessions();
wireUsageMeter();
wireProgressSheet();
wireUsageMenu();
wireSystemLoad();
wireApps();
wireLifeOs();
wireLazyViews();
wireImageLightbox();
wireHtmlViewer();
wireFolderView();
wireScreenView();
wireTerminal();
wireResumeLink();
wireChatPane();
wireQuoteCopy();
wireChanges();
wireBackgroundTasks();
wireLinks();
wireChiefLane();
wireSnapshot();
wireWebauthn();
wireSettings();
wireTokens();
wireTunnels();
wireVoiceConnector();
wireFleetScope();
wireInspiration();
wireDocuments();
wireDataStructure();
wireDiagnostics();
wireWebPush();
wireLifeOsCalendar();
wireTheme();
// Settings → Text size: same localStorage prefix as the theme,
// which the pre-paint boot script reads.
if (document.getElementById('textSizeControl')) {
  bindTextSize(document.getElementById('textSizeControl'), 'app-launcher');
}

initBuildWatch();
boot();
