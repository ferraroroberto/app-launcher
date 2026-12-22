/* Board tab: the fleet kanban.
 *
 * Five computed columns from GET /api/board, each single-purpose, drawn as
 * lanes in this order: Backlog (open issues), the chief's plan over
 * Claude's turn (sessions working/unknown/idle/idle-finished/tool-pending/
 * waiting-on-task),
 * Your turn (stalled/awaiting-decision/awaiting-input sessions — a split
 * of the old undifferentiated needs-you, sharpened by a
 * tool-pending carve-out — then the owner checks, board/owner-checks.js),
 * PRs and jobs (open PRs + failed/unconfirmed/stuck
 * jobs), Done today (closed issues today). Each lane
 * is a collapsible section card like every other tab's — stacked on
 * the phone, side by side on the desktop grid — with its count in the
 * summary, or a folded lane's exception ("1 failing").
 *
 * Cost discipline: fetchBoard() self-gates on the Board tab being visible
 * (pattern: fetchJobs / fetchRunningApps); the server's gh cache is
 * refreshed by the ↻ button, or by the server itself: a poll from a visible
 * page carries the X-Board-View header, and the server starts one refresh
 * per TTL for every open tab together (src/board/view_refresh.py), so no
 * tab ever starts a gh sweep on a timer of its own.
 *
 * Act-from-the-card loop: tapping a live session row opens an
 * inline drawer with the last user↔assistant exchange (passkey-gated — it
 * is transcript text, rendered as markdown), the shared composer,
 * Chat and Terminal, and Rename and Stop in its kebab;
 * backlog rows of repos present in the projects folder carry one ▶ Start
 * verb, with YOLO in the row's kebab; `?board=<sid>` deep-links onto a
 * card with its drawer open. The poll keeps running while a drawer is open
 * (the chief chat holds one open for hours), and renderBoard() keeps
 * the open drawer's own node across the re-render, so it can never wipe a
 * reply being typed. Issue/PR/done rows open GitHub, job rows (PRs and
 * jobs) jump to the Jobs tab.
 *
 * Split off a single-file module (`/codebase-audit`), the way
 * `jobs.js` and `terminal.js` already were: the lane toolbar's project
 * filter, the Backlog's "Start with" model combo and the fleet chief's
 * lifecycle live in `board-dispatch.js`; the drill-down drawer in
 * `board/drawer.js`; the Chief's plan card in `board/chief-plan.js`. This
 * module keeps card rendering, one-tap issue-start, the lanes and the poll,
 * and calls into those for the rest. The Board has no chief card:
 * the chief lives in its row under Code › Sessions, and here only as its
 * session row in Claude's turn.
 */

import { els, state } from './state.js';
import { apiFailToast, escapeHtml, jsonApi, opensInPcWindow, toast, writeClipboard } from './api.js';
import { setTab } from './tabs.js';
import { sessionTitle } from './sessions.js';
import { applyLaunchSizePayload } from './shared/launch-size.js';
import { SensitiveOutcome, runSensitiveAction } from './shared/sensitive-action.js';
import { openTerminal } from './terminal.js';
import { emptyStateEl } from './_vendored/empty-state/empty-state.js';
import { runBusy } from './_vendored/button/busy.js';
import { icon } from './_vendored/icons/icons.js';
import { terminalJsonApi } from './webauthn.js';
import { isOffBoard } from './channel-sessions.js';
import { brandIconEl } from './dom-utils.js';
import { channelSessionName, isChannelSession, isRelaySession } from './shared/session-kinds.js';
import { agoText, fmtCardStamp, fmtDuration, plural } from './shared/format.js';
import { avatar, chip, sessionStatusMeta, sessionStatusParts } from './glance.js';
import { ACTION_ROW_MENU, actionRow } from './action-rows.js';
import { failedFetchState, setAsyncState } from './async-state.js';
import { readSnapshot, saveSnapshot } from './shared/boot-snapshot.js';
import { renderBoardBadge, renderFittedHeadStatus } from './home-head.js';
import { createRowMenu } from './_vendored/row-menu/row-menu.js';
import {
  boardRepoFilter, getBoardDispatchModel, isChiefCard, matchesRepoFilter, syncDispatchBar,
  wireDispatch,
} from './board/board-dispatch.js';
import { wireChiefAnswers } from './board/board-answers.js';
import { openQuestionCount } from './board/chief-keys.js';
import {
  buildDrawer, drawerId, drawerShape, endDrawerRender, openDrawerItem, refreshSteerRow,
  steerChip, syncDrawerLifecycle,
} from './board/drawer.js';
import { openOwnerAnswersAt, renderChiefPlan } from './board/chief-plan.js';
import { ownerNeedsCount, renderOwnerChecks } from './board/owner-checks.js';
import { placePlanGate, planGateEl, prunePlanGates } from './board/plan-gate.js';
import { permissionGateEl, prunePermissionGates } from './board/permission-gate.js';
import { doneEarlierLoaded, renderDoneEarlier } from './board/done-earlier.js';
import { doneActions, proofGapChips } from './board/proof-chip.js';
import { appendSummary, laneTitle, modelChip, neonCount, prButton, stateChip } from './board/session-summary.js';
import { withVerdict } from './board/proof-verdict.js';
import { renderCiCard } from './board/ci-card.js';
import { renderPartCard } from './board/parts/part-card.js';
import { isDismissible, isFailing } from './board/attention-state.js';
import { ClaimState, claimState } from './board/claim-state.js';
import { pollIdeas, renderIdeas, wireIdeas } from './board/ideas-card.js';
import { openPlaybookStart, playbookCount, pollPlaybooks, wirePlaybooks } from './board/playbooks/playbooks.js';
import { pollJournal, wireJournal } from './board/chief-journal.js';
import { renderDigest, wireDigest } from './board/morning-digest.js';
import { countShown } from './board/parts/shown-events.js';
import { syncFoldAll, wireFoldAll } from './board/fold-all.js';
import { pollWorktrees } from './board/worktrees-card.js';
import { singleFlight } from './_vendored/poll/poll.js';
import { budgetedJsonApi } from './board/board-read.js';
import {
  bucketChipEls, bucketNodes, hasBuckets, notPlannedCount,
} from './board/backlog-buckets.js';
import { sizeLaneGrid, watchLaneGrid } from './board/lane-grid.js';

