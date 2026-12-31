/* Coding tab: project tiles, per-agent launch buttons, favorites, the
 * agent-visibility toggles, the launch toolbar, and the git-status
 * annotation (row meta, the card's uncommitted count and "checked" footer).
 *
 * Split out of apps.js, following the same shape jobs.js →
 * jobs-row/jobs-dialog/jobs-agenda and board.js → board-dispatch already
 * set. The import cycle back to apps.js is deliberate and matches those
 * siblings: apps.js owns the shared list orchestration (renderApps,
 * launchApp, fetchApps) that both tab surfaces drive.
 */

import { els, state, GIT_STATUS_REREAD_MS, GIT_STATUS_STALE_S } from '../state.js';
import { apiFailToast, jsonApi, logPollFailure, toast } from '../api.js';
import { agoFromMinutes } from '../shared/format.js';
import { chip } from '../widgets/glance.js';
import { mountLaunchToolbar } from '../sessions/launch-toolbar.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { ACTION_ROW_MENU, actionRow } from '../widgets/action-rows.js';
import { listFilter } from '../widgets/list-filter.js';
import { openChanges } from '../changes/changes-overlay.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { runBusy } from '../_vendored/controls/button/busy.js';
import { setSwitch, switchEl } from '../_vendored/controls/switch/switch.js';
import { patchConfig } from '../settings/claude-options.js';
import { fetchApps, launchApp, renderApps } from './apps.js';
import { openSettingsAt } from '../tabs.js';
import { canPull, fetchAll, pullProject, syncAll, wireGitSync } from './git-sync.js';
import { offerReload } from '../shell/stale-chunk.js';

// ------------------------------------------- Coding row button visibility
// The row strip grew to one button per registered agent plus GitHub plus the
// star (six agents made it crowded on the phone). The user hides
// the ones they don't use from the options card. Persisted server-side as
// `coding_hidden_agents` — a *hidden* list, so a newly registered agent shows
// up by default and needs no config migration.
//
// `github` and `vscode` are pseudo-agent ids: neither button spawns a coding
// agent, but both are hideable the same way, without inventing a second
// config key per button. `vscode` names the whole ⋯ project menu
// (VS Code · Show diff · Open folder) — the key is kept so an existing
// hidden list keeps working, the label says what it hides now.
const GITHUB_BUTTON_ID = 'github';
const GITHUB_BUTTON_LABEL = 'GitHub issues';
const VSCODE_BUTTON_ID = 'vscode';
const VSCODE_BUTTON_LABEL = 'Visual Studio Code';

// The favourite agent — the one whose launch button stays on the row
// Roberto picks it explicitly in the options card; it is never
// derived from usage, because a button that moves on its own is worse than
// one in the wrong place. `coding_favorite_agent` is validated server-side
// against the registry, so an id that reaches here always names a real
// agent; the `|| 'claude'` is only for the window before the first
// /api/config lands.
function favoriteAgentId() {
  const cfg = state.config || {};
  return String(cfg.coding_favorite_agent || 'claude');
}

// The agent a row tap launches: the favourite, unless the picked launch model
// belongs to another installed agent, which then runs it. Only a favourite
// that takes a per-launch model follows the pick; Copilot, Grok and Pi would
// otherwise be swapped out by a Claude pick they never asked for. A pick no
// installed agent runs stays with the favourite, so the server refuses it.
function rowLaunchAgentId(favorite, agents) {
  const catalog = (state.config && state.config.model_catalog) || {};
  if (!catalog[favorite.id]) return favorite.id;
  const choice = document.getElementById('codingModelCombo');
  const provider = String((choice && choice.dataset.value) || '').split(':')[0];
  if (!provider || provider === favorite.id) return favorite.id;
  const owner = agents.find(function (x) { return x.id === provider; });
  return owner && owner.available && catalog[owner.id] ? owner.id : favorite.id;
}

