/* Shared singletons: app state, DOM-element references, constants.
 *
 * State (mutable):
 *   state.tab          — 'claude' | 'apps'
 *   state.config       — /api/config payload (claude flags + scan paths)
 *   state.apps         — array from /api/apps (each entry carries its own .health)
 *   state.agents       — array from /api/agents ({id,label,available} per agent)
 *   state.runningApps  — array from /api/apps/running (launcher-spawned apps)
 *   state.listeners    — array from /api/ports/probe; null until the first read
 *   state.sessions     — array from /api/claude-code/sessions
 *   state.pendingScan  — array from /api/apps/scan, surfaced in scan dialog
 *   state.webauthn     — { configured, enrollment_open, devices[] }
 *   state.terminal     — null when overlay closed, else { sid, ws, term, fit, onWindowResize }
 *   state.status       — /api/status payload (incl. terminal reachability)
 *   state.contextFilter — /api/context-filter payload ({mode, harnesses, stats})
 *
 * Auth: a bearer token is stored in localStorage. The page extracts it
 * from ?token=… on first load and strips it from the URL. On 401, the
 * sign-in sheet opens; password → /api/login → bearer token.
 */

export const TOKEN_KEY = 'launcher.token';
export const TT_KEY = 'launcher.tt';
export const TT_EXP_KEY = 'launcher.tt.exp';

export const TUNNEL_POLL_MS = 4000;       // refresh tunnel-kind URLs + health
export const SESSIONS_POLL_MS = 5000;     // refresh running Claude Code sessions
export const LISTENERS_POLL_MS = 5000;    // refresh port listeners
export const RUNNING_APPS_POLL_MS = 4000; // refresh launcher-spawned apps
export const JOBS_POLL_MS = 4000;         // refresh Jobs tab while it's visible
export const BOARD_POLL_MS = 5000;        // refresh Board tab while it's visible
export const WEBAUTHN_POLL_MS = 15000;
// The header's CPU reading: one poll for the whole page, foreground
// only; the server samples every 5 s, so 10 s never reads the same sample
// twice in a row by much. The retry covers the sampler's ~2 s first sample.
export const SYSTEM_LOAD_POLL_MS = 10000;
export const SYSTEM_LOAD_WARMING_RETRY_MS = 3000;
export const SYSTEM_LOAD_WARMING_MAX_RETRIES = 3;
// Git-status refresh (not tap-only): slow on
// purpose — one git run per project per tick, gated to the tabs that show
// the flags (Coding tiles, Board backlog) and to a foreground page.
export const GIT_STATUS_POLL_MS = 120000;
// The server answers a read older than its 10 s freshness window from memory
// and rescans behind it, so one re-read picks that scan up instead of leaving
// it for the next poll. It stays under 10 s so it never starts a second scan.
export const GIT_STATUS_STALE_S = 10;
export const GIT_STATUS_REREAD_MS = 8000;