// `gh` marks where a column's cards come from: 'all' columns are GitHub-only,
// so before the cache is loaded their count is unknown, never zero; 'part'
// (PRs and jobs) mixes open PRs with job cards, whose count stays real.
// `live` columns come from the session-host list, unknown when it is
// unreachable. Lanes: Backlog, (the chief's plan,) Claude's turn, Your turn,
// PRs and jobs, Done today. Each empty-state glyph is the lane's own icon.
const COLUMNS = [
  // Each empty lane says why, and its empty state carries the one control
  // that fills it (as a button): Refresh for the
  // GitHub lanes, Start work (the Code tab, where sessions start) for the
  // session lanes.
  { key: 'backlog', section: 'boardColBacklog', empty: 'No open issues on GitHub.', glyph: 'git-branch', gh: 'all' },
  { key: 'claude_turn', section: 'boardColClaude', empty: 'No sessions on Claude’s side.', glyph: 'hourglass', live: true },
  { key: 'your_turn', section: 'boardColYours', empty: 'Nothing needs you right now.', glyph: 'bell', live: true },
  { key: 'other', section: 'boardColOther', empty: 'No open PRs or stuck jobs.', glyph: 'git-pull-request', gh: 'part' },
  { key: 'done', section: 'boardColDone', empty: 'Nothing closed today yet.', glyph: 'circle-check', gh: 'all' },
];

let refreshInFlight = false;
// The drawer whose section renderBoard() last unfolded (see there).
let revealedDrawer = null;

// Bumped when a rename the server has confirmed is patched into the Board
// A Board read issued before that carries the old title, and its
// reply can land after the patch (the poll also awaits the chief's plan), so
// fetchBoard() drops a payload whose read predates the last bump; the next
// poll brings the server's view.
let boardEditSeq = 0;

// A Board edit the server confirmed was patched in client-side.
export function noteBoardEdit() {
  boardEditSeq += 1;
}

// --------------------------------------------------------------- helpers

// The exact same title resolution as the Coding tab's Running-sessions list
// — board cards carry the same field names (shared_name/
// shared_name_source, live_title, prompt_title, name, project) that
// sessionTitle() reads, so a single shared function keeps both tabs
// agreeing on one session's title instead of two independently-drifting
// codepaths.
export function sessionLabel(card) {
  return sessionTitle(card) || card.project || 'session';
}


// ----------------------------------------------------------------- cards

// Every Board row is the shared action-row: one title line
// with an ellipsis on every width (not a
// two-line clamp), the full text in the title's `title` attribute.

// A PR, job or done row on the shared action-row (was its own
// cardShell): a one-line title, one muted meta line, and a chip only for an
// exception (glance.js tone map), after the meta text so it never
// ellipsizes away. No leading glyph and no left-edge status border: the lane
// says what kind of row it is, the chip what is wrong. With nothing to open
// (`onMain` null) the row is inert rather than a dead button.
function laneRow(cls, titleText, metaText, tail, chips, label, onMain, trailing) {
  return actionRow({
    className: 'board-item ' + cls,
    title: titleText,
    meta: metaText,
    tail: tail,
    chips: chips,
    label: label,
    onMain: onMain,
    inert: !onMain,
    trailing: trailing || null,
  });
}

function openUrl(url) {
  return url ? function () { window.open(url, '_blank', 'noopener'); } : null;
}

// The card's chips, in order: its state (or a remembered Pause), then the
// exceptions, then where the lane runs. A card with a summary, or a Pause, says
// its state as a chip instead of a meta word, so `parts.status` is emptied.
function sessionChips(card, parts, chief, agentId, agentLabel) {
  const chips = [stateChip(card, parts.status, chief), steerChip(card)].filter(Boolean);
  if (chips.length) parts.status = '';
  if (isChannelSession(card)) chips.push(chip(channelSessionName(card), 'neutral', 'session-channel-tag'));
  if (isRelaySession(card)) chips.push(chip(card.label, 'neutral', 'session-relay-tag'));
  if (card.steer && card.steer.lane) chips.push(chip('chief', 'neutral', 'session-chief-lane'));
  if (card.status === 'stalled') chips.push(chip('stalled', 'danger', 'board-stalled-chip'));
  if (card.kind === 'remote') chips.push(chip('detached', 'neutral', 'session-detached'));
  chips.push(modelChip(card, agentId, agentLabel));
  return chips;
}