// The Projects card's launch toolbar: model, Detached, Resume. The
// shared component Life › Skills mounts too. Mounted at
// load so claude-options.js wires its model combo by id and launchApp
// (apps.js) reads the switches through it. The ids are the hooks the
// launch and e2e code have always used.
export const codingLaunch = mountLaunchToolbar(document.getElementById('codingLaunchToolbar'), {
  ids: {
    combo: 'codingModelCombo', trigger: 'codingModelBtn', menu: 'codingModelMenu',
    detached: 'claudeDetached', resume: 'claudeResume',
  },
  model: {
    value: 'claude:opus', label: 'Claude · Opus',
    title: 'Model for the next Coding-agent launch',
    menuLabel: 'Coding launch model',
  },
  detachedTitle: 'Launch detached: a console window on the PC, listed and killable here but no phone terminal',
  resumeTitle: 'Resume: reopen the agent\u2019s own session picker, in a phone terminal, or in the detached console when Detached is also on',
  // Sync all and the git refresh ride the model row, pinned right.
  trailing: document.getElementById('gitToolbarActions'),
});
document.getElementById('codingModelMenu').dataset.surface = 'code.model-menu';

// The ⋯ menu shared by every Coding row; drops below the row and survives
// the ~4 s apps re-render.
const projectMenu = createRowMenu({ className: 'project-menu', placement: ACTION_ROW_MENU });
// The Projects list's name filter, re-applied after every render.
const projectsFilter = listFilter({
  input: els.claudeFilterInput,
  list: els.claudeList,
  empty: els.claudeFilterEmpty,
  storageKey: 'app-launcher.filter.projects',
});

function hiddenButtons() {
  const cfg = state.config || {};
  return new Set((cfg.coding_hidden_agents || []).map(String));
}

// The list to *write*, read off the rendered switches rather than
// `state.config`. Tapping two switches in quick succession would otherwise
// compose the second patch from a config the first patch hasn't refreshed
// yet — a read-modify-write race that silently resurrects the button the
// first tap just hid (caught on the WebKit projection, where the slower
// round-trip loses every time; Chromium only won it by luck).
function hiddenFromSwitches() {
  const host = els.agentVisibility;
  if (!host) return [];
  return Array.prototype.filter
    .call(
      host.querySelectorAll('[data-visibility-toggle]'),
      function (sw) { return sw.getAttribute('aria-checked') !== 'true'; }
    )
    .map(function (sw) { return sw.dataset.visibilityToggle; });
}

// Writes are chained so two quick taps can't land out of order — each patch
// sends the whole list, so a late-arriving earlier write would otherwise
// clobber the newer one.
let visibilityWrite = Promise.resolve();

// The toggle list is *generated* from the live agent registry, never
// hand-written per agent: adding an agent to src/agents.py puts it in this
// list with no further code change (the whole point of the generated list).
export function renderAgentVisibility() {
  const host = els.agentVisibility;
  if (!host) return;
  const hidden = hiddenButtons();
  host.innerHTML = '';
  const rows = (state.agents || []).map(function (agent) {
    return { id: agent.id, label: agent.label };
  });
  // Same order as the ⋯ menu itself, so the toggle list reads as a map of
  // the rows it controls. The `vscode` pseudo-id is deliberately absent
  // it used to hide the whole ⋯ menu, but that menu is now the
  // only route to every non-favourite launch, so hiding it would strand
  // them. An existing stored `vscode` value is left alone and simply has
  // no effect — see the read in renderCodingList.
  rows.push({ id: GITHUB_BUTTON_ID, label: GITHUB_BUTTON_LABEL });

  rows.forEach(function (row) {
    const wrap = document.createElement('span');
    wrap.className = 'switch-row';
    const name = document.createElement('span');
    name.textContent = row.label;
    wrap.appendChild(name);
    const sw = switchEl(!hidden.has(row.id), {
      label: 'Offer ' + row.label + ' in a project row’s menu',
      onToggle: function (next) {
        // Optimistic flip, then persist the whole list. The payload is
        // composed from the switches (including this flip), not from
        // state.config, and writes are serialized — see hiddenFromSwitches.
        //
        // renderApps() always repaints the (unrelated) coding tiles so their
        // per-row agent buttons pick up the new hidden set. But
        // renderAgentVisibility() — which tears down and rebuilds *these*
        // switch elements — only runs to self-correct a *failed* save
        // (patchConfig didn't round-trip through GET /api/config, so
        // state.config is still the pre-flip truth). On success the
        // optimistic flip is already the truth: rebuilding here too raced a
        // fast second tap against the teardown and dropped its click on a
        // detached element.
        setSwitch(sw, next);
        const wanted = hiddenFromSwitches();
        visibilityWrite = visibilityWrite.then(function () {
          return patchConfig({ coding_hidden_agents: wanted }).then(
            function (ok) {
              renderApps();
              if (!ok) renderAgentVisibility();
            }
          );
        });
      },
    });
    sw.dataset.visibilityToggle = row.id;
    wrap.appendChild(sw);
    host.appendChild(wrap);
  });
}

