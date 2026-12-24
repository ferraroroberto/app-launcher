/* Five-tab switcher: Board | Code | Life | Apps | Jobs (six
 * exceeded the five a bottom bar holds, forcing 11px labels). Settings is
 * no tab: every page header's gear opens it as a full page over the current
 * tab, and closing it returns there.
 *
 * Wraps the vendored _vendored/shell/nav/nav-tabs.js — that file owns
 * tab/pane discovery, ARIA + roving tabindex, the scroll reset on a tab
 * switch, and the visualViewport pin (browser-tab toolbar only; never a
 * measured translate in the installed app). This module only keeps
 * state.tab in sync (apps.js/board.js/jobs.js self-gate their polling on it)
 * and re-exports setTab for board.js's chained-job / ?board= deep-link calls.
 *
 * The Coding tab's element ids keep the historical `claude` prefix
 * (tabClaude / paneClaude / state.tab='claude') — only the visible
 * label changed. Jobs, Board and Settings were added later. */

import { state } from './state.js';
import { refreshRemoteVoiceNote } from './voice/voice-remote.js';
import { revealSettingsField } from './settings/settings-sheets.js';
import { initNavTabs } from './_vendored/shell/nav/nav-tabs.js';

let nav = null;

// Every switch, Settings included, as a `launcher:tab` event: the
// wide layout's docked session view closes when the Code tab is left, and
// listening beats session-overlay.js and this file importing each other.
function announceTab(tab) {
  document.dispatchEvent(new CustomEvent('launcher:tab', { detail: { tab: tab } }));
}

export function setTab(tab) {
  if (nav) nav.setTab(tab);
}

// A count badge on a tab (the vendored nav's setBadge): 0 removes it, and `noun` is spoken in the tab's
// accessible name ("Board, 2 waiting").
export function setTabBadge(tab, count, noun) {
  if (nav) nav.setBadge(tab, count, noun);
}

// The Settings page is a modal <dialog>, and its top layer covers everything
// outside it: the page's one toast rides inside while the page is open.
function moveToast(into) {
  const toast = document.getElementById('toast');
  if (toast && toast.parentElement !== into) into.appendChild(toast);
}

// Show the Settings page over the current tab. The tab underneath keeps its
// pane and its nav selection; state.tab says 'settings' so its polls pause.
export function openSettings() {
  const settings = document.getElementById('paneSettings');
  if (!settings) return;
  if (!settings.open) {
    settings.showModal();
    settings.scrollTop = 0;
    moveToast(settings);
  }
  state.tab = 'settings';
  announceTab('settings');
  refreshRemoteVoiceNote();
}

// The Coding page is a full page that is no tab: the nav stays, with nothing
// selected, and any tab leaves it. Its address is /?page=coding, kept in the
// bar while it is up so a reload or a shared link lands on it.
const FLOW_PARAM = 'coding';

export function flowPageAsked() {
  return new URLSearchParams(window.location.search).get('page') === FLOW_PARAM;
}

function markFlowUrl(on) {
  const url = new URL(window.location.href);
  if (on) url.searchParams.set('page', FLOW_PARAM);
  else url.searchParams.delete('page');
  window.history.replaceState({}, '', url.pathname + url.search + url.hash);
}

function flowPane() { return document.getElementById('paneFlow'); }

export function openFlowPage() {
  nav.setTab(null);
  document.querySelectorAll('.tabs .tab').forEach(function (tab) {
    document.getElementById(tab.getAttribute('aria-controls')).hidden = true;
  });
  flowPane().hidden = false;
  window.scrollTo(0, 0);
  markFlowUrl(true);
  state.tab = 'flow';
  announceTab('flow');
}

function leaveFlowPage() {
  if (flowPane().hidden) return;
  flowPane().hidden = true;
  markFlowUrl(false);
}

// The close button or Escape: back to the tab underneath. A tab switch that
// closed the page has already announced its own tab.
function onSettingsClosed(settings) {
  moveToast(document.body);
  if (settings.open || state.tab !== 'settings' || !nav) return;
  state.tab = nav.getTab() || 'flow';
  announceTab(state.tab);
}

// Settings, opened at one field or sheet: an empty
// state whose fix is a Settings folder ("No projects found", "No life-os
// skills") lands on it, inside the sheet that holds it; the Board's chief
// gear opens the Chief sheet by its id.
export function openSettingsAt(fieldId) {
  openSettings();
  revealSettingsField(document.getElementById(fieldId));
}

export function wireTabs() {
  nav = initNavTabs({
    // Board leads the visual workflow, but Coding remains the first-launch
    // default (nothing stored yet). Without this explicit default the
    // vendored controller selects the first DOM tab, coupling presentation
    // order to startup behavior.
    defaultTab: 'claude',
    // The chosen tab survives a reload and a PWA relaunch (design.md).
    // The vendored controller wraps every storage access in try/catch and
    // ignores an unknown stored name, so blocked storage means the default
    // above. Settings is no tab and never writes it (openSettings bypasses
    // the controller), so a reload from Settings reopens the last real tab.
    storageKey: 'app-launcher.tab',
    onChange: function (tab) {
      state.tab = tab;
      leaveFlowPage();
      const settings = document.getElementById('paneSettings');
      if (settings && settings.open) settings.close();
      announceTab(tab);
    },
  });
  document.querySelectorAll('.settings-open-btn').forEach(function (btn) {
    btn.addEventListener('click', openSettings);
  });
  const page = document.getElementById('paneSettings');
  if (!page) return;
  page.addEventListener('close', function () { onSettingsClosed(page); });
  page.querySelector('.settings-page-close').addEventListener('click', function () { page.close(); });
}