// `openItem` is the open drawer's current <li> when renderBoard() can keep it
// the card's fresh header is swapped into it instead of a new drawer.
function renderSessionCard(card, openItem) {
  const chief = isChiefCard(card);
  const meta = sessionStatusMeta(card.status, chief);
  // The shared session row, the same anatomy as the Coding tab's:
  // avatar with the agent's mark and alive badge (crown for the chief), a
  // one-line title, one meta line "repo · status · age". Status is plain
  // meta; an exception becomes a chip: stalled (danger), detached
  // (neutral), a Telegram channel's name; the last chip is always where the
  // lane runs (agent and model, accented on Neon). No left-edge status
  // border, no dimming of an idle card. The Board includes every
  // launcher-owned agent, resolved against the same registry.
  const stalled = card.status === 'stalled';
  const parts = sessionStatusParts(card.status, card.age_seconds, { chief: chief, hideStatus: stalled });
  const known = state.agents.find(function (a) { return a.id === card.agent; });
  const agentId = String(card.agent || 'claude');
  const chips = sessionChips(card, parts, chief, agentId, known ? known.label : agentId);
  const bits = [card.project || '', parts.status].filter(Boolean);
  const title = laneTitle(card, sessionLabel(card));
  const pr = prButton(card);

  // On the shared action-row: the row's main button is the drawer's
  // disclosure. Tap toggles the drill-down drawer; Chat and Terminal
  // inside it are the ways into the session.
  const row = actionRow({
    className: 'board-item board-item-session' + (meta.cls ? ' ' + meta.cls : ''),
    avatar: avatar(
      brandIconEl(agentId, 'session-agent-icon board-agent-icon', known ? known.label : agentId),
      chief ? 'crown' : (card.alive == null ? 'none' : (card.alive ? 'alive' : 'down')),
      'session-avatar'
    ),
    title: title,
    meta: bits.join(' · '),
    tail: parts.age,
    chips: chips,
    label: [title].concat(bits, parts.age, chips.map(function (c) { return c.textContent; })).join(', '),
    onMain: function () {
      state.boardExpanded =
        state.boardExpanded === card.session_id ? null : card.session_id;
      renderBoard();
      if (!state.boardExpanded) fetchBoard().catch(function () {});
    },
    disabled: !card.session_id,
    trailing: pr,
  });
  // `board-card*` stay as the hooks the poll's tests have always used.
  row.main.classList.add('board-card', 'board-card-session');
  row.title.classList.add('board-card-title');
  if (row.meta) row.meta.classList.add('board-card-meta');
  const said = appendSummary(row.title.parentNode, card, chief);
  const named = row.main.getAttribute('aria-label');
  if (said.length && named) row.main.setAttribute('aria-label', [named].concat(said).join(', '));
  const li = row.li;
  // The chief is marked by its crown avatar badge, not a tint.
  if (chief) li.classList.add('board-item-chief');
  if (isChannelSession(card)) li.classList.add('board-item-channel');
  if (!card.session_id) return li;
  li.dataset.sessionId = card.session_id;
  // A lane waiting on its plan gate carries the plan under its row; one of
  // the owner's sessions stopped on a permission prompt carries that prompt.
  const plan = planGateEl(card, title) || permissionGateEl(card, title);
  // The main button is a disclosure for the drawer (WAI-ARIA
  // disclosure pattern): every render rebuilds it, so its state is set here,
  // and a kept drawer's fresh button below carries it too.
  const expanded = state.boardExpanded === card.session_id;
  row.main.setAttribute('aria-expanded', expanded ? 'true' : 'false');
  if (!expanded) return placePlanGate(li, plan);
  row.main.setAttribute('aria-controls', drawerId(card));
  if (openItem) {
    // A kept drawer: only the row's main button is replaced; the
    // drawer after it, with its draft, focus and mic, stays.
    openItem.className = li.className + ' expanded';
    openItem.replaceChild(row.main, openItem.querySelector(':scope > .action-row-main'));
    const oldPr = openItem.querySelector(':scope > .board-session-pr');
    if (oldPr) oldPr.remove();
    if (pr) row.main.after(pr);
    refreshSteerRow(openItem, card);
    return placePlanGate(openItem, plan);
  }
  li.classList.add('expanded');
  li.dataset.drawerShape = drawerShape(card);
  li.appendChild(buildDrawer(card));
  return placePlanGate(li, plan);
}

// ---------------------------------------------------- one-tap issue start

function repoInProjects(repo) {
  return (state.apps || []).some(function (a) {
    return a.kind === 'claude-code' &&
      String(a.name).toLowerCase() === String(repo || '').toLowerCase();
  });
}

async function startIssue(card, mode, btn, extra) {
  btn.disabled = true;
  const cmd = mode === 'yolo' ? '/issue-yolo' : '/issue-start';
  try {
    // Carry the issue title so the server can auto-name the spawned session
    // after it — display data, never reaches the command line.
    const payload = {
      repo: card.repo, number: card.number, mode: mode,
      title: card.title || '',
      // The bar's Start-model selector governs one-tap starts,
      // overriding the shared Coding model per launch.
      model: getBoardDispatchModel(),
    };
    // Desktop browsers get the PC mirror window, like every launch.
    // Phone launches carry the real terminal size so the PTY's early
    // output is authored at the width the overlay will fit() to; the route already accepts rows/cols.
    applyLaunchSizePayload(payload);
    // A playbook's pre-filled, edited brief rides the one start request.
    Object.assign(payload, extra);
    const target = card.repo + ' #' + card.number;
    const verdict = await runSensitiveAction({
      key: 'issue-start:' + target,
      pending: 'Starting ' + cmd + ' ' + target + '…',
      icon: mode === 'yolo' ? 'zap' : 'play',
      run: function () {
        return terminalJsonApi('/api/board/issues/start', { method: 'POST', body: payload });
      },
      done: function (body) {
        return cmd + ' #' + card.number + ' in ' + (body.repo || card.repo);
      },
      failPrefix: 'Issue start failed',
      unconfirmed: 'Start of ' + target + ' not confirmed — check the session list before trying again.',
    });
    const body = verdict.result;
    if (verdict.outcome === SensitiveOutcome.DONE &&
        body.session && body.session.kind !== 'remote' && !opensInPcWindow()) {
      openTerminal(body.session);
    }
  } finally {
    btn.disabled = false;
  }
}

// The Backlog rows' kebab menus, one shared row-menu: the 5 s poll
// rebuilds every row, and attach() reopens the open one on its rebuilt row.
// It drops below the row, right-aligned, as every action-row's menu does.
const issueMenu = createRowMenu({ className: 'project-menu', placement: ACTION_ROW_MENU });

async function copyLink(url) {
  try {
    await writeClipboard(url);
    toast('Link copied', 'good', { icon: 'copy' });
  } catch (exc) {
    apiFailToast('Could not copy the link', exc);
  }
}