// The favourite-agent picker, generated from the same live registry the
// visibility switches are: adding an
// agent to src/agents.py puts it in this list with no further code change.
//
// The write joins `visibilityWrite` rather than starting its own chain.
// Both settings live in one config object, and each patch is composed from
// the DOM rather than from `state.config` — so serializing them together is
// what stops a favourite change landing between a hidden-list patch and its
// GET round-trip and silently reinstating the button that patch just hid.
export function renderFavoriteAgent() {
  const sel = els.codingFavoriteAgent;
  if (!sel) return;
  const current = favoriteAgentId();
  const agents = state.agents || [];
  // Rebuild only when the registry itself changed — the select is a live
  // control, and tearing it down under an open native picker on the phone
  // would drop the tap, the same failure mode the switches avoid.
  const wanted = agents.map(function (a) { return a.id; }).join(',');
  if (sel.dataset.agentSet !== wanted) {
    sel.innerHTML = '';
    agents.forEach(function (agent) {
      const opt = document.createElement('option');
      opt.value = agent.id;
      opt.textContent = agent.label;
      sel.appendChild(opt);
    });
    sel.dataset.agentSet = wanted;
  }
  // An id with no matching option (registry still loading, or an agent
  // dropped) would leave the select showing the first entry while the rows
  // render something else — show nothing rather than lie about it.
  sel.value = current;
}

export function wireFavoriteAgent() {
  const sel = els.codingFavoriteAgent;
  if (!sel) return;
  sel.addEventListener('change', function () {
    const wanted = sel.value;
    visibilityWrite = visibilityWrite.then(function () {
      return patchConfig({ coding_favorite_agent: wanted }).then(
        function (ok) {
          // renderApps() repaints every row so the button moves and the ⋯
          // menu gains the old favourite, with no reload. On a failed save
          // the select is re-synced from server truth, the same
          // self-correct-only rule the visibility switches follow.
          renderApps();
          if (!ok) renderFavoriteAgent();
        }
      );
    });
  });
}