export const state = {
  tab: 'claude',
  config: null,
  // /api/context-filter payload — {mode, harnesses, stats}.
  // null until the boot fetch lands.
  contextFilter: null,
  apps: [],
  // Whether a mini apps folder is configured (the Mini apps fold's gate).
  miniAppsEnabled: false,
  // Coding agents — overwritten by /api/agents at boot. The fallback
  // keeps the Coding tab usable if that fetch fails: Claude Code is the
  // launcher's core agent so it's assumed present; the other agents
  // stay disabled until detection confirms their CLI is on PATH. The
  // fullscreen flags mirror src/agents.py so a terminal opened while the
  // fetch is degraded still takes the pan-not-reflow path —
  // without them a ratatui agent would silently fall onto Claude's
  // reflow path and replay-scroll on every keyboard toggle.
  agents: [
    { id: 'claude', label: 'Claude Code', available: true, fullscreen: false },
    { id: 'codex', label: 'Codex CLI', available: false, fullscreen: true },
    { id: 'antigravity', label: 'Antigravity CLI', available: false, fullscreen: true },
    { id: 'copilot', label: 'GitHub Copilot CLI', available: false, fullscreen: true },
    { id: 'pi', label: 'Pi', available: false, fullscreen: true },
    { id: 'grok', label: 'Grok Build', available: false, fullscreen: true },
  ],
  // Is the `code` CLI on the server's PATH? Drives the enabled
  // state of the Coding row's VS Code button. Overwritten by the same
  // /api/agents boot fetch as `agents`; conservative `false` until it lands,
  // matching how a not-yet-detected agent renders — a button that greys in
  // for a moment beats one that offers a launch the server would 503.
  vscodeAvailable: false,
  runningApps: [],
  // Every port listener on this PC: the Other ports sheet and its
  // row's count. null until the first probe lands, so the row can say
  // "Checking…" instead of a count it does not have.
  listeners: null,
  // Git flags for the Coding tiles + Board backlog (always-on). null only until the boot fetch lands; then a map of
  // project id → { is_git, branch, default_branch, on_default_branch,
  // dirty }, refreshed by the GIT_STATUS_POLL_MS poll while the Coding or
  // Board tab is visible. Cached: the 4-5 s tab polls re-render from this
  // map but never re-run the git check themselves.
  gitStatus: null,
  // When that map last landed (Date.now()), for the Projects card's "Git
  // checked N min ago" footer. null until the first fetch.
  gitStatusAt: null,
  // Coding-tab favorites filter. false = show all projects
  // (favorites pinned to the top); true = show only starred projects. A
  // client-side view toggle, persisted across reloads so the
  // 4 s apps poll re-renders without dropping it.
  codingFavFilter: localStorage.getItem('launcher.codingFavFilter') === '1',
  jobs: [],
  jobsLoaded: false,   // first /api/jobs answer arrived
  // Jobs-list ordering. 'next' = ascending by computed next
  // fire (imminent dailies above weeklies; manual/paused sink to the
  // bottom); 'name' = A–Z. Persisted across reloads.
  jobsSort: localStorage.getItem('launcher.jobsSort') === 'name' ? 'name' : 'next',
  // Life OS conversations ordering. 'interaction' = the
  // default: newest last-touched first, since reopening this view is
  // almost always about a conversation you were just in; 'created' =
  // the date-stamped filename order the index itself is written in.
  lifeOsConvoSort:
    localStorage.getItem('launcher.lifeOsConvoSort') === 'created'
      ? 'created' : 'interaction',
  jobsSearchQuery: '',
  jobsSearchMatches: [],
  jobRuns: {},      // job_id → array of recent runs (lazy)
  sheetJob: null,    // job_id whose sheet is open (the inline accordion before)
  selectedRun: null, // { jobId, runId } — which run's log is in the sheet
  sessions: [],
  sessionsReadAt: 0,   // when the last live list landed; 0 until one has
  // Board tab: the /api/board payload, null until the
  // tab's first fetch. The 5 s poll self-gates on the tab being visible;
  // GitHub data inside it comes from the server-side gh cache and is only
  // refreshed on demand (the ↻ button / first activation), never per poll.
  board: null,
  // When `board` last landed (Date.now()): the Board tab's nav badge counts
  // from it while it is this fresh, else from the sessions poll.
  boardFetchedAt: 0,
  // The Board's "Start with" model list, from the config. The Board view
  // loads on first open (lazy-views.js) and builds its combo from this.
  boardDispatchModelOptions: null,
  // GET /api/board/chief-plan's last answer, fetched with `board`.
  chiefPlan: null,
  // The chief's unanswered questions, fleet-wide, from the sessions poll
  // the Board tab's badge off the Board. null = unknown.
  chiefQuestions: null,
  // Owner checks still waiting on the owner (both kinds, Later and Problem
  // left out), from the same poll. null = unknown.
  ownerChecks: null,
  // Session id whose drawer is open. The board poll keeps running;
  // renderBoard() keeps this drawer's node so a reply being typed survives
  // 
  boardExpanded: null,
  // Life OS tab: skills from /api/skill-repo/skills, plus the
  // read-only content browser's current skill + loaded files.
  lifeOsSkills: [],
  lifeOsChannels: { profiles: [], problems: [], setup: null },
  // The last channels read failed: with no setup read yet, the
  // Settings header says the status could not be read.
  lifeOsChannelsFailed: false,
  // The short git sha /api/version reports, for the Settings header.
  buildSha: null,
  lifeOsRecap: null,   // /api/skill-repo/recap-status, once the tab has read it
  // How many API tokens exist (Settings › API tokens' value); null
  // until Settings first loads the list.
  apiTokenCount: null,
  // Settings › Security › Tunnels (settings/tunnels.js): non-always-on
  // tunnels up, and whether the process list was read in full.
  tunnelsOn: null,
  tunnelsKnown: false,
  // Settings › Security › Voice connector (settings/voice-connector.js): its
  // last read, null when that read failed; undefined until first read.
  voiceConnector: undefined,
  // Today's minutes on screen (Settings › Screen time's value); null
  // until read, or when the read failed.
  screenTimeToday: null,
  lifeOsBrowser: null,   // { skillId, name, files } while the browser is open
  pendingScan: [],
  webauthn: { configured: false, enrollment_open: false, devices: [] },
  terminal: null,   // { sid, ws, term, fit, onWindowResize }
  // The session overlay's open view: null while closed, else the
  // session it shows and its render mode ('terminal' | 'chat'). Distinct
  // from `terminal` above — a detached session viewed in Chat has no
  // terminal at all, and a full-control session keeps its warm terminal
  // while Chat is showing. Owned by session-overlay.js.
  sessionView: null,
  status: null,     // /api/status payload (incl. terminal reachability)
  statusAt: 0,      // when `status` was last read (ms), 0 before the first read
  // True only when this page was opened as the launcher-spawned PC mirror
  // window — i.e. via the ?terminal=<sid> deep-link (set at boot). A human's own desktop
  // browser over loopback is NOT a mirror, so
  // the connection's loopback reason alone must never flip isMirror — that
  // mis-classification made Stop & Close window.close() the user's Chrome.
  isMirrorWindow: false,
};