// A Backlog row (on the shared action-row): the one-line
// title, the meta "repo #N" with an accent "in progress" chip while a lane
// holds the issue, then one trailing plain verb, ▶ Start, and the
// kebab holding YOLO (start and ship), Open on GitHub and Copy link
// (YOLO takes two taps). Git state is no longer
// drawn here; it lives on Code › Projects. A tap on the row opens the issue
// on GitHub.
function stampEl(text) {
  const el = document.createElement('span');
  el.className = 'board-card-stamp';
  el.textContent = '· ' + text;
  return el;
}

function renderIssueCard(card) {
  // Claim owner liveness: a dead claim is a provably gone lane — not in
  // progress, startable again; an unknown one keeps the in-progress lock but
  // says the owner could not be verified.
  const isInProgress = card.in_progress === true;
  const claim = claimState(card);
  const claimUnverified = isInProgress && claim === ClaimState.UNKNOWN;
  const claimStale = claim === ClaimState.DEAD;
  const chips = [];
  if (claimUnverified) chips.push(chip('in progress (unverified)', 'accent', 'board-claim-chip'));
  else if (isInProgress) chips.push(chip('in progress', 'accent', 'board-claim-chip'));
  else if (claimStale) chips.push(chip('stale claim', 'neutral', 'board-claim-chip'));
  bucketChipEls(card).forEach(function (el) { chips.push(el); });

  // The last-updated date: the tail of the meta text, or, beside a
  // claim chip (where the text ellipsizes), its own item that never shrinks.
  const stamp = fmtCardStamp(card.updated_at);

  // One-tap start — only for repos the Coding tab could launch in.
  // While a lane holds the issue the verb steps aside: the chip says why.
  const startable = !!(card.number && repoInProjects(card.repo));
  let start = null;
  if (startable && !isInProgress) {
    start = document.createElement('button');
    start.dataset.track = 'board.issue-start';
    start.type = 'button';
    start.className = 'icon-button action-row-verb board-issue-btn board-issue-start';
    start.innerHTML = icon('play');
    start.title = '/issue-start ' + card.number + ' in ' + card.repo;
    start.setAttribute('aria-label', 'Start issue #' + card.number);
    start.addEventListener('click', function () { startIssue(card, 'start', start); });
  }
  const row = actionRow({
    className: 'board-item board-item-issue' + (isInProgress ? ' is-in-progress' : ''),
    title: card.title || '',
    meta: [card.repo, '#' + card.number].filter(Boolean).join(' '),
    tail: stamp && !chips.length ? stamp : '',
    chips: stamp && chips.length ? [stampEl(stamp)].concat(chips) : chips,
    label: 'Open issue #' + card.number + ' on GitHub',
    onMain: openUrl(card.url),
    inert: !card.url,
    trailing: start,
    kebabLabel: startable || card.url ? 'Issue #' + card.number + ' actions' : null,
    kebabClass: 'board-issue-kebab',
  });
  if (!row.kebab) return row.li;
  const inProgressTitle = 'Issue #' + card.number + ' is already in progress' +
    (claimUnverified ? ' (owner unverified)' : '');
  const kebab = row.kebab;
  issueMenu.attach(card.repo + '#' + card.number, kebab, [
    {
      dataset: { item: 'board-issue-yolo' }, glyph: 'zap',
      label: 'YOLO (start and ship)', ariaLabel: 'YOLO issue #' + card.number + ' (start and ship)',
      hidden: !startable,
      disabled: isInProgress,
      hint: inProgressTitle,
      onTap: function () { startIssue(card, 'yolo', kebab); },
    },
    {
      dataset: { item: 'board-issue-playbook' }, glyph: 'book-open',
      label: 'Start with playbook…', ariaLabel: 'Start issue #' + card.number + ' with a playbook',
      hidden: !startable || !playbookCount(),
      disabled: isInProgress,
      hint: inProgressTitle,
      onTap: function () {
        openPlaybookStart(card, function (extra) { startIssue(card, 'start', kebab, extra); });
      },
    },
    {
      dataset: { item: 'board-issue-open' }, glyph: 'globe',
      label: 'Open on GitHub', ariaLabel: 'Open issue #' + card.number + ' on GitHub',
      hidden: !card.url,
      onTap: function () { window.open(card.url, '_blank', 'noopener'); },
    },
    {
      dataset: { item: 'board-issue-copy' }, glyph: 'copy',
      label: 'Copy link', ariaLabel: 'Copy the link to issue #' + card.number,
      hidden: !card.url,
      onTap: function () { copyLink(card.url); },
    },
  ]).dataset.surface = 'board.issue-menu';
  return row.li;
}

function renderPrCard(card) {
  const draft = card.is_draft ? ' · draft' : '';
  return laneRow('board-item-pr', card.title || '',
    [card.repo, 'PR #' + card.number].join(' ') + draft, fmtCardStamp(card.updated_at), [],
    'Open PR #' + card.number + ' on GitHub', openUrl(card.url)).li;
}

// A job row's chip by run state, on the tone map: a failed run is danger;
// stuck, `unconfirmed` (the run may well have delivered, but the
// scheduled-run adapter could not establish that) and `unreadable` (the
// run history itself could not be read) want a look, so attention — never the
// danger that says a run is known to have failed.
const JOB_CHIPS = {
  failed: ['failed', 'danger'],
  stuck: ['stuck', 'attention'],
  unconfirmed: ['not confirmed', 'attention'],
  unreadable: ['unreadable', 'attention'],
};

// Drop the card at once rather than wait out the 5 s poll. Bumping the edit
// seq discards a Board read already in flight, which would put it back.
async function dismissAlert(btn, path, opts, isSame) {
  btn.disabled = true;
  try {
    await jsonApi(path, Object.assign({ method: 'POST' }, opts));
    noteBoardEdit();
    const other = state.board && state.board.columns && state.board.columns.other;
    if (other) {
      state.board.columns.other = other.filter(function (c) { return !isSame(c); });
      renderBoard();
    }
    fetchBoard.fresh().catch(function () {});
  } catch (exc) {
    apiFailToast('Could not dismiss the alert', exc);
    btn.disabled = false;
  }
}