// ------------------------------------------------------ Coding tab tiles
// A Coding tile shows the bare on-disk folder name plus exactly three
// controls: the favourite agent's launch button, the ⋯ project
// menu, and the favorite star. The row used to carry one button per
// registered agent plus GitHub plus ⋯ plus the star — nine controls, which
// wrapped to a second line on the phone and paid permanent rail width for
// five buttons that get tapped about once a month each. Everything that
// left the row is a row in the ⋯ menu, so nothing became unreachable; it
// just moved one tap deeper, which is where a monthly action belongs.
// An agent's button is disabled with a hover hint when its CLI isn't
// installed. Coding rows are disk-scanned, so they carry no rename/remove
// controls.
// One agent's launch button for a project row. Extracted when the row
// dropped to a single agent button so the row and the ⋯ menu's
// launch rows derive their label, their disabled state and their hint from
// exactly one place.
export function renderCodingList(host, items) {
  const rows = document.createDocumentFragment();
  // Favorites pinned to the top. `items` arrives alphabetical
  // from the scanner, so a stable partition keeps both groups A–Z. The
  // "Favorites" header toggle (state.codingFavFilter) narrows the list to
  // just the starred ones.
  const favs = items.filter(function (a) { return a.is_favorite; });
  const rest = items.filter(function (a) { return !a.is_favorite; });
  const ordered = state.codingFavFilter ? favs : favs.concat(rest);
  syncFavFilterBtn();
  renderGitSummary(items);

  if (state.codingFavFilter && favs.length === 0) {
    const note = document.createElement('li');
    note.className = 'coding-fav-empty muted small';
    note.innerHTML = 'No favorites yet — tap a project’s ' + icon('star') + ' to star it.';
    host.replaceChildren(note);
    projectMenu.close();
    projectsFilter.apply();
    return;
  }

  // Agents the user hid in the options card —
  // that governs the ⋯ menu's launch rows. Re-derived on every render (like
  // syncFavFilterBtn) so the ~4 s poll can't resurrect a hidden entry.
  const hidden = hiddenButtons();
  const favoriteId = favoriteAgentId();
  const agents = state.agents || [];
  const favorite = agents.find(function (x) { return x.id === favoriteId; });

  ordered.forEach(function (a) {
    const gs = state.gitStatus && state.gitStatus[a.id];
    const git = gitFlags(gs);
    // The row itself launches the favourite agent (the action-row
    // contract: tapping the row is its primary action). It is the row's one
    // launch affordance, so the hidden list never removes it.
    const row = actionRow({
      id: a.id,
      className: 'coding-item',
      title: a.name,
      userTitle: true,
      meta: git.meta,
      // A long branch name ellipsizes; a second line would grow the row.
      metaSplit: true,
      chips: git.chips,
      label: favorite ? 'Launch ' + favorite.label + ' in ' + a.name : a.name,
      disabled: !favorite || !favorite.available,
      hint: favorite ? favorite.label + ' is not installed' : 'No launch agent',
      onMain: function () { launchApp(a, rowLaunchAgentId(favorite, agents)); },
      favorite: { on: a.is_favorite, onToggle: function () { toggleFavorite(a); } },
      kebabClass: 'project-menu-anchor',
      kebabLabel: 'Project actions',
    });
    if (favorite) row.main.dataset.agent = favorite.id;
    // The cut line keeps its whole text on its title, as a cut name does.
    const line = row.meta && row.meta.querySelector('.action-row-meta-text');
    if (line && git.meta) line.title = git.meta;
    // The row's git state as a hook (no colour: the meta line
    // and the chip say it).
    if (git.flag) row.li.dataset.git = git.flag;
    // Stored `vscode` hide values from the old per-button key land on this; inert now.
    row.kebab.dataset.agent = VSCODE_BUTTON_ID;

    projectMenu.attach(a.id, row.kebab, projectMenuItems(a, gs, agents, favoriteId, hidden)).dataset.surface = 'code.project-menu';
    rows.appendChild(row.li);
  });
  host.replaceChildren(rows);
  // An open menu whose row is gone drops its state; a reopened one keeps it.
  projectMenu.endRender();
  projectsFilter.apply();
}