// ES modules are deferred — they execute after DOMContentLoaded, so
// document.getElementById is safe to call at module top level.
export const els = {
  homeHeadStatus: document.getElementById('homeHeadStatus'),
  appsHeadStatus: document.getElementById('appsHeadStatus'),
  jobsHeadStatus: document.getElementById('jobsHeadStatus'),
  lifeHeadStatus: document.getElementById('lifeHeadStatus'),
  boardHeadStatus: document.getElementById('boardHeadStatus'),
  settingsHeadStatus: document.getElementById('settingsHeadStatus'),
  tabApps: document.getElementById('tabApps'),
  tabJobs: document.getElementById('tabJobs'),
  tabBoard: document.getElementById('tabBoard'),

  boardColumns: document.getElementById('boardColumns'),
  boardStatus: document.getElementById('boardStatus'),
  boardFetchState: document.getElementById('boardFetchState'),
  boardRefresh: document.getElementById('boardRefresh'),
  boardFoldAll: document.getElementById('boardFoldAll'),
  boardColBacklog: document.getElementById('boardColBacklog'),
  boardColClaude: document.getElementById('boardColClaude'),
  boardColYours: document.getElementById('boardColYours'),
  boardColOther: document.getElementById('boardColOther'),
  boardColDone: document.getElementById('boardColDone'),
  boardChiefPlan: document.getElementById('boardChiefPlan'),
  boardDispatchRepo: document.getElementById('boardDispatchRepo'),
  boardDispatchRepoInput: document.getElementById('boardDispatchRepoInput'),
  boardDispatchRepoClear: document.getElementById('boardDispatchRepoClear'),
  boardDispatchRepoList: document.getElementById('boardDispatchRepoList'),
  boardDispatchModel: document.getElementById('boardDispatchModel'),
  chiefModelSelect: document.getElementById('chiefModelSelect'),
  chiefWorkerCap: document.getElementById('chiefWorkerCap'),
  chiefWorkerCapHelp: document.getElementById('chiefWorkerCapHelp'),
  chiefWorkerCapScopeToggle: document.getElementById('chiefWorkerCapScopeToggle'),
  chiefAnswersDialog: document.getElementById('chiefAnswersDialog'),
  chiefAnswersClose: document.getElementById('chiefAnswersClose'),
  chiefAnswersDefaults: document.getElementById('chiefAnswersDefaults'),
  chiefAnswersPicks: document.getElementById('chiefAnswersPicks'),
  chiefAnswersJobs: document.getElementById('chiefAnswersJobs'),
  chiefAnswersList: document.getElementById('chiefAnswersList'),
  chiefAnswersTitleText: document.getElementById('chiefAnswersTitleText'),
  chiefAnswersAlso: document.getElementById('chiefAnswersAlso'),
  boardAnswerAttachTemplate: document.getElementById('boardAnswerAttachTemplate'),
  chiefAnswersNote: document.getElementById('chiefAnswersNote'),
  chiefAnswersDone: document.getElementById('chiefAnswersDone'),
  chiefAnswersToast: document.getElementById('chiefAnswersToast'),

  lifeOsList: document.getElementById('lifeOsList'),
  lifeOsEmpty: document.getElementById('lifeOsEmpty'),
  lifeOsState: document.getElementById('lifeOsState'),
  lifeOsFilterInput: document.getElementById('lifeOsFilterInput'),
  lifeOsFilterClear: document.getElementById('lifeOsFilterClear'),
  lifeOsFilterEmpty: document.getElementById('lifeOsFilterEmpty'),
  lifeOsSkillsHead: document.getElementById('lifeOsSkillsHead'),
  lifeOsSkillsCount: document.getElementById('lifeOsSkillsCount'),
  lifeOsRecap:document.getElementById('lifeOsRecap'),
  lifeOsRecapList: document.getElementById('lifeOsRecapList'),
  channelChecks: document.getElementById('channelChecks'),
  channelProfileChecks: document.getElementById('channelProfileChecks'),
  channelProfilesEmpty: document.getElementById('channelProfilesEmpty'),
  channelProfileProblems: document.getElementById('channelProfileProblems'),
  channelSkills: document.getElementById('channelSkills'),
  channelBots: document.getElementById('channelBots'),
  channelBotsEmpty: document.getElementById('channelBotsEmpty'),
  channelModelSelect: document.getElementById('channelModelSelect'),
  channelBotSheet: document.getElementById('channelBotSheet'),
  channelBotSheetTitle: document.getElementById('channelBotSheetTitle'),
  botRestartBanner: document.getElementById('botRestartBanner'),
  botRestartText: document.getElementById('botRestartText'),
  botRestartRow: document.getElementById('botRestartRow'),
  botRestartBtn: document.getElementById('botRestartBtn'),
  botRestartHelp: document.getElementById('botRestartHelp'),
  botNameInput: document.getElementById('botNameInput'),
  botNameError: document.getElementById('botNameError'),
  botSkillSelect: document.getElementById('botSkillSelect'),
  botSkillError: document.getElementById('botSkillError'),
  botModelSelect: document.getElementById('botModelSelect'),
  botModelError: document.getElementById('botModelError'),
  botRelayToggle: document.getElementById('botRelayToggle'),
  botRelayError: document.getElementById('botRelayError'),
  botResumeToggle: document.getElementById('botResumeToggle'),
  botResumeHelp: document.getElementById('botResumeHelp'),
  botResumeError: document.getElementById('botResumeError'),
  botIdleSeg: document.getElementById('botIdleSeg'),
  botIdleHelp: document.getElementById('botIdleHelp'),
  botIdleError: document.getElementById('botIdleError'),
  botStatus: document.getElementById('botStatus'),
  lifeOsDir: document.getElementById('lifeOsDir'),
  fleetConfigDir: document.getElementById('fleetConfigDir'),
  lifeOsBrowser: document.getElementById('lifeOsBrowser'),
  lifeOsBrowserTitle: document.getElementById('lifeOsBrowserTitle'),
  lifeOsBrowserClose: document.getElementById('lifeOsBrowserClose'),
  lifeOsBrowserDone: document.getElementById('lifeOsBrowserDone'),
  lifeOsFileList: document.getElementById('lifeOsFileList'),
  lifeOsDoc: document.getElementById('lifeOsDoc'),
  lifeOsDocTitle: document.getElementById('lifeOsDocTitle'),
  lifeOsDocClose: document.getElementById('lifeOsDocClose'),
  lifeOsDocDone: document.getElementById('lifeOsDocDone'),
  lifeOsDocLinks: document.getElementById('lifeOsDocLinks'),
  lifeOsDocDelete: document.getElementById('lifeOsDocDelete'),
  lifeOsDocRename: document.getElementById('lifeOsDocRename'),
  lifeOsFileContent: document.getElementById('lifeOsFileContent'),
  lifeOsConvoScope: document.getElementById('lifeOsConvoScope'),
  lifeOsConvoScopeName: document.getElementById('lifeOsConvoScopeName'),
  lifeOsConvoGroup: document.getElementById('lifeOsConvoGroup'),
  lifeOsLiveGroup: document.getElementById('lifeOsLiveGroup'),
  lifeOsLiveList: document.getElementById('lifeOsLiveList'),
  lifeOsLiveCount: document.getElementById('lifeOsLiveCount'),
  lifeOsLiveUnknown: document.getElementById('lifeOsLiveUnknown'),
  lifeOsArchived: document.getElementById('lifeOsArchived'),
  lifeOsArchivedCount: document.getElementById('lifeOsArchivedCount'),
  lifeOsArchivedList: document.getElementById('lifeOsArchivedList'),
  lifeOsSystem: document.getElementById('lifeOsSystem'),
  lifeOsSystemCount: document.getElementById('lifeOsSystemCount'),
  lifeOsSystemList: document.getElementById('lifeOsSystemList'),
  lifeOsConvoCount: document.getElementById('lifeOsConvoCount'),
  lifeOsConvoSort: document.getElementById('lifeOsConvoSort'),
  lifeOsConvoStartNew: document.getElementById('lifeOsConvoStartNew'),
  lifeOsStartPicker: document.getElementById('lifeOsStartPicker'),
  lifeOsStartPickerClose: document.getElementById('lifeOsStartPickerClose'),
  lifeOsStartPickerDone: document.getElementById('lifeOsStartPickerDone'),
  lifeOsStartPickerList: document.getElementById('lifeOsStartPickerList'),
  lifeOsConvoList: document.getElementById('lifeOsConvoList'),
  lifeOsConvoState: document.getElementById('lifeOsConvoState'),
  lifeOsConvoSheet: document.getElementById('lifeOsConvoSheet'),
  lifeOsConvoSheetTitle: document.getElementById('lifeOsConvoSheetTitle'),
  lifeOsConvoSheetClose: document.getElementById('lifeOsConvoSheetClose'),
  lifeOsConvoSheetMenu: document.getElementById('lifeOsConvoSheetMenu'),
  lifeOsConvoSheetMeta: document.getElementById('lifeOsConvoSheetMeta'),
  lifeOsConvoSheetLive: document.getElementById('lifeOsConvoSheetLive'),
  lifeOsConvoSheetSummary: document.getElementById('lifeOsConvoSheetSummary'),
  lifeOsConvoSheetNote: document.getElementById('lifeOsConvoSheetNote'),
  lifeOsConvoSheetResume: document.getElementById('lifeOsConvoSheetResume'),
  lifeOsConvoToast: document.getElementById('lifeOsConvoToast'),
  lifeOsPaneBody: document.getElementById('lifeOsPaneBody'),
  lifeOsPaneList: document.getElementById('lifeOsPaneList'),
  lifeOsPaneState: document.getElementById('lifeOsPaneState'),
  lifeOsPaneLatest: document.getElementById('lifeOsPaneLatest'),
  lifeOsConvoViewer: document.getElementById('lifeOsConvoViewer'),
  lifeOsViewerTitle: document.getElementById('lifeOsViewerTitle'),
  lifeOsViewerClose: document.getElementById('lifeOsViewerClose'),
  lifeOsViewerDone: document.getElementById('lifeOsViewerDone'),
  lifeOsViewerBody: document.getElementById('lifeOsViewerBody'),
  lifeOsViewerList: document.getElementById('lifeOsViewerList'),
  lifeOsViewerState: document.getElementById('lifeOsViewerState'),
  lifeOsViewerLatest: document.getElementById('lifeOsViewerLatest'),

  // Chat pane of the session overlay (transcript, mode)
  chatPane: document.getElementById('chatPane'),
  chatNote: document.getElementById('chatNote'),
  sessionRings: document.getElementById('sessionRings'),
  sessionMode: document.getElementById('sessionMode'),
  sessionModeTerminal: document.getElementById('sessionModeTerminal'),
  sessionModeChat: document.getElementById('sessionModeChat'),
  transcriptBody: document.getElementById('transcriptBody'),
  transcriptOlder: document.getElementById('transcriptOlder'),
  chatLatest: document.getElementById('chatLatest'),
  transcriptList: document.getElementById('transcriptList'),
  transcriptPlanLive: document.getElementById('transcriptPlanLive'),
  transcriptResumeLive: document.getElementById('transcriptResumeLive'),
  transcriptState: document.getElementById('transcriptState'),
  chatComposeBar: document.getElementById('chatComposeBar'),
  chatQueued: document.getElementById('chatQueued'),
  chatQueuedChip: document.getElementById('chatQueuedChip'),
  chatQueuedCount: document.getElementById('chatQueuedCount'),

  // Queued messages sheet (chat/chat-pending.js)
  pendingInputDialog: document.getElementById('pendingInputDialog'),
  pendingInputClose: document.getElementById('pendingInputClose'),
  pendingInputNote: document.getElementById('pendingInputNote'),
  pendingInputList: document.getElementById('pendingInputList'),
  pendingInputEmpty: document.getElementById('pendingInputEmpty'),
  pendingInputDone: document.getElementById('pendingInputDone'),

  // Hand to chief's issue question (chief-lane/chief-lane.js)
  chiefLaneDialog: document.getElementById('chiefLaneDialog'),
  chiefLaneForm: document.getElementById('chiefLaneForm'),
  chiefLaneClose: document.getElementById('chiefLaneClose'),
  chiefLaneRepo: document.getElementById('chiefLaneRepo'),
  chiefLaneNumber: document.getElementById('chiefLaneNumber'),
  chiefLaneSubmit: document.getElementById('chiefLaneSubmit'),

  // Background tasks sheet
  bgTasksSheet: document.getElementById('bgTasksSheet'),
  bgTasksClose: document.getElementById('bgTasksClose'),
  bgTasksDone: document.getElementById('bgTasksDone'),
  bgTasksState: document.getElementById('bgTasksState'),
  bgTasksBody: document.getElementById('bgTasksBody'),
  // Lane processes sheet (sessions/lane-load.js)
  laneSheet: document.getElementById('laneSheet'),
  laneClose: document.getElementById('laneClose'),
  laneName: document.getElementById('laneName'),
  laneSummary: document.getElementById('laneSummary'),
  laneState: document.getElementById('laneState'),
  laneRows: document.getElementById('laneRows'),
  laneMore: document.getElementById('laneMore'),
  laneOpen: document.getElementById('laneOpen'),
  // Links sheet (links/links-sheet.js)
  linksSheet: document.getElementById('linksSheet'),
  linksClose: document.getElementById('linksClose'),
  linksDone: document.getElementById('linksDone'),
  snapshotSheet: document.getElementById('snapshotSheet'),
  snapshotClose: document.getElementById('snapshotClose'),
  snapshotState: document.getElementById('snapshotState'),
  snapshotSummary: document.getElementById('snapshotSummary'),
  snapshotNotes: document.getElementById('snapshotNotes'),
  snapshotSave: document.getElementById('snapshotSave'),
  linksState: document.getElementById('linksState'),
  linksBody: document.getElementById('linksBody'),
  linksGroupTemplate: document.getElementById('linksGroupTemplate'),
  // Show changes overlay
  changesOverlay: document.getElementById('changesOverlay'),
  changesClose: document.getElementById('changesClose'),
  changesMore: document.getElementById('changesMore'),
  changesTitle: document.getElementById('changesTitle'),
  changesState: document.getElementById('changesState'),
  changesList: document.getElementById('changesList'),

  jobsList: document.getElementById('jobsList'),
  jobsEmpty: document.getElementById('jobsEmpty'),
  jobsLoading: document.getElementById('jobsLoading'),
  jobsFilterEmpty: document.getElementById('jobsFilterEmpty'),
  jobsAddBtn: document.getElementById('jobsAddBtn'),
  jobsFilters: document.getElementById('jobsFilters'),
  jobsSortSheet: document.getElementById('jobsSortSheet'),
  jobsSortTabs: document.getElementById('jobsSortTabs'),
  jobsSortSheetClose: document.getElementById('jobsSortSheetClose'),
  jobsSortSheetClear: document.getElementById('jobsSortSheetClear'),
  jobsSortSheetDone: document.getElementById('jobsSortSheetDone'),
  jobsSearchInput: document.getElementById('jobsSearchInput'),
  jobsNextUpList: document.getElementById('jobsNextUpList'),
  jobsNextUpState: document.getElementById('jobsNextUpState'),
  jobsAgendaOpen: document.getElementById('jobsAgendaOpen'),
  jobsAgendaSheet: document.getElementById('jobsAgendaSheet'),
  jobsAgendaSheetClose: document.getElementById('jobsAgendaSheetClose'),
  jobsAgendaSheetDone: document.getElementById('jobsAgendaSheetDone'),
  jobsAgendaBody: document.getElementById('jobsAgendaBody'),
  jobSheet: document.getElementById('jobSheet'),
  jobSheetTitle: document.getElementById('jobSheetTitle'),
  jobSheetBody: document.getElementById('jobSheetBody'),
  jobSheetClose: document.getElementById('jobSheetClose'),
  jobSheetRun: document.getElementById('jobSheetRun'),
  jobDialog: document.getElementById('jobDialog'),
  jobForm: document.getElementById('jobForm'),
  jobDialogTitle: document.getElementById('jobDialogTitle'),
  jobIdField: document.getElementById('jobIdField'),
  jobNameInput: document.getElementById('jobNameInput'),
  jobKindInput: document.getElementById('jobKindInput'),
  jobScriptRow: document.getElementById('jobScriptRow'),
  jobScriptInput: document.getElementById('jobScriptInput'),
  jobInlineShellFields: document.getElementById('jobInlineShellFields'),
  jobInlineExtInput: document.getElementById('jobInlineExtInput'),
  jobInlineBodyInput: document.getElementById('jobInlineBodyInput'),
  jobHttpCheckFields: document.getElementById('jobHttpCheckFields'),
  jobHttpUrlInput: document.getElementById('jobHttpUrlInput'),
  jobHttpMethodInput: document.getElementById('jobHttpMethodInput'),
  jobHttpExpectStatusInput: document.getElementById('jobHttpExpectStatusInput'),
  jobHttpTimeoutInput: document.getElementById('jobHttpTimeoutInput'),
  jobArgsRow: document.getElementById('jobArgsRow'),
  jobArgsInput: document.getElementById('jobArgsInput'),
  jobScheduleType: document.getElementById('jobScheduleType'),
  jobScheduleEveryRow: document.getElementById('jobScheduleEveryRow'),
  jobScheduleEvery: document.getElementById('jobScheduleEvery'),
  jobScheduleAtRow: document.getElementById('jobScheduleAtRow'),
  jobScheduleAt: document.getElementById('jobScheduleAt'),
  jobScheduleTimesRow: document.getElementById('jobScheduleTimesRow'),
  jobScheduleTimes: document.getElementById('jobScheduleTimes'),
  jobScheduleDayRow: document.getElementById('jobScheduleDayRow'),
  jobScheduleDay: document.getElementById('jobScheduleDay'),
  jobScheduleOnceRow: document.getElementById('jobScheduleOnceRow'),
  jobScheduleOnceAt: document.getElementById('jobScheduleOnceAt'),
  jobCooldownInput: document.getElementById('jobCooldownInput'),
  jobMutexGroupInput: document.getElementById('jobMutexGroupInput'),
  jobAlertOnFailureInput: document.getElementById('jobAlertOnFailureInput'),
  jobConfirmInput: document.getElementById('jobConfirmInput'),
  jobOnSuccessList: document.getElementById('jobOnSuccessList'),
  jobOnFailureList: document.getElementById('jobOnFailureList'),
  jobParamsList: document.getElementById('jobParamsList'),
  jobParamsAdd: document.getElementById('jobParamsAdd'),
  jobWebhookProvider: document.getElementById('jobWebhookProvider'),
  jobWebhookSecretRow: document.getElementById('jobWebhookSecretRow'),
  jobWebhookSecretInput: document.getElementById('jobWebhookSecretInput'),
  jobWebhookEventsRow: document.getElementById('jobWebhookEventsRow'),
  jobWebhookEventsInput: document.getElementById('jobWebhookEventsInput'),
  jobWebhookMappingSection: document.getElementById('jobWebhookMappingSection'),
  jobWebhookMappingList: document.getElementById('jobWebhookMappingList'),
  jobWebhookMappingAdd: document.getElementById('jobWebhookMappingAdd'),
  jobPreflightProblems: document.getElementById('jobPreflightProblems'),
  jobSaveAnyway: document.getElementById('jobSaveAnyway'),
  jobSaveBtn: document.getElementById('jobSaveBtn'),
  jobCancel: document.getElementById('jobCancel'),
  jobRunDialog: document.getElementById('jobRunDialog'),
  jobRunForm: document.getElementById('jobRunForm'),
  jobRunDialogTitle: document.getElementById('jobRunDialogTitle'),
  jobRunDialogStaleNote: document.getElementById('jobRunDialogStaleNote'),
  jobRunDialogFields: document.getElementById('jobRunDialogFields'),
  jobRunDialogDryRun: document.getElementById('jobRunDialogDryRun'),
  jobRunCancel: document.getElementById('jobRunCancel'),

  agentVisibility: document.getElementById('agentVisibility'),
  modelVisibility: document.getElementById('modelVisibility'),
  codingFavoriteAgent: document.getElementById('codingFavoriteAgent'),
  claudeModel: document.getElementById('claudeModel'),
  claudeEffort: document.getElementById('claudeEffort'),
  claudePermission: document.getElementById('claudePermission'),
  claudeVerbose: document.getElementById('claudeVerbose'),
  claudeDebug: document.getElementById('claudeDebug'),
  claudeFlagsPreview: document.getElementById('claudeFlagsPreview'),
  codexEffort: document.getElementById('codexEffort'),
  codexModel: document.getElementById('codexModel'),
  codexPermission: document.getElementById('codexPermission'),
  codexFlagsPreview: document.getElementById('codexFlagsPreview'),
  grokEffort: document.getElementById('grokEffort'),
  grokPermission: document.getElementById('grokPermission'),
  grokFlagsPreview: document.getElementById('grokFlagsPreview'),
  antigravitySkipPerms: document.getElementById('antigravitySkipPerms'),
  antigravitySandbox: document.getElementById('antigravitySandbox'),
  antigravityFlagsPreview: document.getElementById('antigravityFlagsPreview'),
  copilotSkipPerms: document.getElementById('copilotSkipPerms'),
  copilotFlagsPreview: document.getElementById('copilotFlagsPreview'),
  piModel: document.getElementById('piModel'),
  piEffort: document.getElementById('piEffort'),
  piTrust: document.getElementById('piTrust'),
  piFlagsPreview: document.getElementById('piFlagsPreview'),
  claudeList: document.getElementById('claudeList'),
  claudeFilterInput: document.getElementById('claudeFilterInput'),
  claudeFilterEmpty: document.getElementById('claudeFilterEmpty'),
  claudeEmpty: document.getElementById('claudeEmpty'),
  favFilterBtn: document.getElementById('favFilterBtn'),
  imageLightbox: document.getElementById('imageLightbox'),
  imageLightboxImage: document.getElementById('imageLightboxImage'),
  imageLightboxClose: document.getElementById('imageLightboxClose'),
  htmlViewer: document.getElementById('htmlViewer'),
  htmlViewerName: document.getElementById('htmlViewerName'),
  htmlViewerBody: document.getElementById('htmlViewerBody'),
  htmlViewerClose: document.getElementById('htmlViewerClose'),
  htmlViewerDownload: document.getElementById('htmlViewerDownload'),
  htmlViewerNote: document.getElementById('htmlViewerNote'),
  htmlViewerToast: document.getElementById('htmlViewerToast'),
  htmlViewerCopyRow: document.getElementById('htmlViewerCopyRow'),
  htmlViewerCopy: document.getElementById('htmlViewerCopy'),
  htmlViewerCopyLabel: document.getElementById('htmlViewerCopyLabel'),
  htmlViewerCopyRendered: document.getElementById('htmlViewerCopyRendered'),
  folderView: document.getElementById('folderView'),
  folderViewName: document.getElementById('folderViewName'),
  folderViewClose: document.getElementById('folderViewClose'),
  folderViewUp: document.getElementById('folderViewUp'),
  folderViewPath: document.getElementById('folderViewPath'),
  folderViewCopyBar: document.getElementById('folderViewCopyBar'),
  folderViewBody: document.getElementById('folderViewBody'),
  folderViewState: document.getElementById('folderViewState'),
  folderViewList: document.getElementById('folderViewList'),
  folderViewNote: document.getElementById('folderViewNote'),
  folderViewToast: document.getElementById('folderViewToast'),
  folderViewExplorer: document.getElementById('folderViewExplorer'),
  folderViewCopy: document.getElementById('folderViewCopy'),
  gitRefreshBtn: document.getElementById('gitRefreshBtn'),
  gitCheckedFooter: document.getElementById('gitCheckedFooter'),
  projectsSummaryMeta: document.getElementById('projectsSummaryMeta'),
  sessionsList: document.getElementById('sessionsList'),
  sessionsEmpty: document.getElementById('sessionsEmpty'),
  sessionsState: document.getElementById('sessionsState'),
  codingUsageCard: document.getElementById('codingUsageCard'),
  codingUsageMeta: document.getElementById('codingUsageMeta'),
  codingUsageFooter: document.getElementById('codingUsageFooter'),
  appsList: document.getElementById('appsList'),
  appsFilterInput: document.getElementById('appsFilterInput'),
  appsFilterEmpty: document.getElementById('appsFilterEmpty'),
  appsEmpty: document.getElementById('appsEmpty'),
  appsState: document.getElementById('appsState'),
  traysState: document.getElementById('traysState'),
  registeredTraysList: document.getElementById('registeredTraysList'),
  registeredTraysEmpty: document.getElementById('registeredTraysEmpty'),
  traysSummaryMeta: document.getElementById('traysSummaryMeta'),
  miniAppsCard: document.getElementById('miniAppsCard'),
  miniAppsList: document.getElementById('miniAppsList'),
  miniAppsEmpty: document.getElementById('miniAppsEmpty'),
  miniAppsSummaryMeta: document.getElementById('miniAppsSummaryMeta'),
  perfSummaryMeta: document.getElementById('perfSummaryMeta'),
  perfState: document.getElementById('perfState'),
  perfMeasured: document.getElementById('perfMeasured'),
  perfNone: document.getElementById('perfNone'),
  perfUnmeasured: document.getElementById('perfUnmeasured'),
  appsScanRow: document.getElementById('appsScanRow'),

  tokensList: document.getElementById('tokensList'),
  tokensEmpty: document.getElementById('tokensEmpty'),
  tokenLabelInput: document.getElementById('tokenLabelInput'),
  tokenJobSelect: document.getElementById('tokenJobSelect'),
  tokenMintBtn: document.getElementById('tokenMintBtn'),
  tokenMintResult: document.getElementById('tokenMintResult'),
  tokenMintValue: document.getElementById('tokenMintValue'),
  tokenMintUrl: document.getElementById('tokenMintUrl'),
  tokenCopyBtn: document.getElementById('tokenCopyBtn'),
  delegateTokenStatus: document.getElementById('delegateTokenStatus'),
  delegateTokenRegenBtn: document.getElementById('delegateTokenRegenBtn'),
  delegateTokenRegenLabel: document.getElementById('delegateTokenRegenLabel'),
  delegateTokenOffBtn: document.getElementById('delegateTokenOffBtn'),
  delegateTokenResult: document.getElementById('delegateTokenResult'),
  delegateTokenValue: document.getElementById('delegateTokenValue'),
  delegateTokenCopyBtn: document.getElementById('delegateTokenCopyBtn'),
  contextFilterMode: document.getElementById('contextFilterMode'),
  contextFilterHarnesses: document.getElementById('contextFilterHarnesses'),
  contextFilterStats: document.getElementById('contextFilterStats'),
  contextFilterStatsEmpty: document.getElementById('contextFilterStatsEmpty'),
  contextFilterSavedToday: document.getElementById('contextFilterSavedToday'),
  contextFilterSavedWeek: document.getElementById('contextFilterSavedWeek'),
  contextFilterSavedTotal: document.getElementById('contextFilterSavedTotal'),
  contextFilterPerAgent: document.getElementById('contextFilterPerAgent'),
  fleetScopeList: document.getElementById('fleetScopeList'),
  fleetScopeCount: document.getElementById('fleetScopeCount'),
  fleetScopeFilterWrap: document.getElementById('fleetScopeFilterWrap'),
  fleetScopeFilterHelp: document.getElementById('fleetScopeFilterHelp'),
  fleetScopeFilterInput: document.getElementById('fleetScopeFilterInput'),
  fleetScopeFilterEmpty: document.getElementById('fleetScopeFilterEmpty'),
  fleetScopeUnavailable: document.getElementById('fleetScopeUnavailable'),
  fleetScopeReason: document.getElementById('fleetScopeReason'),
  inspirationBody: document.getElementById('inspirationBody'),
  documentsSection: document.getElementById('documentsSection'),
  documentsGroup: document.getElementById('documentsGroup'),
  documentsError: document.getElementById('documentsError'),
  documentsRetry: document.getElementById('documentsRetry'),
  documentRowTemplate: document.getElementById('documentRowTemplate'),
  documentSheet: document.getElementById('documentSheet'),
  documentSheetTitle: document.getElementById('documentSheetTitle'),
  documentUpdated: document.getElementById('documentUpdated'),
  documentGithub: document.getElementById('documentGithub'),
  documentCopy: document.getElementById('documentCopy'),
  documentState: document.getElementById('documentState'),
  documentStateMessage: document.getElementById('documentStateMessage'),
  documentRetry: document.getElementById('documentRetry'),
  documentBody: document.getElementById('documentBody'),
  projectsDir: document.getElementById('projectsDir'),
  projectsIgnore: document.getElementById('projectsIgnore'),
  outboxRootsList: document.getElementById('outboxRootsList'),
  outboxRootInput: document.getElementById('outboxRootInput'),
  outboxRootAdd: document.getElementById('outboxRootAdd'),
  appsScanRoot: document.getElementById('appsScanRoot'),
  terminalHistoryLines: document.getElementById('terminalHistoryLines'),
  largeUploadMaxMb: document.getElementById('largeUploadMaxMb'),
  terminalPrivateLanToggle: document.getElementById('terminalPrivateLanToggle'),
  screenPrivateLanToggle: document.getElementById('screenPrivateLanToggle'),
  usageShows: document.getElementById('usageShows'),
  bootAutostartToggle: document.getElementById('bootAutostartToggle'),
  remotePowerGuardToggle: document.getElementById('remotePowerGuardToggle'),
  remotePowerGuardStatus: document.getElementById('remotePowerGuardStatus'),
  lidKeepAwakeRow: document.getElementById('lidKeepAwakeRow'),
  lidKeepAwakeToggle: document.getElementById('lidKeepAwakeToggle'),
  lidKeepAwakeStatus: document.getElementById('lidKeepAwakeStatus'),
  voiceRemoteHelp: document.getElementById('voiceRemoteHelp'),
  lifeOsRefreshSkillToggle: document.getElementById('lifeOsRefreshSkillToggle'),
  googleConnection: document.getElementById('googleConnection'),
  dataStructure: document.getElementById('dataStructure'),
  lifeOsCalendarCreateToggle: document.getElementById('lifeOsCalendarCreateToggle'),
  lifeOsCalendarDeleteToggle: document.getElementById('lifeOsCalendarDeleteToggle'),
  calendarsList: document.getElementById('calendarsList'),
  calendarsStatus: document.getElementById('calendarsStatus'),
  calendarsRetry: document.getElementById('calendarsRetry'),
  chiefAutoCompactToggle: document.getElementById('chiefAutoCompactToggle'),
  chiefDoorbellToggle: document.getElementById('chiefDoorbellToggle'),
  chiefAutoDrainToggle: document.getElementById('chiefAutoDrainToggle'),
  chiefJobFailuresToggle: document.getElementById('chiefJobFailuresToggle'),
  chiefCiFailuresToggle: document.getElementById('chiefCiFailuresToggle'),
  chiefJobSelfHealToggle: document.getElementById('chiefJobSelfHealToggle'),
  chiefAutopilotSelect: document.getElementById('chiefAutopilotSelect'),
  gateRemoteModeSelect: document.getElementById('gateRemoteModeSelect'),
  gateMaxLocal: document.getElementById('gateMaxLocal'),
  chiefWeeklyProposalsToggle: document.getElementById('chiefWeeklyProposalsToggle'),
  chiefAskWhenLaneFreeToggle: document.getElementById('chiefAskWhenLaneFreeToggle'),
  chiefVoiceBatchConfirmToggle: document.getElementById('chiefVoiceBatchConfirmToggle'),
  chiefTriggerLabelToggle: document.getElementById('chiefTriggerLabelToggle'),
  chiefTriggerLabelName: document.getElementById('chiefTriggerLabelName'),
  chiefTriggerCiToggle: document.getElementById('chiefTriggerCiToggle'),
  chiefTriggerScheduleToggle: document.getElementById('chiefTriggerScheduleToggle'),
  chiefTriggerSchedules: document.getElementById('chiefTriggerSchedules'),
  grokbotEnabledToggle: document.getElementById('grokbotEnabledToggle'),
  grokAutoSwitchToggle: document.getElementById('grokAutoSwitchToggle'),
  processAutoRestartToggle: document.getElementById('processAutoRestartToggle'),
  preventLockToggle: document.getElementById('preventLockToggle'),
  emailEnabledToggle: document.getElementById('emailEnabledToggle'),
  emailStatusHint: document.getElementById('emailStatusHint'),
  diagnosticsIncidents: document.getElementById('diagnosticsIncidents'),
  diagnosticsNote: document.getElementById('diagnosticsNote'),
  diagnosticsWindow: document.getElementById('diagnosticsWindow'),
  diagnosticsSave: document.getElementById('diagnosticsSave'),
  laneTrail: document.getElementById('laneTrail'),
  processAutoRestartStart: document.getElementById('processAutoRestartStart'),
  processAutoRestartEnd: document.getElementById('processAutoRestartEnd'),
  hideChannelSessionsToggle: document.getElementById('hideChannelSessionsToggle'),
  openSessionsInWindowToggle: document.getElementById('openSessionsInWindowToggle'),
  openSessionsInChatToggle: document.getElementById('openSessionsInChatToggle'),
  autostartChannelSessionsToggle: document.getElementById('autostartChannelSessionsToggle'),
  sessionsChannelSummary: document.getElementById('sessionsChannelSummary'),
  channelListDialog: document.getElementById('channelListDialog'),
  channelListRows: document.getElementById('channelListRows'),
  channelListEmpty: document.getElementById('channelListEmpty'),
  channelListClose: document.getElementById('channelListClose'),
  channelListDone: document.getElementById('channelListDone'),
  chiefAutoCompactThreshold: document.getElementById('chiefAutoCompactThreshold'),
  chiefFallbackMinutes: document.getElementById('chiefFallbackMinutes'),
  chiefLaneCompactThreshold: document.getElementById('chiefLaneCompactThreshold'),
  listenersList: document.getElementById('listenersList'),
  listenersEmpty: document.getElementById('listenersEmpty'),
  listenersState: document.getElementById('listenersState'),
  listenersBody: document.getElementById('listenersBody'),
  runningAppsState: document.getElementById('runningAppsState'),
  runningAppsList: document.getElementById('runningAppsList'),
  runningIdle: document.getElementById('runningIdle'),
  appsNowCol: document.getElementById('appsNowCol'),
  otherPortsCardBody: document.getElementById('otherPortsCardBody'),
  otherPortsRow: document.getElementById('otherPortsRow'),
  otherPortsMeta: document.getElementById('otherPortsMeta'),
  otherPortsSheet: document.getElementById('otherPortsSheet'),
  otherPortsSheetClose: document.getElementById('otherPortsSheetClose'),
  listenersCheckAgain: document.getElementById('listenersCheckAgain'),
  statusReadout: document.getElementById('statusReadout'),
  configError: document.getElementById('configError'),
  settingsConfigError: document.getElementById('settingsConfigError'),
  buildReadout: document.getElementById('buildReadout'),
  autoUpdateRow: document.getElementById('autoUpdateRow'),
  securityPasswordRow: document.getElementById('securityPasswordRow'),

  scanDialog: document.getElementById('scanDialog'),
  scanResults: document.getElementById('scanResults'),
  scanCancel: document.getElementById('scanCancel'),
  scanSave: document.getElementById('scanSave'),

  renameDialog: document.getElementById('renameDialog'),
  renameForm: document.getElementById('renameForm'),
  renameInput: document.getElementById('renameInput'),
  renameCancel: document.getElementById('renameCancel'),

  sessionRenameDialog: document.getElementById('sessionRenameDialog'),
  sessionRenameForm: document.getElementById('sessionRenameForm'),
  sessionRenameInput: document.getElementById('sessionRenameInput'),
  sessionRenameCancel: document.getElementById('sessionRenameCancel'),
  sessionRenameHeading: document.getElementById('sessionRenameHeading'),
  sessionLinkRow: document.getElementById('sessionLinkRow'),
  sessionLinkInput: document.getElementById('sessionLinkInput'),
  sessionLinkCopy: document.getElementById('sessionLinkCopy'),



  terminalOverlay: document.getElementById('terminalOverlay'),
  terminalBack: document.getElementById('terminalBack'),
  terminalTitle: document.getElementById('terminalTitle'),
  terminalModel: document.getElementById('terminalModel'),
  terminalModelLabel: document.getElementById('terminalModelLabel'),
  modelSwitchSheet: document.getElementById('modelSwitchSheet'),
  modelSwitchSheetClose: document.getElementById('modelSwitchSheetClose'),
  modelSwitchSheetDone: document.getElementById('modelSwitchSheetDone'),
  modelSwitchSheetNote: document.getElementById('modelSwitchSheetNote'),
  modelSwitchList: document.getElementById('modelSwitchList'),
  terminalHost: document.getElementById('terminalHost'),
  terminalStatus: document.getElementById('terminalStatus'),
  terminalActivity: document.getElementById('terminalActivity'),
  terminalLatest: document.getElementById('terminalLatest'),
  terminalComposeBar: document.getElementById('terminalComposeBar'),
  terminalMenu: document.getElementById('terminalMenu'),
  summaryModal: document.getElementById('summaryModal'),
  summaryModalText: document.getElementById('summaryModalText'),
  readAloudSheet: document.getElementById('readAloudSheet'),
  readAloudSheetClose: document.getElementById('readAloudSheetClose'),
  readAloudVerbatim: document.getElementById('readAloudVerbatim'),
  readAloudSummarize: document.getElementById('readAloudSummarize'),

  webauthnStatus: document.getElementById('webauthnStatus'),
  webauthnDevices: document.getElementById('webauthnDevices'),
  enrollDeviceBtn: document.getElementById('enrollDeviceBtn'),
};