function dismissJob(card, btn) {
  return dismissAlert(btn, '/api/jobs/' + encodeURIComponent(card.job_id) + '/runs/' +
    encodeURIComponent(card.run_id) + '/dismiss', null, function (c) {
    return c.kind === 'job' && c.job_id === card.job_id && c.run_id === card.run_id;
  });
}

function dismissCi(card, btn) {
  return dismissAlert(btn, '/api/board/ci/dismiss', {
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ repo: card.repo, workflow: card.workflow, run_id: card.run_id }),
  }, function (c) {
    return c.kind === 'ci' && c.repo === card.repo && c.workflow === card.workflow &&
      c.run_id === card.run_id;
  });
}

function renderJobCard(card) {
  const c = JOB_CHIPS[card.state] || [String(card.state || 'failed'), 'danger'];
  const age = card.age_seconds != null ? fmtDuration(card.age_seconds) : '';
  const name = card.job_name || card.job_id || 'job';
  let dismiss = null;
  if (isDismissible(card)) {
    dismiss = document.createElement('button');
    dismiss.dataset.track = 'board.job-dismiss';
    dismiss.type = 'button';
    dismiss.className = 'icon-button action-row-verb board-job-dismiss';
    dismiss.innerHTML = icon('circle-check');
    dismiss.title = 'Dismiss this alert';
    dismiss.setAttribute('aria-label', 'Dismiss the ' + name + ' alert');
    dismiss.addEventListener('click', function () { dismissJob(card, dismiss); });
  }
  const row = actionRow({
    className: 'board-item board-item-job is-' + card.state,
    title: name,
    meta: 'job',
    tail: age,
    chips: [chip(c[0], c[1], 'board-job-chip')],
    label: 'Open ' + name + ' in Jobs',
    onMain: function () { setTab('jobs'); },
    trailing: dismiss,
  });
  if (card.error) row.main.title = card.error;
  return row.li;
}

// `stampRef` is the "now" the stamp is read against: the earlier days pass the
// row's own close time, so under a day header the stamp is the clock time.
export function renderDoneCard(card, stampRef) {
  // Done holds closed issues only: the PR that closed one rides the issue's row with its
  // Proof (board/proof-chip.js) and the proof judge's verdict (board/proof-verdict.js).
  return withVerdict(laneRow('board-item-done', card.title || '',
    [[card.repo, '#' + card.number].join(' '), card.state].filter(Boolean).join(' · '),
    fmtCardStamp(card.closed_at || card.updated_at, stampRef),
    proofGapChips(card),
    'Open issue #' + card.number + ' on GitHub', openUrl(card.url), doneActions(card)).li, card);
}

function renderCard(colKey, card, openItem) {
  if (card.kind === 'issue' && colKey === 'backlog') return renderIssueCard(card);
  if (colKey === 'done') return renderDoneCard(card);
  if (card.kind === 'pr') return renderPrCard(card);
  if (card.kind === 'job') return renderJobCard(card);
  if (card.kind === 'ci') return renderCiCard(card, dismissCi);
  if (card.kind === 'part') return renderPartCard(card);
  return renderSessionCard(card, openItem);
}

// Set a list's children to `nodes` without ever detaching a node that is
// already in place — moving a focused <textarea> blurs it, which on a phone
// drops the keyboard mid-reply. Only the kept drawer <li> can already
// be a child; everything else is freshly built.
function placeChildren(list, nodes) {
  Array.from(list.children).forEach(function (child) {
    if (nodes.indexOf(child) === -1) child.remove();
  });
  let ref = list.firstChild;
  nodes.forEach(function (node) {
    if (node === ref) ref = ref.nextSibling;
    else list.insertBefore(node, ref);
  });
}

// ---------------------------------------------------------------- render

// The GitHub cache is process memory, so a webapp restart empties it:
// `fetched_at` null means "never fetched", which must never render as the
// genuine "fetched, nothing open".
function ghFetched(body) {
  return !!(body && body.github && body.github.fetched_at);
}

// Only an explicit `available: false` is unknown — a payload without the
// section (a stubbed test body) keeps today's render.
function liveSessionsRead(body) {
  return !(body && body.live_sessions && body.live_sessions.available === false);
}

// Distinct text per condition: a real zero, a not-yet-fetched cache, and a
// first fetch that failed are three different answers. "Nothing needs you
// right now." is reachable only from a session list actually read.
function emptyText(col, body, ghLoaded, liveRead) {
  if (col.live) {
    if (!liveRead) return 'Session-host unreachable — sessions unknown.';
    // Your turn also holds the owner checks: until their list has landed,
    // only the sessions are known to need nothing.
    if (col.key === 'your_turn' && ownerNeedsCount(body) === null) return 'No sessions need you right now.';
    return col.empty;
  }
  if (!col.gh || ghLoaded) return col.empty;
  const failed = !!(body.github && body.github.error);
  if (col.gh === 'part') {
    return failed ? 'No stuck jobs — open PRs unavailable (GitHub fetch failed).'
      : 'No stuck jobs — open PRs not loaded yet.';
  }
  return failed ? 'GitHub fetch failed.' : 'Not loaded from GitHub yet.';
}

// The lane's one next action, reusing the launcher's own flows:
// a session lane starts work on the Code tab, where sessions launch (or
// re-reads the session-host it couldn't reach); a GitHub lane refreshes.
function emptyAction(col, liveRead) {
  if (col.live && !liveRead) {
    return { actionLabel: 'Retry', onAction: function () { fetchBoard().catch(function () {}); } };
  }
  if (col.live) return { actionLabel: 'Start work', onAction: function () { setTab('claude'); } };
  return {
    actionLabel: 'Refresh',
    onAction: function (event) { refreshGithub(event.currentTarget); },
  };
}