// The project row's ⋯ menu items (its kebab), in menu order.
function projectMenuItems(a, gs, agents, favoriteId, hidden) {
  // ⋯ project menu — everything a project row
  // offers besides the favourite launch and the star:
  //   · Launch <agent> — one row per visible non-favourite agent.
  //   · GitHub issues — the repo's open-issues list (sorted by last
  //     updated, excluding audit-meta ledger issues) in a new tab.
  //     Greyed with a hint when the project has no GitHub remote.
  //   · Open in VS Code — the project's sibling `.code-workspace`,
  //     created server-side first if missing. Greyed when the `code` CLI
  //     isn't on PATH.
  //   · Show diff — the read-only working-tree viewer (changes-
  //     overlay.js). Hidden once git-status says the folder isn't a repo.
  //     This is the only route in from the row: the coloured
  //     name can't be its own tap target inside the row's launch button.
  //   · Open folder — the project directory in Explorer on the PC.
  // Declared in the item list rather than appended conditionally:
  // the row menu detaches a hidden row instead of marking it [hidden], so a
  // count of the menu's buttons only ever sees what is actually offered.
  const menuItems = agents
    .filter(function (agent) { return agent.id !== favoriteId; })
    .map(function (agent) {
      return {
        dataset: { item: 'project-launch-btn', agent: agent.id },
        brand: 'b-' + agent.id,
        label: agent.label,
        ariaLabel: agent.available
          ? 'Launch ' + agent.label
          : agent.label + ' is not installed',
        hidden: hidden.has(agent.id),
        disabled: !agent.available,
        hint: agent.label + ' is not installed',
        onTap: function () { launchApp(a, agent.id); },
      };
    });
  menuItems.push({
    dataset: { item: 'project-github-btn' },
    brand: 'b-github',
    label: GITHUB_BUTTON_LABEL,
    ariaLabel: a.repo_url ? 'Open GitHub issues' : 'No GitHub remote',
    hidden: hidden.has(GITHUB_BUTTON_ID),
    disabled: !a.repo_url,
    hint: 'No GitHub remote',
    onTap: function () {
      const issuesUrl = a.repo_url +
        '/issues?q=is%3Aissue%20state%3Aopen%20sort%3Aupdated-desc%20-label%3Aaudit-meta';
      window.open(issuesUrl, '_blank', 'noopener,noreferrer');
    },
  });
  return menuItems.concat([
    {
      dataset: { item: 'project-vscode-btn' },
      brand: 'b-vscode',
      label: 'Open in VS Code', ariaLabel: 'Open in ' + VSCODE_BUTTON_LABEL,
      disabled: !state.vscodeAvailable,
      hint: VSCODE_BUTTON_LABEL + ' is not installed',
      onTap: function () { openInVscode(a); },
    },
    {
      dataset: { item: 'project-changes-btn' }, glyph: 'git-branch',
      label: 'Show diff',
      hidden: !!(gs && !gs.is_git),
      onTap: function () { openChanges(a, function () { refreshGitStatus({ quiet: true, fresh: true }); }); },
    },
    {
      // Pull: only for a repo the server would fast-forward (clean, on its
      // default branch, only behind), the same rule Sync all applies.
      dataset: { item: 'project-pull-btn' }, glyph: 'download',
      label: 'Pull',
      hidden: !canPull(gs),
      onTap: function () { pullProject(a).then(function () { refreshGitStatus({ quiet: true, fresh: true }); }); },
    },
    {
      dataset: { item: 'project-folder-btn' }, glyph: 'folder',
      label: 'Open folder',
      onTap: function () { openFolder(a); },
    },
  ]);
}

// Open the project directory in Explorer on the PC. Fire-and-report,
// like VS Code below: Explorer is its own app, nothing to track afterwards.
async function openFolder(a) {
  try {
    await jsonApi('/api/claude-code/folder/' + encodeURIComponent(a.id), { method: 'POST' });
    toast('Opening ' + a.name + ' in Explorer', 'ok');
  } catch (exc) {
    apiFailToast('Could not open folder', exc);
  }
}

// Open a coding project in the local VS Code. Fire-and-report:
// the server creates the `.code-workspace` file if needed and spawns `code`,
// which detaches into its own GUI — so there's no session to poll, no list to
// re-fetch, and the only feedback worth showing is whether the spawn landed.
async function openInVscode(a) {
  try {
    const body = await jsonApi('/api/claude-code/vscode/' + encodeURIComponent(a.id), {
      method: 'POST',
    });
    // The workspace file being *created* is worth naming — it's a new file on
    // disk the user didn't ask for by name; a plain open isn't.
    toast(
      body && body.created
        ? 'Created ' + a.name + '.code-workspace — opening VS Code'
        : 'Opening ' + a.name + ' in VS Code',
      'ok'
    );
  } catch (exc) {
    apiFailToast('Could not open VS Code', exc);
  }
}