// One attention banner above the lanes, shown only while a source
// is down or stale: every problem in one line behind one glyph.
function renderStatusLine(body) {
  const parts = [];
  if (body.github && body.github.error) {
    parts.push('GitHub: ' + body.github.error);
  } else if (body.github && !body.github.fetched_at) {
    parts.push('GitHub not fetched yet — tap Refresh');
  }
  if (!liveSessionsRead(body)) {
    parts.push('session-host unreachable — live sessions unknown');
  }
  if (body.sessions_state && !body.sessions_state.available) {
    parts.push('session state unavailable (hooks not writing yet)');
  } else if (body.sessions_state && body.sessions_state.stale) {
    parts.push('session state stale');
  }
  els.boardStatus.innerHTML = parts.length
    ? icon('triangle-alert') + '<span>' + escapeHtml(parts.join(' · ')) + '</span>'
    : '';
  els.boardStatus.hidden = parts.length === 0;
}

// A lane's exception: in its tone, in place of the count, while the
// lane is folded (the CSS swaps them); '' when there is none.
export function setLaneException(section, text, tone) {
  const el = section && section.querySelector('.board-lane-exception');
  if (!el) return;
  el.textContent = text;
  el.dataset.tone = tone;
  el.hidden = !text;
}

// The Backlog's footer: how fresh the GitHub cache is, only once it
// has been fetched (before that the empty state says so).
function renderBacklogFoot(body, ghLoaded) {
  const foot = els.boardColumns.querySelector('.board-lane-foot[data-col="backlog"]');
  if (!foot) return;
  const ago = ghLoaded ? agoText(body.github.fetched_at) : '';
  foot.hidden = !ago;
  foot.innerHTML = ago ? icon('globe') + '<span>GitHub · updated ' + ago + '</span>' : '';
}

// The page header (the header rule): only the exceptions — "N
// questions" (the chief's, unanswered), "N needs you" (Your turn) and
// "N failing" (failed or stuck jobs), two at most. The exceptions are global
// on purpose, whatever the project filter narrows the lanes to: they are the
// Board tab badge's sum, which every tab shows and no filter touches, and a
// job carries no project to filter by. The plain totals shown with nothing
// wrong count what the filter shows. A count that could not be read is said,
// never shown as zero: an unreadable plan adds no question part.
function renderBoardHead(body, ghLoaded, liveRead, visible) {
  const columns = body.columns || {};
  const sessions = function (key) {
    return (columns[key] || []).filter(function (c) { return !isOffBoard(c); }).length;
  };
  const questions = openQuestionCount(state.chiefPlan);
  const yours = sessions('your_turn') + (ownerNeedsCount(body) || 0);
  const failing = (columns.other || []).filter(isFailing).length;
  const exceptions = [];
  if (questions) exceptions.push({ text: plural(questions, 'question', 'questions'), short: questions + ' Q', tone: 'attention' });
  if (yours) exceptions.push({ text: yours + ' needs you', short: yours + ' you', tone: 'attention' });
  if (failing) exceptions.push({ text: failing + ' failing', short: failing + ' fail', tone: 'danger' });
  const live = visible.your_turn.length + visible.claude_turn.length;
  // "1 of 2 on Neon" says both counts and still reads whole at phone width.
  const neon = neonCount(visible.your_turn.concat(visible.claude_turn));
  const sessionsTotal = liveRead || live ? plural(live, 'session', 'sessions') : 'sessions unknown';
  const totals = [neon ? neon + ' of ' + live + ' on Neon' : sessionsTotal];
  if (ghLoaded) totals.push(plural(visible.backlog.length, 'issue', 'issues'));
  renderFittedHeadStatus(els.boardHeadStatus, exceptions, totals.join(' · '));
}


// Each lane's cards as drawn: managed sessions (Telegram, the chief) leave the
// columns, and the project filter narrows the rest.
function visibleCards(columns) {
  const repoFilter = boardRepoFilter();
  const visible = {};
  COLUMNS.forEach(function (col) {
    visible[col.key] = (columns[col.key] || []).filter(function (card) {
      return !isOffBoard(card) && matchesRepoFilter(card, repoFilter);
    });
  });
  return visible;
}

// The drawn card whose drawer is open, else null. An open drawer whose card
// is gone (session ended) or filtered out has nothing to render into;
// collapse it rather than hold an expanded id no card matches.
function expandedCardIn(visible, body) {
  if (!state.boardExpanded) return null;
  let expandedCard = null;
  COLUMNS.forEach(function (col) {
    expandedCard = expandedCard || visible[col.key].find(function (c) {
      return c.session_id === state.boardExpanded;
    }) || null;
  });
  if (body && !expandedCard) state.boardExpanded = null;
  return expandedCard;
}

// A drawer opened from outside its section — the ?board= deep link, a chief
// chat send — unfolds that section once. After that the section's open
// state is the user's again: the poll never re-opens one they folded.
function revealDrawerSection(visible, expandedCard) {
  if (!expandedCard) {
    revealedDrawer = null;
    return;
  }
  if (revealedDrawer === state.boardExpanded) return;
  revealedDrawer = state.boardExpanded;
  const home = COLUMNS.find(function (col) {
    return visible[col.key].indexOf(expandedCard) !== -1;
  });
  const section = home && els[home.section];
  if (section) section.open = true;
  // A finished card's drawer opens inside the folded Finished group.
  if (home && home.key === 'claude_turn' && isFinishedCard(expandedCard)) {
    const group = els.boardColumns.querySelector('details.board-finished');
    if (group) group.open = true;
  }
}

// The server flags a Claude's turn card `finished` (src/board/__init__.py): a
// session with nothing left to do. A card without the flag, from an older
// server, stays in the lane.
export function isFinishedCard(card) {
  return card.finished === true;
}