// Star / unstar a coding project. Persists server-side, then
// re-fetches /api/apps so the star and the favorites-first ordering update
// from the authoritative payload (no optimistic local mutation to drift).
async function toggleFavorite(a) {
  try {
    await jsonApi('/api/claude-code/favorites', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: a.id, favorite: !a.is_favorite }),
    });
    await fetchApps();
  } catch (exc) {
    apiFailToast('Could not update favorite', exc);
  }
}

// Keep the "Favorites" header toggle's pressed state + glyph in sync with
// state.codingFavFilter. Called on every coding re-render so the 4 s apps
// poll can't leave the button out of step with the list it's filtering.
function syncFavFilterBtn() {
  const btn = els.favFilterBtn;
  if (!btn) return;
  const on = state.codingFavFilter;
  btn.classList.toggle('active', on);
  btn.setAttribute('aria-pressed', on ? 'true' : 'false');
  // Icon only, the filter field's trailing star. The
  // name lives on aria-label ("Filter favorites") and title, where a screen
  // reader reads it anyway.
  btn.innerHTML = icon('star');
}

// What git-status says about a project row (quiet by design): the row's context line names the
// branch when it is parked off
// its default one, in the plain meta colour, and uncommitted work is an
// attention chip (amber, never red: it needs you soon, it is not broken).
// Nothing for a folder that isn't a repo or hasn't
// been scanned yet. `flag` is a hook, not a colour.
function gitFlags(gs) {
  if (!gs || !gs.is_git) return { flag: '', meta: '', chips: [] };
  const offMain = !!gs.branch && !gs.on_default_branch;
  const chips = gs.dirty ? [chip('uncommitted', 'attention', 'git-uncommitted')] : [];
  const upChip = upstreamChip(gs.upstream);
  if (upChip) chips.push(upChip);
  // Sync all moved this checkout under an app that still runs the old code.
  if (gs.restart_needed) chips.push(chip('restart needed', 'attention', 'git-restart-needed'));
  return {
    flag: gs.dirty ? 'dirty' : (offMain ? 'off-main' : ''),
    meta: offMain ? 'on ' + gs.branch : '',
    chips: chips,
  };
}

// Where the default branch stands against origin, apart from the dirty
// chip. Up to date, no remote and not yet fetched say nothing; a failed
// fetch says unknown, never up to date.
function upstreamChip(up) {
  if (!up) return null;
  if (up.state === 'behind') return chip('behind ' + up.behind, 'attention', 'git-behind');
  if (up.state === 'diverged') return chip('diverged', 'attention', 'git-diverged');
  if (up.state === 'ahead') return chip('ahead ' + up.ahead, 'neutral', 'git-ahead');
  if (up.state === 'unknown') return chip('remote unknown', 'neutral', 'git-upstream-unknown');
  return null;
}

// The Projects card's git lines: the uncommitted count in its
// summary, with an attention dot, and when git was last checked as its
// footer. Both stay hidden until the first git-status fetch lands.
function renderGitSummary(items) {
  const meta = els.projectsSummaryMeta;
  const known = !!state.gitStatus;
  if (meta) {
    const dirty = known ? items.filter(function (a) {
      const gs = state.gitStatus[a.id];
      return gs && gs.is_git && gs.dirty;
    }).length : 0;
    meta.hidden = !dirty;
    if (dirty) {
      meta.innerHTML = '<span class="tone-dot" data-tone="attention" aria-hidden="true"></span>';
      meta.appendChild(document.createTextNode(dirty + ' uncommitted'));
    }
  }
  renderGitChecked();
}

export function renderGitChecked() {
  const footer = els.gitCheckedFooter;
  if (!footer) return;
  footer.hidden = !(state.gitStatus && state.gitStatusAt);
  if (!footer.hidden) footer.textContent = 'Git checked ' + checkedAgo(state.gitStatusAt);
}

function checkedAgo(ms) {
  return agoFromMinutes(Math.floor((Date.now() - ms) / 60000));
}