// Claude's turn's folded Finished group: shut until opened (its markup has no
// `open`, and the poll never sets it), with its own count. It is a list of
// its own, so a card's drawer keeps its node here as it does in the lane.
function renderFinishedGroup(cards, openItem) {
  const group = els.boardColumns.querySelector('details.board-finished');
  const list = group && group.querySelector('.board-list');
  if (!list) return;
  group.hidden = cards.length === 0;
  group.querySelector('.board-finished-count').textContent = String(cards.length);
  placeChildren(list, cards.map(function (card) { return renderSessionCard(card, openItem); }));
}

// One lane: its section's count and flags, its rows, its empty state.
// `extra` is rows drawn outside the lane's list: Your turn's owner checks.
function renderLane(col, allCards, openItem, body, ghLoaded, liveRead, extra) {
  // Claude's turn counts the sessions that are doing or about to do work; the
  // finished ones sit in a folded group under it, outside the count.
  const finished = col.key === 'claude_turn' ? allCards.filter(isFinishedCard) : [];
  const cards = finished.length ? allCards.filter(function (c) { return !isFinishedCard(c); }) : allCards;
  // The Backlog grouped by bucket: every open issue sits in one bucket and
  // counts, the folded ones (umbrellas, records, dormant) included.
  const grouped = col.key === 'backlog' && hasBuckets(cards);
  const total = cards.length + (extra || 0);
  // A live column can still hold external cards (hook state + fresh
  // transcript) with the session-host down; those make a real lower bound,
  // so only an empty one reads as unknown.
  const unknown = (col.gh === 'all' && !ghLoaded)
    || (col.live && !liveRead && total + finished.length === 0);
  const shown = unknown ? '—' : String(total);
  const section = els[col.section];
  if (section) {
    const count = section.querySelector('.board-count');
    if (count) count.textContent = shown;
    section.classList.toggle('attention', col.key === 'your_turn' && total > 0);
    // At the wide query an empty lane is a one-line strip.
    // Done with earlier days under it is a lane, not a strip.
    section.classList.toggle('is-empty',
      total + finished.length === 0 && !(col.key === 'done' && doneEarlierLoaded()));
    // PRs and jobs, folded, says what is wrong instead of its count.
    if (col.key === 'other') {
      const failing = cards.filter(isFailing).length;
      setLaneException(section, failing ? failing + ' failing' : '', 'danger');
    }
    // The Backlog, folded, says how much is in no plan: the chief keeps it at zero.
    if (col.key === 'backlog') {
      const loose = grouped ? notPlannedCount(cards) : 0;
      setLaneException(section, loose ? loose + ' not planned' : '', 'attention');
    }
  }
  const list = els.boardColumns.querySelector('.board-list[data-col="' + col.key + '"]');
  const empty = els.boardColumns.querySelector('.board-empty[data-col="' + col.key + '"]');
  if (!list) return;
  if (col.key === 'claude_turn') renderFinishedGroup(finished, openItem);
  placeChildren(list, grouped ? bucketNodes(cards, body, renderIssueCard) : cards.map(function (card) {
    return renderCard(col.key, card, openItem);
  }));
  if (!empty) return;
  // The canonical empty-state block: a muted glyph over the one-line
  // reason, instead of a bare sentence in a dashed box. `empty` stays the
  // hidden/shown container the poll toggles, so nothing else about the
  // column changes. Rebuilt only when its words change: the 5 s poll would
  // otherwise replace the action button under a keyboard user's focus.
  const text = emptyText(col, body, ghLoaded, liveRead);
  const action = emptyAction(col, liveRead);
  const sig = text + '|' + action.actionLabel;
  if (empty.dataset.sig !== sig) {
    empty.dataset.sig = sig;
    empty.replaceChildren(emptyStateEl(col.glyph, text, action));
    if (action.actionLabel === 'Refresh') {
      empty.querySelector('.empty-state-action').classList.add('board-refresh-action');
      // A rebuild mid-refresh must not draw an idle twin of the busy header button.
      if (refreshInFlight) markRefreshBusy(true);
    }
  }
  empty.hidden = total > 0 || finished.length > 0;
}

export function renderBoard() {
  const body = state.board;
  const visible = visibleCards((body && body.columns) || {});
  const expandedCard = expandedCardIn(visible, body);
  // The poll keeps running with a drawer open, so a render that still
  // shows the same drawer keeps its node — reply text, focus, a live mic and
  // the chief exchange poll all live on it.
  const openItem = openDrawerItem(expandedCard);
  const activeEl = openItem && openItem.contains(document.activeElement)
    ? document.activeElement : null;
  syncDrawerLifecycle(openItem);
  if (!body || !els.boardColumns) return;
  const ghLoaded = ghFetched(body);
  const liveRead = liveSessionsRead(body);

  revealDrawerSection(visible, expandedCard);
  prunePlanGates(visible.your_turn.concat(visible.claude_turn));
  prunePermissionGates(visible.your_turn.concat(visible.claude_turn));
  const owner = renderOwnerChecks(body, openOwnerAnswersAt);
  COLUMNS.forEach(function (col) {
    renderLane(col, visible[col.key], openItem, body, ghLoaded, liveRead,
      col.key === 'your_turn' ? owner : 0);
  });
  renderDigest(body, liveRead);
  sizeLaneGrid(els.boardColumns);

  // A card that changed column moved its kept <li> between lists, which
  // blurs; hand the focus back.
  if (activeEl && document.activeElement !== activeEl && activeEl.isConnected) {
    activeEl.focus({ preventScroll: true });
  }

  // The open Backlog kebab's row is gone (issue closed, filtered out).
  issueMenu.endRender();
  // A kept drawer keeps its menu; one rebuilt re-attached it; none, ends it.
  endDrawerRender(openItem);
  renderBacklogFoot(body, ghLoaded);
  renderDoneEarlier(ghLoaded);
  renderChiefPlan(body, liveRead);
  renderIdeas(body, liveRead);
  renderStatusLine(body);
  renderBoardHead(body, ghLoaded, liveRead, visible);
  renderBoardBadge();
  syncFoldAll(els.boardFoldAll, els.boardColumns);
  // Keep the lane toolbar's project list in step with a project list that
  // may land after the first render (/api/apps).
  syncDispatchBar();
  countShown(els.boardColumns);
}

// ----------------------------------------------------------------- fetch

// One Board read in flight per page: the poll, a visit and a retry share it.
export const fetchBoard = singleFlight(readBoard);

async function readBoard() {
  // Self-gate: costs nothing while another tab is up (pattern: fetchJobs).
  // No drawer gate: the chief chat keeps a drawer open for hours, and
  // pausing on it froze the whole Board silently. renderBoard() keeps the
  // open drawer's node instead, so a poll can't wipe a reply being typed.
  if (state.tab !== 'board') return;
  if (!state.board) setAsyncState(els.boardFetchState, 'loading', { message: 'Reading the Board…' });
  // The lanes' markup counts read 0: hidden until a Board has been read.
  if (!state.board && els.boardColumns) els.boardColumns.hidden = true;
  const editSeq = boardEditSeq;
  // The chief's plan rides the same poll. Its failure is the card's
  // own quiet note, never the Board's error.
  let board, plan;
  try {
    // A visible page's poll is a view: the server keeps the GitHub cache
    // within its TTL for every open tab at once. A hidden page never asks.
    [board, plan] = await Promise.all([
      budgetedJsonApi('/api/board', document.hidden ? undefined : { headers: { 'X-Board-View': '1' } }),
      budgetedJsonApi('/api/board/chief-plan').catch(function () { return { state: 'unavailable' }; }),
    ]);
  } catch (exc) {
    // A failed first read replaces the lanes, which would only show zeros;
    // a later one keeps them under a stale line.
    failedFetchState(els.boardFetchState, !!state.board, state.boardFetchedAt,
      'the Board', function () { fetchBoard().catch(function () {}); });
    if (els.boardColumns) els.boardColumns.hidden = !state.board;
    throw exc;
  }
  // Read before a rename landed: it would put the old title back.
  if (editSeq !== boardEditSeq) return;
  showBoard(board, plan, Date.now());
  // The digest is read on the server: a saved copy would flash a dismissed card.
  saveSnapshot('board', { board: Object.assign({}, board, { digest: null }), plan: plan });
  pollIdeas();
  pollPlaybooks();
  pollJournal();
  pollWorktrees();
}

function showBoard(board, plan, fetchedAt) {
  setAsyncState(els.boardFetchState, 'ready');
  if (els.boardColumns) els.boardColumns.hidden = false;
  [state.board, state.boardFetchedAt, state.chiefPlan] = [board, fetchedAt, plan];
  renderBoard();
}

// First paint, before any request: the Board this device last saw (every live
// read rewrites it). A failed live read keeps it under a stale line.
export function paintLastKnownBoard() {
  const snap = readSnapshot('board');
  if (snap && snap.body.board) showBoard(snap.body.board, snap.body.plan || { state: 'unavailable' }, snap.at);
}

// main.js reaches the deep link through this view module.
export { openBoardCard } from './board/deep-link.js';

// Every control that starts the GitHub refresh (the header Refresh and the
// empty Backlog/Done lanes' Refresh) shows the one in-flight state together:
// runBusy marks the tapped one, the rest follow here.
function markRefreshBusy(busy) {
  document.querySelectorAll('#boardRefresh, .board-refresh-action').forEach(function (btn) {
    if (busy) btn.setAttribute('aria-busy', 'true');
    else btn.removeAttribute('aria-busy');
  });
}

// `button` is the control that was tapped. A tap while a refresh runs does
// nothing: no second POST and no second toast.
function refreshGithub(button) {
  if (refreshInFlight) return Promise.resolve({ ok: false, ignored: true });
  refreshInFlight = true;
  return runBusy(button, async function () {
    markRefreshBusy(true);
    try {
      const github = await jsonApi('/api/board/github/refresh', { method: 'POST' });
      // The cache is re-read even when the fetch failed, so the lanes show
      // what the failed fetch left behind.
      await fetchBoard.fresh();
      if (github && github.error) throw new Error(github.error);
    } finally {
      refreshInFlight = false;
      markRefreshBusy(false);
    }
  }, { start: 'Refreshing GitHub…', done: 'Up to date', fail: 'GitHub refresh failed' });
}

// --------------------------------------------------------- column sections

export const DESKTOP_BOARD = '(min-width: 700px) and (pointer: fine)';

// The desktop grid is a kanban at a glance, so all five sections start open
// there; the phone keeps the markup's default (the two live columns open).
// Boot only — after that a section's open state is the user's.
function openDesktopColumns() {
  if (!window.matchMedia || !window.matchMedia(DESKTOP_BOARD).matches) return;
  COLUMNS.forEach(function (col) {
    const section = els[col.section];
    if (section) section.open = true;
  });
}

// ------------------------------------------------------------------ wire

export function wireBoard() {
  if (!els.tabBoard) return;
  els.tabBoard.addEventListener('click', function () {
    syncDispatchBar();
    // The poll's view header lets the server refresh a stale cache.
    fetchBoard().catch(function () {});
  });
  wireDispatch();
  wireChiefAnswers();
  wireIdeas();
  wirePlaybooks();
  wireJournal();
  wireDigest();
  openDesktopColumns();
  watchLaneGrid(els.boardColumns);
  wireFoldAll(els.boardFoldAll, els.boardColumns);
  els.boardRefresh.addEventListener('click', function () { refreshGithub(els.boardRefresh); });
}