// Always-on git-status refresh (deliberately not on-demand).
// Runs git per project on the server, fanned out
// across threads; caches the result in state and re-renders every surface
// that reads it (Coding rows, the Projects summary and footer; the Board's
// Backlog stopped drawing git state). Called at boot or on the Coding tab's
// first open, on a return to that tab once the answer is a poll old, and on the
// GIT_STATUS_POLL_MS interval in main.js (quiet — poll failures log, never
// toast), and by the Projects toolbar's refresh button below (loud). The server
// answers from memory with the answer's age; only the button asks for a scan
// that starts now (`fresh`). An answer old enough that the server is
// rescanning behind it is read once more (`reread`).
let gitRereadTimer = null;
export async function refreshGitStatus(options) {
  const quiet = !!(options && options.quiet);
  const fresh = !!(options && options.fresh);
  try {
    const body = await jsonApi('/api/claude-code/git-status' + (fresh ? '?fresh=true' : ''));
    const map = {};
    (body.projects || []).forEach(function (p) { map[p.id] = p; });
    state.gitStatus = map;
    state.gitStatusAt = Date.now() - (Number(body.age_seconds) || 0) * 1000;
    renderApps();
    window.clearTimeout(gitRereadTimer);
    if (!(options && options.reread) && Number(body.age_seconds) >= GIT_STATUS_STALE_S) {
      gitRereadTimer = window.setTimeout(function () {
        if (!document.hidden) refreshGitStatus({ quiet: true, reread: true });
      }, GIT_STATUS_REREAD_MS);
    }
  } catch (exc) {
    if (!quiet) throw exc;
    logPollFailure('git status refresh failed', exc);
  }
}

// The Projects toolbar's refresh: fetch every remote, then re-run git now.
// The footer's "Git checked just now" is the confirmation. A fetch that
// fails still re-reads status, so its repos show as unknown.
function checkGitNow() {
  return runBusy(els.gitRefreshBtn, async function () {
    let fetchFailure = '';
    try {
      await fetchAll();
    } catch (exc) {
      fetchFailure = (exc && exc.message) || String(exc);
    }
    await refreshGitStatus({ fresh: true });
    return fetchFailure;
  }, {
    start: 'Checking git…',
    done: function (fetchFailure) {
      return fetchFailure ? 'Checked, but the fetch failed: ' + fetchFailure : 'Git up to date';
    },
    fail: 'Git status check failed',
  });
}

// The Projects card's controls, wired from apps.js::wireApps so this
// module owns every listener that reads its own state.
// The Packages card's module and first read wait for the card's first open.
function wirePackagesCard() {
  const card = document.getElementById('packageSyncCard');
  if (!card) return;
  card.addEventListener('toggle', function () {
    import('./package-sync.js')
      .catch(offerReload)
      .then(function (m) { m.wirePackageSync(card); })
      .catch(function (exc) { apiFailToast('Could not load Packages', exc); });
  }, { once: true });
}

export function wireCoding() {
  wirePackagesCard();
  // No projects found: its fix is the Projects folder.
  const claudeEmptyAction = document.getElementById('claudeEmptyAction');
  if (claudeEmptyAction) {
    claudeEmptyAction.addEventListener('click', function () {
      openSettingsAt('projectsDir');
    });
  }
  if (els.gitRefreshBtn) els.gitRefreshBtn.addEventListener('click', function () { checkGitNow(); });
  const syncBtn = document.getElementById('gitSyncAllBtn');
  if (syncBtn) {
    // A tap while it runs brings the dialog back, so the button stays live.
    syncBtn.addEventListener('click', function () {
      syncAll(function () { refreshGitStatus({ quiet: true, fresh: true }); });
    });
  }
  wireGitSync();
  if (els.favFilterBtn) {
    els.favFilterBtn.addEventListener('click', function (event) {
      // The trailing star inside the filter field. The field is a
      // <label>, so keep the tap from also focusing the input.
      event.preventDefault();
      state.codingFavFilter = !state.codingFavFilter;
      localStorage.setItem(
        'launcher.codingFavFilter', state.codingFavFilter ? '1' : '0'
      );
      renderApps();
    });
  }
}
