<!-- Generated from docs/ux-surfaces.yaml by scripts/ux_surface_map.py. Do not edit: change the map and re-run. -->

# UX surface map: app-launcher

Every surface a person can reach in this app, each under a stable id that its root element carries as `data-surface`. Each area has a diagram of how its surfaces connect; a rounded node is a surface in another area.

The checklist of everything a person can see and do in app-launcher: every tab, card, drill-in, menu, sheet, dialog, gesture and key, with how it is reached and what is on it.

**Keeping it true.** A change that adds, removes, renames or reshapes a user-visible surface updates its entry in this file in the same PR, adds or removes the matching `data-surface` attribute, and regenerates the page with `python scripts/ux_surface_map.py`. `scripts/ux_surface_ratchet.py` holds the markup, the JS and this file together and fails a page that is not what the file generates.

**Ids.** `<area>.<surface>`, lowercase words joined by `.` or `-`, the same form the e2e `surface(page, "<id>")` hook takes. An id never changes when a title is reworded. The vendored row menu builds its own element, so its call sites stamp the id on what `attach` returns; the vendored sign-in sheet and update banner stamp their own fixed ids.

## Ground rules

**Five tabs, one gear.** The nav is Board · Code · Life · Apps · Jobs. Settings is the gear in every page header and is not a tab. Every tab opens with the same page header: the tab's name, one context line, the CPU reading, the theme toggle and the gear.

**Layout bands** (the same markup, three placements):

| Band | Condition | Nav | Session and job detail |
| --- | --- | --- | --- |
| Phone | touch pointer | floating bottom pill, hidden while a session view is open | full-screen overlay or sheet |
| Narrow window | a mouse below 1100px, or a touch device wider than a phone | the tab bar at the top of the 772px column | full-screen overlay or sheet |
| Wide | 1100px and up with a mouse | an 80px left rail; the Board spans everything right of it | Code and Jobs become list-and-detail: the session view or the job sheet docks beside the list, and an empty pane says so |

**Where state lives.** Layout choices that belong to one device (theme, text size, folded cards, the last model picked) live in the browser. Everything else (favorites, hidden projects, launch defaults, jobs, usage choices) is saved by the server and applies on every device.

**Gating.** A feature switched off in Settings or absent on this PC removes its rows rather than greying them: the Telegram row in Sessions needs a running Telegram session, the Voice group shows only in a Remote Desktop session, the Inspiration sheet says why it is unavailable, and a usage provider switched off leaves the Usage card.

**Sheets.** Every sheet is a native `<dialog>` with a header close (✕) and one full-width primary action.

Walked 2026-11-18 against build `e6da4359`, at widths 390, 1280, themes light, dark.

## Areas

| Area | Surfaces |
|---|---|
| [Chrome](#chrome) | 11 |
| [Code tab](#code-tab) | 20 |
| [Session view](#session-view) | 20 |
| [Screen view](#screen-view) | 5 |
| [Board tab](#board-tab) | 29 |
| [Jobs tab](#jobs-tab) | 11 |
| [Apps tab](#apps-tab) | 13 |
| [Life tab](#life-tab) | 16 |
| [Settings](#settings) | 34 |
| [Gestures and keys](#gestures-and-keys) | 6 |

## Chrome

What every tab shares.

```mermaid
flowchart LR
  s0["Nav"]
  s1["Page header"]
  s2["PC load sheet"]
  s3["Confirm dialog"]
  s4["Toast"]
  s5["Settings file banner"]
  s6["New version banner"]
  s7["Sign-in sheet"]
  s10["Build readout"]
  s11["Update available toast"]
  s12["Restart sheet"]
  s58(["Board tab · Board tab"])
  s13(["Code tab · Code tab"])
  s111(["Life tab · Life tab"])
  s98(["Apps tab · Apps tab"])
  s87(["Jobs tab · Jobs tab"])
  s127(["Settings page · Settings"])
  s53(["Screen view · Screen view"])
  s19(["Session row menu · Code tab"])
  s20(["Chief row menu · Code tab"])
  s22(["Projects card · Code tab"])
  s28(["Project changed file menu · Code tab"])
  s29(["Changed files bar menu · Code tab"])
  s34(["Chat mode · Session view"])
  s35(["Session actions menu · Session view"])
  s74(["Leftover worktrees card · Board tab"])
  s78(["Playbook row menu · Board tab"])
  s85(["Drawer steer row · Board tab"])
  s86(["Drawer menu · Board tab"])
  s93(["Job row menu · Jobs tab"])
  s95(["Job sheet · Jobs tab"])
  s100(["Running app menu · Apps tab"])
  s103(["Listener menu · Apps tab"])
  s105(["App row menu · Apps tab"])
  s114(["Skill row menu · Life tab"])
  s118(["Conversation sheet · Life tab"])
  s125(["File viewer · Life tab"])
  s148(["Inspiration entry menu · Settings"])
  s0 -->|"Board"| s58
  s0 -->|"Code"| s13
  s0 -->|"Life"| s111
  s0 -->|"Apps"| s98
  s0 -->|"Jobs"| s87
  s1 -->|"CPU reading"| s2
  s1 -->|"gear"| s127
  s2 -->|"Screen"| s53
  s2 -->|"Restart on a flagged process"| s3
  s19 -->|"Restart"| s3
  s20 -->|"Restart or Stop"| s3
  s22 -->|"launching on a repo that is behind"| s3
  s28 -->|"Discard changes or Delete file"| s3
  s29 -->|"a Discard all choice"| s3
  s34 -->|"sending a message that is already queued"| s3
  s35 -->|"Stop and kill on the chief or a Telegram session"| s3
  s74 -->|"Remove"| s3
  s78 -->|"Delete"| s3
  s85 -->|"Restart"| s3
  s86 -->|"Stop"| s3
  s93 -->|"Remove"| s3
  s95 -->|"Kill stuck run"| s3
  s100 -->|"Stop"| s3
  s103 -->|"Stop process"| s3
  s105 -->|"Remove"| s3
  s114 -->|"Restart Telegram session"| s3
  s118 -->|"Delete"| s3
  s125 -->|"Delete log"| s3
  s148 -->|"Remove"| s3
```

### `chrome.nav` Nav

- **Root:** `data-surface`
- **Reach:** always on screen except while a session view is open on a phone
- **Holds:**
  - one tab per destination in the order Board, Code, Life, Apps, Jobs, each an icon over a label
  - the Board tab carries a badge counting the questions the chief waits on you for, from every tab
- **Does:** switches the pane; the tab you leave keeps its scroll and folded cards
- **Phone:** a floating pill at the bottom edge
- **Desktop:** a left rail from 1100px, the tab bar on top below it
- **Why:** the fleet navigation contract, a floating pill on the phone and a left rail on a wide window
- **Leads to:**
  - [Board tab](#boardtab-board-tab) (Board)
  - [Code tab](#codetab-code-tab) (Code)
  - [Life tab](#lifeostab-life-tab) (Life)
  - [Apps tab](#appstab-apps-tab) (Apps)
  - [Jobs tab](#jobstab-jobs-tab) (Jobs)

### `chrome.page-head` Page header

- **Root:** none — the header card is repeated at the top of every pane's own markup, so each pane's entry carries it.
- **Holds:**
  - the tab's name and icon
  - one context line that names only the exceptions in their tone colour, in a compact form when the full one does not fit
  - the CPU reading, a muted percentage that turns amber then red, or a dash when no sample was taken
  - the theme toggle
  - the Settings gear
- **Does:**
  - the CPU reading opens the PC load sheet
  - the toggle flips light and dark and remembers it on this device
  - the gear opens Settings
- **Why:** Settings left the nav so five tabs keep readable labels; the CPU reading answers "is the PC loaded" from any tab
- **Leads to:**
  - [PC load sheet](#chromecpu-sheet-pc-load-sheet) (CPU reading)
  - [Settings page](#settingspane-settings-page) (gear)

### `chrome.cpu-sheet` PC load sheet

- **Root:** `data-surface`
- **Reach:**
  - the CPU reading in any page header
  - Settings › This PC › PC load is a different sheet and holds only the night restart
- **Holds:**
  - the PC's private IP address
  - total CPU and memory used
  - the five processes holding the most private memory, by name, pid, the app when the hub labels it, and size
  - one row per physical disk the hub measures, labelled by drive letter, with busy percent, queue and read and write latency, amber when the hub says watch and red when it says alert
  - the three busiest groups of processes by name and cores used, an Everything else row so the rows add up, and a Restart action on a flagged process
  - a toast area for the result of a restart or a copy
- **Does:**
  - Copy on the IP row puts the address on the clipboard
  - the Screen button opens the Screen view of the PC
  - Done closes
- **States:**
  - a dash instead of a number when the server could not take a sample
  - Not available under Top memory users when the hub sends no readable list, never an empty section
  - no disk rows when the hub sends none, and Not confirmed on a disk the hub could not judge, never a healthy-looking row
  - Unknown instead of an address, with Copy disabled, when the PC's address could not be read
- **Leads to:**
  - [Screen view](#screenview-screen-view) (Screen)
  - [Confirm dialog](#chromeconfirm-confirm-dialog) (Restart on a flagged process)

### `chrome.confirm` Confirm dialog

- **Root:** `data-surface`
- **Reach:**
  - a destructive or sensitive action asks through it: removing an app, a job, a passkey or an inspiration entry, stopping a running app or a listener, killing a stuck run, deleting a conversation or a log, restarting a process, a bot or the chief, running a job that requires confirmation, pulling before launching on a repo that is behind, sending a message that is already queued, discarding a project's changes (the sheet names the files and any live session in that folder), removing a leftover worktree (the sheet names what is lost)
  - stopping an ordinary session does not ask; only the chief and a Telegram session do
- **Holds:**
  - a title and message worded for the action
  - an optional text field when the action needs a typed phrase
  - one full-width confirm button
- **Does:** the header close cancels
- **Why:** one dialog for every confirmation so the wording and the buttons never drift

### `chrome.toast` Toast

- **Root:** `data-surface`
- **Reach:**
  - any action that has a result to report
  - a long-press on an icon-only control shows its title as a toast
- **Holds:** one line of text
- **Why:** it sits on the body, outside the app column, so the floating nav cannot clip it on iOS

### `chrome.config-error` Settings file banner

- **Root:** `data-surface`
- **Reach:** appears by itself above every tab while the settings file cannot be read, or its session retention value is unusable
- **Holds:**
  - for an unreadable file, the file, the parse error, and that remote access is off until the file is fixed and the app restarted
  - for an unusable retention value, the file, the key, the value, and that no session files are deleted until it is fixed and the app restarted
- **States:**
  - hidden whenever the settings file reads with a usable retention value, or is not there yet
  - for an unreadable file only the PC itself sees it, since every other caller is refused outright

### `app.update-banner` New version banner

- **Root:** `data-surface`
- **Reach:** appears when the server reports a build newer than the one this page booted with
- **Holds:**
  - the text New version available
  - a Reload button
  - a dismiss button
- **Does:**
  - Reload reloads the page; only a tap does it
  - a dismissed banner stays down until the server moves to yet another build

### `shared.login` Sign-in sheet

- **Root:** `data-surface`
- **Reach:** opens by itself on the first request a device makes without a valid token
- **Holds:**
  - a password field and its one-line error
  - a Sign in button
- **States:** wrong password, locked out after repeated failures, signed in
- **Why:** the fleet's vendored sign-in; the app only calls it from the HTTP layer

### `chrome.build-footer` Build readout

- **Root:** none — the page foot, one line at the end of the column outside every tab panel.
- **Holds:** the running build and when it started
- **Does:** a tap or Enter opens the restart sheet

### `app.startup-update` Update available toast

- **Root:** `data-surface`
- **Reach:** appears at page load when the once-per-start update check found the checkout behind, or the Update automatically setting already pulled it
- **Holds:**
  - Update available with Pull and restart, or Update downloaded with Restart
  - a dismiss button
- **Does:**
  - Pull and restart pulls the checkout, then restarts the webapp and reloads once the new build is confirmed; Restart skips the pull
  - it restarts only the app, never the session-host
  - nothing restarts without that tap
  - a dismissed toast stays down until the app starts again
- **States:**
  - nothing when the checkout is up to date or the check has not finished
  - with Update automatically on, a checkout that is ahead, diverged, dirty, on another branch or unreadable says why it was not updated
  - a refused or failed pull says so and restarts nothing
  - refused without the passkey (or the PC itself), a restart already running, failed, not confirmed, timed out
- **Why:** the fleet's vendored page-foot startup-update toast; the server half is src/self_restart.py, started by the app's lifespan on the primary checkout only

### `app.restart-sheet` Restart sheet

- **Root:** `data-surface`
- **Reach:** a tap on the build readout
- **Holds:**
  - a picker, Restart app or Restart session-host
  - a status line and, after a failure, the recipe's last log lines
  - one primary action named after the picked target
- **Does:**
  - Restart app runs the repo's own tray restart, waits for the new build and reloads
  - Restart session-host first shows how many live terminal sessions it will end, and runs only on a second tap, Restart anyway
  - a failed, timed-out or unconfirmed restart says so and does not reload
- **States:** refused without the passkey (or the PC itself), a restart already running, restarted, failed, not confirmed, timed out
- **Why:** the fleet's vendored page-foot restart sheet; the app declares its two targets in app/webapp/restart_targets.py

## Code tab

```mermaid
flowchart LR
  s13["Code tab"]
  s14["Usage card"]
  s15["Usage menu"]
  s16["Usage sheet"]
  s17["History sheet"]
  s18["Sessions card"]
  s19["Session row menu"]
  s20["Chief row menu"]
  s21["Telegram sessions list"]
  s22["Projects card"]
  s23["Launch model menu"]
  s24["Launch preset menu"]
  s25["Project row menu"]
  s26["Sync all sheet"]
  s27["Changed files overlay"]
  s28["Project changed file menu"]
  s29["Changed files bar menu"]
  s30["Changed files, nothing to show"]
  s31["Changed file menu"]
  s32["Session detail, empty"]
  s0(["Nav · Chrome"])
  s33(["Session view · Session view"])
  s38(["Background tasks sheet · Session view"])
  s39(["Links sheet · Session view"])
  s36(["Rename session · Session view"])
  s3(["Confirm dialog · Chrome"])
  s139(["Chief sheet · Settings"])
  s150(["Folders sheet · Settings"])
  s136(["Launch defaults sheet · Settings"])
  s35(["Session actions menu · Session view"])
  s48(["File chip menu · Session view"])
  s74(["Leftover worktrees card · Board tab"])
  s0 -->|"Code"| s13
  s13 -->|"Usage card"| s14
  s13 -->|"Sessions card"| s18
  s13 -->|"Projects card"| s22
  s13 -->|"wide window with no session open"| s32
  s14 -->|"tap the meters"| s16
  s14 -->|"card menu"| s15
  s15 -->|"Usage details"| s16
  s15 -->|"History"| s17
  s18 -->|"tap a row"| s33
  s18 -->|"row kebab"| s19
  s18 -->|"chief kebab"| s20
  s18 -->|"Telegram row"| s21
  s18 -->|"Show projects"| s22
  s19 -->|"Terminal and Chat"| s33
  s19 -->|"Background tasks"| s38
  s19 -->|"Links"| s39
  s19 -->|"Rename"| s36
  s19 -->|"Restart"| s3
  s20 -->|"Chief settings"| s139
  s20 -->|"Restart or Stop"| s3
  s22 -->|"model picker"| s23
  s22 -->|"row kebab"| s25
  s22 -->|"Sync all"| s26
  s22 -->|"launching on a repo that is behind"| s3
  s22 -->|"Open Settings"| s150
  s23 -->|"preset picker"| s24
  s23 -->|"models and presets come from here"| s136
  s25 -->|"Show changes"| s27
  s27 -->|"nothing changed"| s30
  s27 -->|"file kebab"| s31
  s27 -->|"project file row kebab"| s28
  s27 -->|"bar kebab"| s29
  s28 -->|"Discard changes or Delete file"| s3
  s29 -->|"a Discard all choice"| s3
  s35 -->|"Changed files"| s27
  s48 -->|"Show changes"| s27
  s74 -->|"See changes"| s27
```

### `code.tab` Code tab

- **Root:** `data-surface`
- **Reach:** the Code tab, the app's default landing tab
- **Holds:**
  - the page header
  - the Usage card
  - the Sessions card
  - the Projects card
- **Does:** the cards fold; the fold survives reloads on this device
- **Desktop:** on a wide window the tab is list-and-detail, a session opens in a pane beside the list
- **Why:** the tab answers three questions in order, can I launch, what is running, what can I start
- **Leads to:**
  - [Usage card](#codeusage-usage-card) (Usage card)
  - [Sessions card](#codesessions-sessions-card) (Sessions card)
  - [Projects card](#codeprojects-projects-card) (Projects card)
  - [Session detail, empty](#codedetail-empty-session-detail-empty) (wide window with no session open)

### `code.usage` Usage card

- **Root:** `data-surface`
- **Reach:** the first card of the Code tab
- **Holds:**
  - the card summary naming the pace in its tone
  - one meter per provider that is switched on, with 5 hour and weekly bars and when they reset
  - a footer saying what the context filter saved today
  - a trailing menu button
- **Does:** a tap anywhere on the meters opens the Usage sheet
- **States:**
  - reading the quota while the first sample is pending
  - the card disappears when every provider is switched off in Settings
- **Leads to:**
  - [Usage sheet](#codeusage-sheet-usage-sheet) (tap the meters)
  - [Usage menu](#codeusage-menu-usage-menu) (card menu)

### `code.usage-menu` Usage menu

- **Root:** `data-surface`
- **Reach:** the kebab on the Usage card
- **Holds:**
  - Usage details
  - History
- **Leads to:**
  - [Usage sheet](#codeusage-sheet-usage-sheet) (Usage details)
  - [History sheet](#codehistory-sheet-history-sheet) (History)

### `code.usage-sheet` Usage sheet

- **Root:** `data-surface`
- **Reach:**
  - tap the Usage meters
  - Usage menu › Usage details
- **Holds:** the per-provider quota windows and spend in full
- **Does:** Done closes

### `code.history-sheet` History sheet

- **Root:** `data-surface`
- **Reach:** Usage menu › History
- **Holds:**
  - Day, Week and Month buckets
  - 30 days, 90 days, 6 months and Custom ranges, with From and To day fields for Custom
  - tiles and charts for lines of code, PRs merged, issues and tokens, with an In and Out switch on tokens
  - a per-repo table sortable by added lines, removed lines, PRs, opened and closed
  - the token split by agent and the age of each data source
  - a line saying when the figures were last refreshed
  - a Refresh button; a toast counts the projects while it runs and ends as a summary
- **States:**
  - answers at once from the cache however old and never refreshes on open
  - a refresh runs only on a tap of Refresh and updates the figures in place
  - a skipped project is counted in the summary; only a read that failed turns it red and names the projects
  - a figure that could not be read says so instead of showing zero

### `code.sessions` Sessions card

- **Root:** `data-surface`
- **Reach:** the second card of the Code tab
- **Holds:**
  - one row per running session with the agent's avatar and an alive badge, the title and a line of folder, model, status, age and uptime
  - the chief's row, wearing a crown, with Start while it is stopped
  - a Telegram summary row that counts the hidden channel sessions
- **Does:**
  - tap a row opens that session's view
  - each row's kebab opens its menu
- **States:**
  - empty: No sessions launched from here yet, with a Show projects button
  - the Telegram row shows only while a Telegram session runs and the hide setting is on
- **Leads to:**
  - [Session view](#terminaloverlay-session-view) (tap a row)
  - [Session row menu](#codesession-menu-session-row-menu) (row kebab)
  - [Chief row menu](#codechief-menu-chief-row-menu) (chief kebab)
  - [Telegram sessions list](#codechannel-list-telegram-sessions-list) (Telegram row)
  - [Projects card](#codeprojects-projects-card) (Show projects)

### `code.session-menu` Session row menu

- **Root:** `data-surface`
- **Reach:** the kebab on a session row
- **Holds:**
  - Terminal and Chat
  - Background tasks and Links
  - Open in new window
  - Copy path
  - Rename and Copy link
  - Restart, on a Claude session the server says can resume
  - Stop, last, behind a divider
- **Does:**
  - Copy link writes the provider's web link, or the launcher's own link when the session has none, and the toast names which, with the reason when an Antigravity session has no link
  - Restart asks first, naming the session, then quits it and resumes the same conversation in a new session in the same folder
  - Stop asks the agent to quit cleanly, then force-terminates as a fallback, with no confirm for an ordinary session
- **States:**
  - a Telegram session asks to confirm, and while Telegram sessions are hidden it cannot be stopped from here
  - a detached session, an agent other than Claude, a channel session and a session whose conversation is not known yet show no Restart
- **Leads to:**
  - [Session view](#terminaloverlay-session-view) (Terminal and Chat)
  - [Background tasks sheet](#terminalbg-tasks-sheet-background-tasks-sheet) (Background tasks)
  - [Links sheet](#terminallinks-sheet-links-sheet) (Links)
  - [Rename session](#terminalrename-dialog-rename-session) (Rename)
  - [Confirm dialog](#chromeconfirm-confirm-dialog) (Restart)

### `code.chief-menu` Chief row menu

- **Root:** `data-surface`
- **Reach:** the kebab on the chief's row
- **Holds:**
  - Resume, only while the chief is stopped
  - Restart, only while the chief runs
  - Chief settings
  - the session menu's own items
- **Does:** Restart and Stop ask the confirm dialog, since the chief is the one session a mis-tap should not take down
- **Leads to:**
  - [Chief sheet](#settingschief-chief-sheet) (Chief settings)
  - [Confirm dialog](#chromeconfirm-confirm-dialog) (Restart or Stop)

### `code.channel-list` Telegram sessions list

- **Root:** `data-surface`
- **Reach:** the Telegram summary row in the Sessions card
- **Holds:** a read-only list of the running Telegram channel sessions
- **Does:** Done closes; there is no Stop or delete here by design
- **States:** empty: No Telegram sessions are running
- **Why:** stopping a channel session cuts someone's chat off, so it is never one tap

### `code.projects` Projects card

- **Root:** `data-surface`
- **Reach:** the third card of the Code tab
- **Holds:**
  - the launch toolbar: a model picker with Detached and Resume switches, a Sync all button and a Refresh git button
  - a filter field and a favorites filter
  - one row per project with a star, the agent launch button, git chips and a kebab
  - a footer with when git was last checked
- **Does:**
  - tap an agent button launches it in the project, or the agent the picked model belongs to when that is another installed agent
  - the star pins a project to the top
  - Sync all fast-forwards every clean project that is only behind
- **States:**
  - empty: No projects found, with an Open Settings button
  - filter with no match: No projects match the filter, with a Clear filter button
- **Leads to:**
  - [Launch model menu](#codemodel-menu-launch-model-menu) (model picker)
  - [Project row menu](#codeproject-menu-project-row-menu) (row kebab)
  - [Sync all sheet](#codegit-sync-sheet-sync-all-sheet) (Sync all)
  - [Confirm dialog](#chromeconfirm-confirm-dialog) (launching on a repo that is behind)
  - [Folders sheet](#settingsfolders-folders-sheet) (Open Settings)

### `code.model-menu` Launch model menu

- **Root:** `data-surface`
- **Reach:** the model picker on the Projects card's toolbar
- **Holds:** the visible models grouped by agent, and the launch presets
- **Does:** picking one sets the model the next launch uses and closes the menu
- **Why:** the choices are Settings › Launch defaults, so launching never needs Settings
- **Leads to:**
  - [Launch preset menu](#codepreset-menu-launch-preset-menu) (preset picker)
  - [Launch defaults sheet](#settingslaunch-defaults-launch-defaults-sheet) (models and presets come from here)

### `code.preset-menu` Launch preset menu

- **Root:** `data-surface`
- **Reach:** the preset picker beside the model picker
- **Holds:** Default and each saved preset, a model with the effort it runs at

### `code.project-menu` Project row menu

- **Root:** `data-surface`
- **Reach:** the kebab on a project row
- **Holds:**
  - a Launch row per visible agent that is not the favorite
  - GitHub issues
  - Open in VS Code
  - Show changes
  - Pull, shown only when it would work
  - Open folder
- **Leads to:** [Changed files overlay](#codechanges-overlay-changed-files-overlay) (Show changes)

### `code.git-sync-sheet` Sync all sheet

- **Root:** `data-surface`
- **Reach:** the Sync all button on the Projects toolbar
- **Holds:**
  - a summary line counting what was fast-forwarded, already current, skipped and failed
  - one line per project, failures first, saying whether it was fast-forwarded, skipped and why, or failed with its error
- **Does:**
  - Done closes
  - tapping Sync all again while it runs brings the sheet back
- **States:**
  - a state line "Syncing 3 of 26 · project" while it runs, mirrored in a toast that stays when the sheet is closed
  - the report stays until Done; a run the server could not finish shows its error
  - a state line when there are no git repos

### `code.changes-overlay` Changed files overlay

- **Root:** `data-surface`
- **Reach:**
  - Project menu › Show changes
  - Session menu › Changed files
  - Board › Leftover worktrees › See changes
- **Holds:**
  - a bar with the title, a kebab (Re-read, a type filter, and on a project Discard all) and Close
  - a search field over a long session list
  - the changed and untracked files with A, M and D badges and added and removed counts
  - on a project, a kebab at the end of each file row
  - each file opens into its diff, with a switch between the diff and the whole file
- **States:**
  - empty and error states are lines in the body, not a separate screen
  - after a discard the list is read again and the Coding rows' dirty state refreshes; a refused discard leaves the list as it was and says why in a toast
- **Leads to:**
  - [Changed files, nothing to show](#codechanges-empty-changed-files-nothing-to-show) (nothing changed)
  - [Changed file menu](#codechanges-file-menu-changed-file-menu) (file kebab)
  - [Project changed file menu](#codechanges-row-menu-project-changed-file-menu) (project file row kebab)
  - [Changed files bar menu](#codechanges-bar-menu-changed-files-bar-menu) (bar kebab)

### `code.changes-row-menu` Project changed file menu

- **Root:** `data-surface`
- **Reach:** the kebab at the end of a file row in a project's Show changes
- **Holds:**
  - Discard changes, for a tracked file (back to the last commit)
  - Delete file, for an untracked or newly added file (to the Recycle Bin)
- **Leads to:** [Confirm dialog](#chromeconfirm-confirm-dialog) (Discard changes or Delete file)

### `code.changes-bar-menu` Changed files bar menu

- **Root:** `data-surface`
- **Reach:** the kebab in the bar of the Changed files overlay, on a session or a project
- **Holds:**
  - Re-read the transcript, or the working tree
  - a single choice of type, All files (the start), New only, Modified only or Deleted only; it narrows the list with the search field and the summary reads "M of N files"
  - on a project, Discard tracked changes, shown when there are untracked files too, and Discard all, untracked files included
- **States:**
  - the type choice resets when the overlay opens and survives a re-read
  - a type with no files shows the no-match block with a way back
- **Leads to:** [Confirm dialog](#chromeconfirm-confirm-dialog) (a Discard all choice)

### `code.changes-empty` Changed files, nothing to show

- **Root:** none — a state line drawn inside the Changed files overlay.
- **States:** a clean tree says so; a project that is not a git repo says so

### `code.changes-file-menu` Changed file menu

- **Root:** `data-surface`
- **Reach:** the kebab on a changed file
- **Holds:**
  - Preview
  - Copy content
  - Copy diff
  - Copy path
  - Open on PC

### `code.detail-empty` Session detail, empty

- **Root:** `data-surface`
- **Reach:** a wide window on the Code tab with no session open
- **Holds:** No session open, and A session opens here, beside the list
- **Desktop:** only on a wide window

## Session view

The full-screen overlay one session opens into, in Terminal or Chat mode, with the sheets and menus that hang off it.

```mermaid
flowchart LR
  s33["Session view"]
  s34["Chat mode"]
  s35["Session actions menu"]
  s36["Rename session"]
  s37["Switch model sheet"]
  s38["Background tasks sheet"]
  s39["Links sheet"]
  s40["Snapshot sheet"]
  s41["Attach menu"]
  s42["On-screen keys"]
  s43["Agent question card"]
  s44["Plan card"]
  s45["Waiting plan panel"]
  s46["Resume a session card"]
  s47["Queued messages sheet"]
  s48["File chip menu"]
  s49["Folder view"]
  s50["Image lightbox"]
  s51["HTML viewer"]
  s52["Reply summary"]
  s18(["Sessions card · Code tab"])
  s19(["Session row menu · Code tab"])
  s3(["Confirm dialog · Chrome"])
  s27(["Changed files overlay · Code tab"])
  s84(["Session drawer · Board tab"])
  s18 -->|"tap a row"| s33
  s19 -->|"Terminal and Chat"| s33
  s19 -->|"Background tasks"| s38
  s19 -->|"Links"| s39
  s19 -->|"Rename"| s36
  s33 -->|"Chat mode"| s34
  s33 -->|"actions menu"| s35
  s33 -->|"model chip"| s37
  s33 -->|"composer attach"| s41
  s33 -->|"composer keys"| s42
  s34 -->|"an agent question"| s43
  s34 -->|"a plan for approval"| s44
  s34 -->|"/resume"| s46
  s34 -->|"queued chip"| s47
  s34 -->|"tap an image"| s50
  s34 -->|"tap a file chip"| s48
  s34 -->|"tap a folder chip"| s49
  s34 -->|"tap an HTML file"| s51
  s34 -->|"Summarize and read"| s52
  s34 -->|"sending a message that is already queued"| s3
  s35 -->|"Rename"| s36
  s35 -->|"Download snapshot"| s40
  s35 -->|"Changed files"| s27
  s35 -->|"Background tasks"| s38
  s35 -->|"Links"| s39
  s35 -->|"Summarize and read"| s52
  s35 -->|"Stop and kill on the chief or a Telegram session"| s3
  s44 -->|"a plan waiting for you"| s45
  s48 -->|"Open an image"| s50
  s48 -->|"Open a text, Markdown or HTML file"| s51
  s48 -->|"Show changes"| s27
  s49 -->|"Open a file or image"| s51
  s84 -->|"Chat or Terminal"| s33
```

### `terminal.overlay` Session view

- **Root:** `data-surface`
- **Reach:**
  - tap a session row in Code › Sessions
  - the session menu's Terminal and Chat items
  - a session drawer's Open on the Board
  - a link that carries a session id
- **Holds:**
  - a bar with Back, the title, the model chip, the context ring, a Terminal and Chat switch and the actions menu; on a phone the title has its own row above the rest, one line, ellipsized when long
  - the Chat pane or the terminal, one at a time
  - the composer under either
  - a status strip with the terminal's state and activity
- **Does:**
  - Back closes the view
  - the switch changes mode and remembers it per session
  - the title and the model chip follow the session while the view is open, in either mode
  - a tap on the context ring toasts how full the window is; a Claude or Antigravity session always shows the ring with its percentage beside it, or a dash and the reason while the number is unknown
  - the terminal takes more rows when its box grows; a full-screen agent pans up when it shrinks, as does the PC mirror window
  - opening or returning to the terminal re-fits it to this screen when another device on the same session had resized it
  - a phone takes the terminal's size back when a desktop browser on the same session changed it, so its screen never stays garbled
- **Phone:** full screen, and the floating nav hides while it is open
- **Desktop:** on a wide window it docks in the pane beside the session list
- **Why:** one overlay with two modes so a session never needs two places to answer
- **Leads to:**
  - [Chat mode](#chatoverlay-chat-mode) (Chat mode)
  - [Session actions menu](#terminalsession-menu-session-actions-menu) (actions menu)
  - [Switch model sheet](#terminalmodel-sheet-switch-model-sheet) (model chip)
  - [Attach menu](#terminalattach-menu-attach-menu) (composer attach)
  - [On-screen keys](#terminalkeys-popover-on-screen-keys) (composer keys)

### `chat.overlay` Chat mode

- **Root:** `data-surface`
- **Reach:**
  - the Chat side of the switch in the session view
  - a session opened with Open a session in Chat on in Settings
- **Holds:**
  - the transcript as a list of your prompts and the agent's replies, with tool calls and thinking folded into one step line per run (an Antigravity run splits at each planner thought)
  - each message's time, the clock today, Yesterday and the clock, else the date
  - a Load older button at the top and a Latest pill when scrolled away from the end
  - the live panels for a waiting plan and for the resume picker
  - a note for a detached session that has no terminal
  - a chip counting queued messages, and the composer
- **Does:**
  - tap a file chip opens its menu (Open, Download, Show changes for an edited file, Copy path)
  - tap a folder chip opens the folder view
  - tap an image opens the lightbox
  - hover or long-press a message's time shows its full date and time
- **States:**
  - empty, loading and failed transcript are one status line each
  - a detached session says delivery is typed into the PC console and not confirmed
- **Leads to:**
  - [Agent question card](#chatquestion-card-agent-question-card) (an agent question)
  - [Plan card](#chatplan-card-plan-card) (a plan for approval)
  - [Resume a session card](#chatresume-card-resume-a-session-card) (/resume)
  - [Queued messages sheet](#chatpending-sheet-queued-messages-sheet) (queued chip)
  - [Image lightbox](#chatlightbox-image-lightbox) (tap an image)
  - [File chip menu](#chatfile-menu-file-chip-menu) (tap a file chip)
  - [Folder view](#chatfolder-view-folder-view) (tap a folder chip)
  - [HTML viewer](#chathtml-viewer-html-viewer) (tap an HTML file)
  - [Reply summary](#readbacksummary-modal-reply-summary) (Summarize and read)
  - [Confirm dialog](#chromeconfirm-confirm-dialog) (sending a message that is already queued)

### `terminal.session-menu` Session actions menu

- **Root:** `data-surface`
- **Reach:** the actions button in the session view's bar
- **Holds:**
  - Rename and Copy link
  - Download snapshot, where the agent has a transcript
  - Changed files, Background tasks and Links where the agent supports them
  - in Chat mode, Hide or Show steps, Hide or Show automatic, Load new and Reload
  - Compact, for a Claude session
  - Read aloud and Summarize and read
  - Stop and kill, last, behind a divider
- **Does:**
  - Compact sends /compact through the same verified route as Send
  - Stop and kill ends the session at once and closes the view, asking the confirm dialog only for the chief and for a Telegram session
- **Leads to:**
  - [Rename session](#terminalrename-dialog-rename-session) (Rename)
  - [Snapshot sheet](#terminalsnapshot-sheet-snapshot-sheet) (Download snapshot)
  - [Changed files overlay](#codechanges-overlay-changed-files-overlay) (Changed files)
  - [Background tasks sheet](#terminalbg-tasks-sheet-background-tasks-sheet) (Background tasks)
  - [Links sheet](#terminallinks-sheet-links-sheet) (Links)
  - [Reply summary](#readbacksummary-modal-reply-summary) (Summarize and read)
  - [Confirm dialog](#chromeconfirm-confirm-dialog) (Stop and kill on the chief or a Telegram session)

### `terminal.rename-dialog` Rename session

- **Root:** `data-surface`
- **Reach:** Rename in either session menu
- **Holds:**
  - a name field that says Leave blank for the automatic title
  - a read-only link field with a Copy link button, shown for a session that has a shareable link
- **Does:** Save stores the name and shows it in the list, the Board and the bar
- **States:** an Antigravity session with no remote link says Not available yet, and its tooltip says why

### `terminal.model-sheet` Switch model sheet

- **Root:** `data-surface`
- **Reach:** the model chip in the session view's bar, shown for an agent that has an in-session switch
- **Holds:**
  - a note saying what a switch does for that agent
  - one row per model the agent offers
- **Does:**
  - a pick is refused at once when the session cannot switch; otherwise it is accepted at once, the chip shows it under way, and the server types the agent's own /model for this session only and waits for the change
  - Done closes
- **States:**
  - a switch under way, the same after a reload, and never shown as done before the agent reported the model
  - a switch the server could not confirm leaves the old model showing and says why
  - opened before the app's settings have loaded, it says Loading models and lists none until they do

### `terminal.bg-tasks-sheet` Background tasks sheet

- **Root:** `data-surface`
- **Reach:** Background tasks in the session menus
- **Holds:**
  - the tasks a Claude session launched in the background, Running first with elapsed time, then Finished with status
  - each task opens its end-of-output tail
- **States:** a state line for loading, empty and failed

### `terminal.links-sheet` Links sheet

- **Root:** `data-surface`
- **Reach:** Links in the session menus
- **Holds:** every artifact and URL the transcript mentioned, in folding groups with a count each
- **States:** a state line for loading, empty and failed

### `terminal.snapshot-sheet` Snapshot sheet

- **Root:** `data-surface`
- **Reach:** Download snapshot in the session menu, in both modes
- **Holds:**
  - a line saying what the file holds, then its name, message count and size, and anything that could not be read
  - Save snapshot, off until the file is built
- **Does:** Save snapshot saves one HTML file on this device, with the conversation as Chat and as terminal text, a header and a link back to the session
- **States:** a state line while reading the transcript, and for empty and failed, with a retry

### `terminal.attach-menu` Attach menu

- **Root:** `data-surface`
- **Reach:** the attach button in any composer
- **Holds:**
  - Photo
  - Extract text (OCR), hidden when photo-ocr is not configured
  - Attach file (to context)
  - Attach large file (not read)
- **Does:**
  - each opens the device's picker, and the result stages in the composer
  - an attach that works adds its path to the message and shows no toast; a failed or cancelled one says so in a toast

### `terminal.keys-popover` On-screen keys

- **Root:** `data-surface`
- **Reach:** the keys button in the terminal composer
- **Holds:** arrows, Tab, Esc, Space and Ctrl and Alt modifiers
- **Does:**
  - the popover stays open across taps so several keys can be sent in a row
  - Ctrl C delivers exactly one interrupt byte

### `chat.question-card` Agent question card

- **Root:** `data-surface`
- **Reach:** the agent called AskUserQuestion (Claude Code), ask_question (Antigravity) or ask_user (Copilot CLI)
- **Holds:**
  - the question with its numbered options and a typed answer field, with a dictation mic on each question's field when dictation is on
  - a Recommended tag on the option the agent recommends
  - a Skip button on each Antigravity question
  - a Submit answers button for a multi-choice or several-question call
  - a Copilot form's message above its fields, one question per field; a text or number field has only the typed answer field
- **Does:**
  - tapping an option answers a single-choice question at once
  - Skip passes over a question; on a lone single-choice question it sends at once
  - a mic dictates into its own question's field only, as on the Board answer sheet; sending waits while a take is still transcribing
  - the card locks until the agent's answer lands in the transcript, then shows what was picked
- **States:** an older question is plain history with nothing to tap, as is every card in the Life conversation viewer

### `chat.plan-card` Plan card

- **Root:** `data-surface`
- **Reach:** the agent called ExitPlanMode
- **Holds:**
  - the plan rendered as markdown
  - how it was answered: Approved, Sent back with feedback, Not approved or Never shown
- **Leads to:** [Waiting plan panel](#chatplan-panel-waiting-plan-panel) (a plan waiting for you)

### `chat.plan-panel` Waiting plan panel

- **Root:** `data-surface`
- **Reach:** a full-control session whose terminal shows the plan picker
- **Holds:**
  - the picker's options exactly as the terminal lists them, with the plan itself when the transcript does not show it yet
  - a field to say what should change and a Send back button
- **Does:**
  - a Yes option approves
  - it re-reads the screen before typing and sends nothing if the option number no longer carries the label you tapped
- **States:** a detached session says to answer in the PC console

### `chat.resume-card` Resume a session card

- **Root:** `data-surface`
- **Reach:**
  - the terminal shows the agent's own /resume picker
  - typing /resume in the Chat composer, which then sends nothing to the terminal
- **Holds:**
  - a search field and the project's earlier sessions as a list
  - a close button
- **States:** Loading, No sessions to resume in this project yet, and No session matches the search

### `chat.pending-sheet` Queued messages sheet

- **Root:** `data-surface`
- **Reach:** the queued chip above the Chat composer
- **Holds:** the messages waiting for the agent, in order
- **Does:** Done closes

### `chat.file-menu` File chip menu

- **Root:** `data-surface`
- **Reach:** tap a file chip in a reply, for a file the session edited or a path under the session's folder, a worktree of it, a scratch folder or the machine's temp folder
- **Holds:**
  - the file's full path, or why it can't be opened, as the header
  - Open, for an image, PDF, text, Markdown or HTML file
  - Download
  - Show changes, only for a file the session edited
  - Copy path
- **Does:** read-only; nothing here writes, renames or deletes
- **States:**
  - a path out of reach, missing or secret shows a muted chip; its menu greys Open and Download and says why
  - for a path the Open files anywhere setting would open, the reason names that setting
  - an edited file out of reach, missing or secret keeps its chip; its menu greys Open and Download and says why
  - open, it stays open while the Chat refreshes live, and closes if its chip leaves the page
- **Leads to:**
  - [Image lightbox](#chatlightbox-image-lightbox) (Open an image)
  - [HTML viewer](#chathtml-viewer-html-viewer) (Open a text, Markdown or HTML file)
  - [Changed files overlay](#codechanges-overlay-changed-files-overlay) (Show changes)

### `chat.folder-view` Folder view

- **Root:** `data-surface`
- **Reach:** tap a folder chip in a reply, for a folder under the session's folder, a worktree of it, a scratch folder or the machine's temp folder
- **Holds:**
  - the folder's name, an Up button and its full path
  - one row per entry, folders first, then files, each with size and date and a copy button
  - a line saying how many entries are hidden or past the 500 shown
  - one primary button, Open in Explorer on the launcher's own computer, else Copy path
- **Does:**
  - tap a sub-folder to enter it; Up returns, never above the chip's folder
  - tap a viewable file to read it in the viewer (a PDF in a new tab)
  - tap a file marked not viewable to be told why
  - the phone's back gesture closes the view
  - read-only; nothing here writes, renames or deletes
- **States:**
  - loading and empty are one status block each; a failed read says why and offers Retry
  - a binary, over-cap or secret-holding file is refused with a message
  - on the launcher's own computer the copy button for the folder moves to the path bar
- **Leads to:** [HTML viewer](#chathtml-viewer-html-viewer) (Open a file or image)

### `chat.lightbox` Image lightbox

- **Root:** `data-surface`
- **Reach:** tap an image in the transcript or in a composer's staged attachment
- **Holds:** the image and a close button

### `chat.html-viewer` HTML viewer

- **Root:** `data-surface`
- **Reach:**
  - tap an HTML or Markdown file chip in Chat or a Life document
  - tap a viewable file or image in the folder view
- **Holds:**
  - the file's name and the file rendered without scripts, or an image
  - a Download button
  - Copy buttons for a text file (Copy raw and Copy rendered for Markdown, one Copy for HTML or plain text)
- **Does:**
  - the phone's back gesture closes the viewer instead of leaving the app
  - a copy puts the file's source (or the rendered Markdown, as rich text where the clipboard allows) on the clipboard and says Copied, or says why it could not
- **States:** a note says it is shown without scripts

### `readback.summary-modal` Reply summary

- **Root:** `data-surface`
- **Reach:** Summarize and read in the session menu
- **Holds:**
  - the summary text and a close button
  - a footer saying it is reading aloud
- **Does:** a tap anywhere dismisses it
- **States:** the menu item appears once the hub answers its health probe

## Screen view

```mermaid
flowchart LR
  s53["Screen view"]
  s54["Screen keys"]
  s55["Paste to PC sheet"]
  s56["Quality sheet"]
  s57["Readout"]
  s2(["PC load sheet · Chrome"])
  s161(["Screen control gestures · Gestures and keys"])
  s2 -->|"Screen"| s53
  s53 -->|"keyboard"| s54
  s53 -->|"quality"| s56
  s53 -->|"Paste to PC"| s55
  s53 -->|"touch in Control"| s161
  s56 -->|"Readout on"| s57
```

### `screen.view` Screen view

- **Root:** `data-surface`
- **Reach:** the Screen button in the PC load sheet
- **Holds:**
  - a bar with the title, a display picker when the PC has several screens, and Close
  - a View and Control switch, and in Control a Touch and Trackpad switch
  - a keyboard button and a quality button
  - the PC's screen as a live image with a cursor, a loupe and a state line
  - a handle that folds the bar away
- **Does:** View only looks; Control sends taps, drags and keys to the PC
- **States:** connecting and failed each draw as a line over the stage
- **Leads to:**
  - [Screen keys](#screenkeys-screen-keys) (keyboard)
  - [Quality sheet](#screenquality-sheet-quality-sheet) (quality)
  - [Paste to PC sheet](#screenpaste-sheet-paste-to-pc-sheet) (Paste to PC)
  - [Screen control gestures](#inputscreen-gestures-screen-control-gestures) (touch in Control)

### `screen.keys` Screen keys

- **Root:** `data-surface`
- **Reach:** the keyboard button in Control
- **Holds:**
  - a main page with Esc, Tab, Ctrl, Alt, Shift, Win, Del, the arrows, Backspace, Enter, Task Mgr, Paste to PC and Paste plus Ctrl+V
  - a second page with F1 to F12, Home, End, PgUp and PgDn
  - a field that takes what the phone's keyboard types
- **Does:** a modifier stays held until the next key and shows that it is held

### `screen.paste-sheet` Paste to PC sheet

- **Root:** `data-surface`
- **Reach:** Paste to PC when the phone does not let the page read its clipboard
- **Holds:** a text area and a Send to PC button
- **States:** a note explains why the paste is manual

### `screen.quality-sheet` Quality sheet

- **Root:** `data-surface`
- **Reach:** the quality button in the Screen view
- **Holds:**
  - a preset switch with a note about the selected preset
  - a Readout switch
- **Does:** Done closes
- **Leads to:** [Readout](#screenreadout-readout) (Readout on)

### `screen.readout` Readout

- **Root:** `data-surface`
- **Reach:** the Readout switch in the quality sheet
- **Holds:** frames a second, data a second, the average frame size and the round-trip time of a frame
- **States:** hidden when the switch is off

## Board tab

```mermaid
flowchart LR
  s58["Board tab"]
  s59["Project filter suggestions"]
  s60["Backlog card"]
  s61["Start with menu"]
  s62["Issue row menu"]
  s63["Overnight since 22:00"]
  s64["Since you last looked"]
  s65["Since you last looked, autopilot entry"]
  s66["Chief's plan card"]
  s67["Plan note sheet"]
  s68["Plan card"]
  s69["Permission card"]
  s70["Refine plan sheet"]
  s71["Chief answer sheet"]
  s72["Claude's turn card"]
  s73["Finished sessions"]
  s74["Leftover worktrees card"]
  s75["Ideas card"]
  s76["Idea sheet"]
  s77["Playbooks card"]
  s78["Playbook row menu"]
  s79["Start with a playbook sheet"]
  s80["Your turn card"]
  s81["PRs and jobs card"]
  s82["Done today card"]
  s83["File a fix sheet"]
  s84["Session drawer"]
  s85["Drawer steer row"]
  s86["Drawer menu"]
  s0(["Nav · Chrome"])
  s27(["Changed files overlay · Code tab"])
  s3(["Confirm dialog · Chrome"])
  s95(["Job sheet · Jobs tab"])
  s33(["Session view · Session view"])
  s0 -->|"Board"| s58
  s58 -->|"the morning card"| s63
  s58 -->|"Backlog"| s60
  s58 -->|"Since you last looked"| s64
  s58 -->|"Chief's plan"| s66
  s58 -->|"Claude's turn"| s72
  s58 -->|"Ideas"| s75
  s58 -->|"Playbooks"| s77
  s58 -->|"Leftover worktrees"| s74
  s58 -->|"Your turn"| s80
  s58 -->|"PRs and jobs"| s81
  s58 -->|"Done today"| s82
  s58 -->|"project filter"| s59
  s60 -->|"Start with"| s61
  s60 -->|"row kebab"| s62
  s62 -->|"Start with playbook"| s79
  s63 -->|"Answer"| s71
  s63 -->|"merged or failed"| s82
  s63 -->|"red CI"| s81
  s63 -->|"sessions running"| s72
  s66 -->|"a row's note"| s67
  s66 -->|"a question"| s71
  s72 -->|"tap a session"| s84
  s72 -->|"Finished fold"| s73
  s73 -->|"row tap"| s84
  s74 -->|"See changes"| s27
  s74 -->|"Remove"| s3
  s75 -->|"tap an idea"| s76
  s77 -->|"the kebab on a playbook"| s78
  s78 -->|"Delete"| s3
  s80 -->|"tap a session"| s84
  s80 -->|"an owner group's answer button"| s71
  s81 -->|"a job run"| s95
  s82 -->|"File a fix"| s83
  s84 -->|"the steer row"| s85
  s84 -->|"kebab"| s86
  s84 -->|"Chat or Terminal"| s33
  s85 -->|"Restart"| s3
  s86 -->|"Stop"| s3
```

### `board.tab` Board tab

- **Root:** `data-surface`
- **Reach:** the Board tab
- **Holds:**
  - the page header; its plain total counts the sessions, or while any runs on Neon how many of them do
  - a project filter, a refresh button and a collapse-all button
  - a status line and a fetch state line
  - the Overnight since 22:00 card, when one is offered
  - the cards Backlog, Since you last looked, Chief's plan, Claude's turn, Ideas, Your turn, PRs and jobs and Done today
- **Does:**
  - the cards are computed from GitHub, the sessions and the jobs; nothing is dragged
  - Refresh asks GitHub again, in the header and in an empty Backlog or Done lane
- **States:**
  - while a refresh runs every Refresh shows a spinner and ignores taps, a toast says it started, and a second toast says Up to date or why it failed
  - when GitHub asks the launcher to slow down, the status line says so and when the next read is
- **Desktop:** on a wide window the Board spans everything to the right of the rail; the cards sit in columns at least 340px wide, and the ones that do not fit wrap, Backlog keeping the first column
- **Why:** one screen answering what needs me now, across everything
- **Leads to:**
  - [Overnight since 22:00](#boarddigest-overnight-since-2200) (the morning card)
  - [Backlog card](#boardbacklog-backlog-card) (Backlog)
  - [Since you last looked](#boardjournal-since-you-last-looked) (Since you last looked)
  - [Chief's plan card](#boardchief-plan-chiefs-plan-card) (Chief's plan)
  - [Claude's turn card](#boardclaude-turn-claudes-turn-card) (Claude's turn)
  - [Ideas card](#boardideas-ideas-card) (Ideas)
  - [Playbooks card](#boardplaybooks-playbooks-card) (Playbooks)
  - [Leftover worktrees card](#boardworktrees-leftover-worktrees-card) (Leftover worktrees)
  - [Your turn card](#boardyour-turn-your-turn-card) (Your turn)
  - [PRs and jobs card](#boardprs-jobs-prs-and-jobs-card) (PRs and jobs)
  - [Done today card](#boarddone-done-today-card) (Done today)
  - [Project filter suggestions](#boardrepo-list-project-filter-suggestions) (project filter)

### `board.repo-list` Project filter suggestions

- **Root:** `data-surface`
- **Reach:** typing in the Board's project filter
- **Holds:** the repos that match, as options
- **Does:** picking one filters every card to that repo; the clear button removes it

### `board.backlog` Backlog card

- **Root:** `data-surface`
- **Reach:** the Backlog card on the Board
- **Holds:**
  - a Start with picker that sets the model the rows launch with and keeps the last pick, Claude Sonnet while none is saved
  - open issues across every repo of the owner, thin rows of repo, number, title and age
  - buckets that group the issues
- **Does:**
  - Start launches the issue in its repo
  - tap a row opens the issue on GitHub
- **States:**
  - a row whose issue is already in progress says so and cannot be started again
  - empty and fetch-failed states are lines in the card
- **Leads to:**
  - [Start with menu](#boardmodel-menu-start-with-menu) (Start with)
  - [Issue row menu](#boardissue-menu-issue-row-menu) (row kebab)

### `board.model-menu` Start with menu

- **Root:** `data-surface`
- **Reach:** the Start with picker on the Backlog card
- **Holds:** the visible models grouped by agent, Antigravity's included

### `board.issue-menu` Issue row menu

- **Root:** `data-surface`
- **Reach:** the kebab on a Backlog row
- **Holds:**
  - YOLO (start and ship)
  - Open on GitHub
  - Copy link
  - Start with playbook, once a playbook exists
  - Open in Jobs, on a job's own row
- **Leads to:** [Start with a playbook sheet](#boardplaybook-start-start-with-a-playbook-sheet) (Start with playbook)

### `board.digest` Overnight since 22:00

- **Root:** `data-surface`
- **Reach:** the card at the top of the Board, from 05:00 local after a night with something in it, until it is read
- **Holds:**
  - counts of merged and failed journal entries since 22:00, red CI rows and running sessions
  - a For you list, one line per unanswered chief question and waiting owner check
  - an Answer (n) button and a Dismiss button
- **Does:**
  - tap merged or failed opens that group at the foot of Done today; tap red CI opens PRs and jobs; tap sessions opens Claude's turn; each tap clears the project filter
  - Answer opens the answer sheet on the first waiting decision, counting what that sheet will ask
  - Dismiss, or a submitted answer sheet, hides the card on every device until the next morning
- **States:**
  - a source that could not be read shows ? in its count with the reason under the counts, never zero
  - a night with nothing new: no card
- **Leads to:**
  - [Chief answer sheet](#boardanswer-sheet-chief-answer-sheet) (Answer)
  - [Done today card](#boarddone-done-today-card) (merged or failed)
  - [PRs and jobs card](#boardprs-jobs-prs-and-jobs-card) (red CI)
  - [Claude's turn card](#boardclaude-turn-claudes-turn-card) (sessions running)

### `board.journal` Since you last looked

- **Root:** `data-surface`
- **Reach:** the card appears when something happened since the Board was last looked at
- **Holds:**
  - a short journal of what changed
  - an auto chip on an entry the launcher's autopilot wrote, auto · dry run on one that only says what it would do
- **Does:**
  - the card counts as read once it has been on screen for a few seconds with the Board up and the page visible; scrolling away or hiding the page starts the wait again
  - the entries stay listed until the Board is left; sending the chief a message or submitting the answer sheet clears them at once
- **States:**
  - nothing new: the one line Nothing new since you last looked.
  - a journal that cannot be read: one muted line, never a toast

### `board.journal-auto` Since you last looked, autopilot entry

- **Root:** none — a chip drawn inside a Since you last looked row.
- **States:**
  - an entry the autopilot wrote wears an auto chip beside its kind chip; the chief's own entries wear none
  - a note starting with would: is a dry run and its chip says so

### `board.chief-plan` Chief's plan card

- **Root:** `data-surface`
- **Reach:** the Chief's plan card on the Board
- **Holds:**
  - a notice when the chief is not running and how old the plan is
  - the plan as Questions, Lanes, Queued, In progress and Parked groups of issue rows, each foldable
  - a queued row a trigger added says which one, by label, by red CI or by schedule
  - the questions the chief waits on you for, counted in the Board header and the nav badge
  - a question row's text, with its issue ref and the day it was asked on the line under it
  - a Sent answers group, a row per answer sent from the Board until it lands, the same on every device
- **Does:**
  - tap a row's note glyph opens its plan note
  - tap a question opens the answer sheet
  - Retry on a failed sent answer resends that answer alone
  - Dismiss removes a message to the chief that never showed up in the chief's chat
- **States:**
  - a plan with nothing waiting folds to one line
  - on a PC with no fleet-config the card says the plan is unknown and that it needs fleet-config, never an empty plan
  - a message to the chief not confirmed turns done once the chief's chat shows it, else offers Dismiss after ten minutes
- **Leads to:**
  - [Plan note sheet](#boardplan-note-sheet-plan-note-sheet) (a row's note)
  - [Chief answer sheet](#boardanswer-sheet-chief-answer-sheet) (a question)

### `board.plan-note-sheet` Plan note sheet

- **Root:** `data-surface`
- **Reach:** the note glyph on a plan row
- **Holds:**
  - the row's note in full
  - an Open on GitHub button

### `board.plan-gate` Plan card

- **Root:** `data-surface`
- **Reach:** under a Claude session's row on the Board while it waits on its plan picker, a chief lane or one you started
- **Holds:**
  - Plan ready with the model and how long ago, the plan's first three steps and how many more
  - a Read in full button that opens the whole plan in the file viewer
  - Approve, Refine… and Stop, and one line saying where the answer stands
- **Does:**
  - Approve sends the picker's first Yes option
  - Refine… opens the refine sheet; Stop sends the lane a fixed do-not-proceed note
  - it re-reads the screen before typing and sends nothing if the option number no longer carries its label
  - Retry reads the screen again and offers the buttons afresh, never resending
- **States:**
  - reading: the plan is being read from the terminal
  - no passkey token at hand: a Show plan button unlocks first
  - a detached session, an unreadable screen, no picker on it or the terminal mid-answer: buttons disabled with the reason
  - sending, then waiting for the lane; Approved, lane building only once the picker has left the screen
  - not confirmed after 20 s, or a refused send with its reason, each with Retry
  - answered: the card leaves the Board on every device

### `board.permission-gate` Permission card

- **Root:** `data-surface`
- **Reach:** under the row of a Claude session you started, on the Board, while it is stopped on a permission prompt; never a chief lane, the chief or a channel session
- **Holds:**
  - the session's name with "permission", a Your session tag and how long ago
  - the prompt's title, its body word for word in a monospace block, and its question
  - Allow once, Deny and Open session, and one line saying where the answer stands
- **Does:**
  - Allow once sends the prompt's Yes option; Deny sends its No option; neither allows anything for later
  - it re-reads the screen before typing and sends nothing unless the same prompt is up and the option still carries its label
  - Open session opens the session's drawer
  - Retry reads the screen again and offers the buttons afresh, never resending
- **States:**
  - reading: the prompt is being read from the terminal
  - no passkey token at hand: a Show prompt button unlocks first
  - a prompt the launcher can't read: needs you, with Open session only
  - a detached session, an unreadable screen or no prompt on it: Allow once and Deny disabled with the reason
  - sending, then waiting for the session; confirmed only once the prompt has left the screen
  - not confirmed after 20 s, or a refused send with its reason, each with Retry; it clears once the prompt is gone

### `board.plan-refine-sheet` Refine plan sheet

- **Root:** `data-surface`
- **Reach:** the Refine… button of a plan card
- **Holds:**
  - the lane's title and a note field saying what should change
  - a Send back button
- **Does:** Send back closes the sheet and sends the note to the lane through the plan picker's feedback option; the card shows how it goes

### `board.answer-sheet` Chief answer sheet

- **Root:** `data-surface`
- **Reach:**
  - tap a question in Chief's plan or in Your turn
  - the Answer button of the Overnight since 22:00 card
- **Holds:**
  - each question with its options and an Anything else field
  - a Clear all / Pick all recommended toggle, shown while a question has a recommended option
  - an attach button that puts a file or image into the answer
  - an owner check's exact step in copyable blocks, with what to expect
  - a row per sent answer at the top, its state in words, a Retry on a failed one
- **Does:**
  - Send stores the answers at once and the sheet stays open on their rows, asking only what is unanswered; an answer is sent when it is complete
  - once nothing is left to ask, the main button reads Close; closing cancels nothing, and the rows stay on the Chief's plan card
  - Retry on a failed row resends that answer alone, never a second time once it landed
  - Dismiss removes a message to the chief that never showed up in the chief's chat, and sends nothing
  - Clear all drops every option pick; Pick all recommended puts the recommended ones back
  - Copy puts an owner step's lines on the clipboard, with this PC's fleet root in place of <root>
  - tap a web address in a question or its detail opens it in a new tab
- **States:**
  - a sent answer is received, working, done, not confirmed or failed with its reason
  - a message to the chief not confirmed turns done once the chief's chat shows it, else offers Dismiss after ten minutes
  - the card locks only while Send stores the answers

### `board.claude-turn` Claude's turn card

- **Root:** `data-surface`
- **Reach:** the Claude's turn card on the Board
- **Holds:**
  - the live sessions that are working or about to be, including the chief, as session rows, counted in the card's summary
  - on every session row, a chip naming its agent and model, accented while the lane runs on Neon
  - on a Claude session's row, its issue ahead of its name when it works one, its state as a chip, one line on what it is doing (Doing) or why it stopped (Stopped), and a PR chip when it opened one
- **Does:**
  - tap a row opens its drawer
  - the PR chip opens the pull request on GitHub
- **States:**
  - empty: a line saying nothing is running
  - a line that cannot be read, or a turn that has written nothing yet: No summary, never an older line
  - an agent whose conversation the launcher cannot read: the plain row, its state in the meta
- **Leads to:**
  - [Session drawer](#boarddrawer-session-drawer) (tap a session)
  - [Finished sessions](#boardfinished-group-finished-sessions) (Finished fold)

### `board.finished-group` Finished sessions

- **Root:** `data-surface`
- **Reach:** the Finished fold at the bottom of Claude's turn, shown only while a session is finished
- **Holds:** sessions that finished or sat idle for two hours, one row each, outside the card's count
- **Does:**
  - the fold opens and shuts, shut by default
  - a row opens the drawer
- **States:** hidden while no session is finished
- **Leads to:** [Session drawer](#boarddrawer-session-drawer) (row tap)

### `board.worktrees` Leftover worktrees card

- **Root:** `data-surface`
- **Reach:** the card is on the installed launcher's Board; a worktree or gate instance never sweeps and has none
- **Holds:**
  - a count, and a line saying finished ones are removed automatically when a lane closes
  - each leftover with its repo and issue, what it holds and why it is still there, an Unknown chip when the sweep could not judge it
  - See changes, Keep and Remove on each row
- **Does:**
  - See changes opens its changed files, read-only
  - Keep hides the row until the worktree changes
  - Remove asks again, naming what is lost, then removes it through fleet-config's safe helper
- **States:**
  - not checked yet, unavailable and unknown show a dash and say why, never zero
  - a tree that changed or is in use is not removed, and a toast says why
- **Leads to:**
  - [Changed files overlay](#codechanges-overlay-changed-files-overlay) (See changes)
  - [Confirm dialog](#chromeconfirm-confirm-dialog) (Remove)

### `board.ideas` Ideas card

- **Root:** `data-surface`
- **Reach:** the card appears when there are ideas to triage
- **Holds:**
  - a New, Applied and Filtered switch
  - the ideas in the chosen state
- **Does:** tap an idea opens its sheet
- **Leads to:** [Idea sheet](#boardidea-sheet-idea-sheet) (tap an idea)

### `board.idea-sheet` Idea sheet

- **Root:** `data-surface`
- **Reach:** tap an idea in the Ideas card
- **Holds:**
  - the idea's text
  - an attach button
  - File it, Drop it and Later
- **Does:**
  - File it opens an issue for the chief to triage
  - Drop it discards the idea; Later keeps it

### `board.playbooks` Playbooks card

- **Root:** `data-surface`
- **Reach:** the card appears once a playbook is saved from a Done row
- **Holds:** each playbook's name, the issue it came from and when it was last used
- **Does:** tap a playbook shows its brief text
- **Leads to:** [Playbook row menu](#boardplaybook-menu-playbook-row-menu) (the kebab on a playbook)

### `board.playbook-menu` Playbook row menu

- **Root:** `data-surface`
- **Reach:** the kebab on a playbook in the Playbooks card
- **Holds:**
  - Rename
  - Delete
- **Leads to:** [Confirm dialog](#chromeconfirm-confirm-dialog) (Delete)

### `board.playbook-start` Start with a playbook sheet

- **Root:** `data-surface`
- **Reach:** Start with playbook in a Backlog row's menu, once a playbook exists
- **Holds:**
  - a playbook picker
  - the chosen playbook's brief, editable
  - a Start button
- **Does:** Start launches the lane with the edited brief and marks the playbook as used

### `board.your-turn` Your turn card

- **Root:** `data-surface`
- **Reach:** the Your turn card on the Board
- **Holds:**
  - sessions that are stalled or waiting on a decision or input
  - on a Claude session's row, its issue ahead of its name when it works one, its state as a chip, one line on why it stopped, a Needs you line saying what it waits on (an answer to its question, its plan, a permission prompt or your reply), and a PR chip when it opened one
  - the owner checks waiting on you
- **Does:**
  - tap a session opens its drawer
  - the PR chip opens the pull request on GitHub
  - an owner check folds open to say what it needs, with its exact step and what to expect
  - Copy puts a step's lines on the clipboard, with this PC's fleet root in place of <root>
  - each owner group has an Answer (n) button that opens its answer sheet, counting what the sheet will ask
- **States:**
  - empty: a line saying nothing needs you
  - a session whose line cannot be read: No summary, never an older line
  - an owner check with no recorded command or expected result says so
  - answers being sent: a group with none left to ask shows a busy Sending (n), a row a busy Sending; neither takes a tap
  - answers not confirmed: the same buttons read Not confirmed and are disabled
- **Why:** the owner checks are grouped as Before start, Validate to close and Try what shipped
- **Leads to:**
  - [Session drawer](#boarddrawer-session-drawer) (tap a session)
  - [Chief answer sheet](#boardanswer-sheet-chief-answer-sheet) (an owner group's answer button)

### `board.prs-jobs` PRs and jobs card

- **Root:** `data-surface`
- **Reach:** the PRs and jobs card on the Board
- **Holds:** first any supervised part that is not ok (the session host, a channel bot's plugin server, a coding session that died without a clean end), then open PRs, then today's failed, unconfirmed and stuck job runs, then red CI (a repo's own red in the Mac nightly counts as its red CI)
- **Does:**
  - tap a PR opens it on GitHub; tap a job run opens that job in Jobs
  - a flagged session host's copy button copies the command that restarts it; the app never restarts it on its own
  - a flagged coding session that died without a clean end has a Restart button; it asks first, then resumes the same conversation in a new session, and the app never does it on its own
- **Leads to:** [Job sheet](#jobsjob-sheet-job-sheet) (a job run)

### `board.done` Done today card

- **Root:** `data-surface`
- **Reach:** the Done today card on the Board
- **Holds:**
  - issues closed since local midnight, latest first, each with a PR link and its proof
  - on a row too narrow for both, the PR and Proof buttons sit under the title
  - a Playbook button on a row whose lane was started with a brief, until one is saved from it
  - under a row with a stored proof, the proof judge's verdict, the screenshot count and matrix, the gate result and the diff size
  - a Show earlier button that reads one more local day per tap, up to seven
  - Merged overnight and Failed overnight groups at the foot, once the morning card's count opens them
- **Does:**
  - Playbook asks for a name and keeps the lane's brief as a playbook
  - Open proof shows the proof report; Looks fine remembers the owner's call on a judged doubt
  - a row whose doubts are answered, set aside with Looks fine or filed as a fix, leaves the card and stays gone after a reload
- **States:**
  - empty: a line saying nothing is closed yet
  - judge ok: a check mark and the judge's one sentence
  - doubt: each doubt quoted, with Open proof, Looks fine and File a fix
  - doubt unresolved: a doubt the lane merged over, headed Merged with open doubts in the danger colour, with the same buttons
  - not judged: the reason the judge could not run or read the report, never shown as ok
- **Leads to:** [File a fix sheet](#boardproof-fix-sheet-file-a-fix-sheet) (File a fix)

### `board.proof-fix-sheet` File a fix sheet

- **Root:** `data-surface`
- **Reach:** File a fix on a Done row's judged doubt
- **Holds:**
  - the repo it files in
  - the issue's title and body, pre-filled from the doubts, to edit
  - the body box grows with its text, so the sheet is what scrolls
  - a File the issue button, the only way it files
- **Does:**
  - files the issue labelled bug and assigned to the owner, with a title of at most 72 characters, and tells the chief about it
  - a filing that fails leaves the doubt open and says why

### `board.drawer` Session drawer

- **Root:** `data-surface`
- **Reach:** tap a live session on the Board
- **Holds:**
  - the last exchange of the session
  - the same composer as the session view, without the keys
  - the steer row, for a session other than the chief or a channel
  - Chat and Terminal buttons and a kebab
- **Does:**
  - Reply sends through the composer
  - Chat and Terminal open the session view in that mode; a button is disabled with its reason when the session cannot show it
  - the drawer opens inline under its row and survives the Board's refresh
- **Leads to:**
  - [Drawer steer row](#boarddrawer-steer-drawer-steer-row) (the steer row)
  - [Drawer menu](#boarddrawer-menu-drawer-menu) (kebab)
  - [Session view](#terminaloverlay-session-view) (Chat or Terminal)

### `board.drawer-steer` Drawer steer row

- **Root:** `data-surface`
- **Reach:** the row under the composer in a session drawer
- **Holds:**
  - Pause, or Continue once a Pause was sent
  - Refine
  - Restart, on a chief lane only
  - a line saying where a sent Pause stands
- **Does:**
  - Pause and Continue send a fixed steer the server words, and each tap sends once
  - the card reads pause sent until the lane's turn ends, then paused
  - a send that is unconfirmed or failed shows as its own state and is never resent
  - Refine points the composer at a note for the lane
  - Restart asks first, then quits the lane and resumes its conversation in a new session in the same folder
  - a detached session shows every button disabled with the reason
- **Leads to:** [Confirm dialog](#chromeconfirm-confirm-dialog) (Restart)

### `board.drawer-menu` Drawer menu

- **Root:** `data-surface`
- **Reach:** the kebab in a session drawer
- **Holds:**
  - Rename
  - Stop
- **Leads to:** [Confirm dialog](#chromeconfirm-confirm-dialog) (Stop)

## Jobs tab

```mermaid
flowchart LR
  s87["Jobs tab"]
  s88["Next up card"]
  s89["Schedule sheet"]
  s90["This week pane"]
  s91["Jobs card"]
  s92["Sort and filter sheet"]
  s93["Job row menu"]
  s94["Confirm a job run"]
  s95["Job sheet"]
  s96["Run job dialog"]
  s97["Add or edit job"]
  s0(["Nav · Chrome"])
  s81(["PRs and jobs card · Board tab"])
  s3(["Confirm dialog · Chrome"])
  s0 -->|"Jobs"| s87
  s81 -->|"a job run"| s95
  s87 -->|"Next up"| s88
  s87 -->|"Jobs"| s91
  s87 -->|"wide window with no job open"| s90
  s88 -->|"a row"| s95
  s88 -->|"header"| s89
  s89 -->|"a fire"| s95
  s91 -->|"tap a row"| s95
  s91 -->|"row kebab"| s93
  s91 -->|"Sort and filter"| s92
  s91 -->|"Add job"| s97
  s93 -->|"Run now on a job that needs confirmation"| s94
  s93 -->|"Edit"| s97
  s93 -->|"Remove"| s3
  s95 -->|"Kill stuck run"| s3
  s95 -->|"Run now with parameters"| s96
  s95 -->|"Run now on a confirm job"| s94
```

### `jobs.tab` Jobs tab

- **Root:** `data-surface`
- **Reach:** the Jobs tab
- **Holds:**
  - the page header
  - the Next up card
  - the Jobs card
- **Does:** jobs run from the phone, the Stream Deck or Task Scheduler through one executor with one run history
- **Desktop:** list-and-detail, a job's sheet docks beside the list and an empty pane shows This week
- **Leads to:**
  - [Next up card](#jobsnext-up-next-up-card) (Next up)
  - [Jobs card](#jobslist-jobs-card) (Jobs)
  - [This week pane](#jobsweek-pane-this-week-pane) (wide window with no job open)

### `jobs.next-up` Next up card

- **Root:** `data-surface`
- **Reach:** the first card of the Jobs tab
- **Holds:**
  - the next three distinct jobs, each with the time, the name and a note of when it fires again
  - a header button
- **Does:**
  - a row opens that job's sheet
  - the header opens the 7-day Schedule sheet
- **States:** loading (three dash rows from the first paint), and an empty line when nothing is scheduled
- **Leads to:**
  - [Job sheet](#jobsjob-sheet-job-sheet) (a row)
  - [Schedule sheet](#jobsagenda-sheet-schedule-sheet) (header)

### `jobs.agenda-sheet` Schedule sheet

- **Root:** `data-surface`
- **Reach:** the Next up card's header
- **Holds:** the next seven days of fires, grouped by day
- **Does:**
  - a fire opens its job's sheet
  - Done closes
- **Leads to:** [Job sheet](#jobsjob-sheet-job-sheet) (a fire)

### `jobs.week-pane` This week pane

- **Root:** `data-surface`
- **Reach:** a wide window on the Jobs tab with no job open
- **Holds:** the Schedule sheet's day-grouped fires
- **Desktop:** only on a wide window

### `jobs.list` Jobs card

- **Root:** `data-surface`
- **Reach:** the second card of the Jobs tab
- **Holds:**
  - a search field that searches names and run output
  - a Sort and filter button and an Add job button
  - one row per job with an avatar for its kind that wears an alive badge while it runs, the name, one meta line and a kebab
- **Does:**
  - a row opens its sheet
  - Add opens the job dialog
- **States:**
  - loading: Loading jobs
  - empty: No jobs registered yet, with an Add job button
  - search with no match: No jobs or run output match the search, with a Clear search button
  - a stuck run wears a chip, and a schedule that is not firing says so
- **Leads to:**
  - [Job sheet](#jobsjob-sheet-job-sheet) (tap a row)
  - [Job row menu](#jobsjob-menu-job-row-menu) (row kebab)
  - [Sort and filter sheet](#jobssort-sheet-sort-and-filter-sheet) (Sort and filter)
  - [Add or edit job](#jobsjob-dialog-add-or-edit-job) (Add job)

### `jobs.sort-sheet` Sort and filter sheet

- **Root:** `data-surface`
- **Reach:** the sort button in the Jobs card
- **Holds:** a Sort switch: Next run and A to Z
- **Does:**
  - Clear resets the sort
  - Done closes

### `jobs.job-menu` Job row menu

- **Root:** `data-surface`
- **Reach:** the kebab on a job row
- **Holds:**
  - Run now, disabled while a run is live
  - Dry-run check, which resolves the job without running it
  - Edit
  - Remove, last
- **Leads to:**
  - [Confirm a job run](#jobsconfirm-run-confirm-a-job-run) (Run now on a job that needs confirmation)
  - [Add or edit job](#jobsjob-dialog-add-or-edit-job) (Edit)
  - [Confirm dialog](#chromeconfirm-confirm-dialog) (Remove)

### `jobs.confirm-run` Confirm a job run

- **Root:** none — the shared confirm dialog, worded to name the job and its next step.
- **Reach:** Run now on a job saved with Require confirmation before running
- **States:** a plain job runs at once with no dialog

### `jobs.job-sheet` Job sheet

- **Root:** `data-surface`
- **Reach:** tap a job row, a Next up row, a Schedule fire or a Board job run
- **Holds:**
  - the job's details and flags
  - Kill stuck run, when a live run is stuck
  - recent runs, each with its output, that can be pinned and re-run
  - a run that started more than 15 minutes after its fire says how long it waited, and behind which job
  - a Run now button
- **Does:** Run now runs the job, or opens the run dialog when it takes parameters
- **Desktop:** docks beside the list instead of covering it
- **Leads to:**
  - [Confirm dialog](#chromeconfirm-confirm-dialog) (Kill stuck run)
  - [Run job dialog](#jobsrun-dialog-run-job-dialog) (Run now with parameters)
  - [Confirm a job run](#jobsconfirm-run-confirm-a-job-run) (Run now on a confirm job)

### `jobs.run-dialog` Run job dialog

- **Root:** `data-surface`
- **Reach:** Run now on a job with parameters
- **Holds:**
  - one field per parameter
  - Dry run and Run buttons
- **Does:** Dry run resolves the job with these values without running it

### `jobs.job-dialog` Add or edit job

- **Root:** `data-surface`
- **Reach:**
  - Add job
  - Edit in the job menu
- **Holds:**
  - a name and a kind, script, inline or HTTP, with the fields of that kind
  - arguments and a schedule type, from manual to monthly on the first such weekday, with the fields that type needs
  - a cooldown, a mutex group, Alert to Telegram if failed and Require confirmation before running
  - chains to run on success and on failure
  - optional parameters with an Add parameter button
  - a webhook provider with a secret, events and mappings
  - Add and verify, or Save anyway after a pre-flight warning
- **States:** a missing script blocks the save; a .py with no .venv warns and offers Save anyway
- **Why:** saving runs a pre-flight so a job that cannot run never reaches the schedule

## Apps tab

```mermaid
flowchart LR
  s98["Apps tab"]
  s99["Running card"]
  s100["Running app menu"]
  s101["Other ports card"]
  s102["Other ports sheet"]
  s103["Listener menu"]
  s104["Apps card"]
  s105["App row menu"]
  s106["Rename app"]
  s107["New entries sheet"]
  s108["Trays card"]
  s109["Mini apps card"]
  s110["Performance card"]
  s0(["Nav · Chrome"])
  s3(["Confirm dialog · Chrome"])
  s0 -->|"Apps"| s98
  s98 -->|"Running"| s99
  s98 -->|"Other ports"| s101
  s98 -->|"Apps"| s104
  s98 -->|"Trays"| s108
  s98 -->|"Mini apps"| s109
  s98 -->|"Performance"| s110
  s99 -->|"row kebab"| s100
  s99 -->|"Other ports row"| s102
  s100 -->|"Stop"| s3
  s102 -->|"row kebab"| s103
  s103 -->|"Stop process"| s3
  s104 -->|"row kebab"| s105
  s104 -->|"Scan for new apps"| s107
  s105 -->|"Rename"| s106
  s105 -->|"Remove"| s3
  s108 -->|"row kebab"| s105
  s108 -->|"Scan for trays"| s107
  s109 -->|"Scan for mini apps"| s107
```

### `apps.tab` Apps tab

- **Root:** `data-surface`
- **Reach:** the Apps tab
- **Holds:**
  - the page header
  - the cards Running, Other ports, Apps, Trays, Mini apps and Performance
- **Desktop:** two columns that scroll on their own, what you can start on the left and Running with Other ports inline on the right
- **Leads to:**
  - [Running card](#appsrunning-running-card) (Running)
  - [Other ports card](#appsother-ports-other-ports-card) (Other ports)
  - [Apps card](#appsapps-apps-card) (Apps)
  - [Trays card](#appstrays-trays-card) (Trays)
  - [Mini apps card](#appsmini-apps-mini-apps-card) (Mini apps)
  - [Performance card](#appsperf-performance-card) (Performance)

### `apps.running` Running card

- **Root:** `data-surface`
- **Reach:** the first card of the Apps tab
- **Holds:**
  - one row per app launched from here with its kind avatar, an alive badge and a line like up 2h and its port
  - the Other ports row
- **Does:** a row opens the app at the address the page is on, else the PC's private address
- **States:**
  - loading and failed lines
  - empty: Nothing launched from here is running, with a Show apps button
  - a row is greyed out with the reason when no address for this PC is known
  - on another device, a row for an app listening on this PC alone says this PC only, greyed out with no Copy URL
- **Desktop:** Open, Copy URL and Stop are visible buttons on each row
- **Leads to:**
  - [Running app menu](#appsrunning-menu-running-app-menu) (row kebab)
  - [Other ports sheet](#appsother-ports-sheet-other-ports-sheet) (Other ports row)

### `apps.running-menu` Running app menu

- **Root:** `data-surface`
- **Reach:** the kebab on a running app
- **Holds:**
  - the pid as a header line
  - Copy URL
  - Stop, last
- **Leads to:** [Confirm dialog](#chromeconfirm-confirm-dialog) (Stop)

### `apps.other-ports` Other ports card

- **Root:** `data-surface`
- **Reach:** the Other ports card, shown inline on a wide window
- **Holds:** the same rows as the sheet
- **Desktop:** only on a wide window; the phone opens the sheet from the Running card

### `apps.other-ports-sheet` Other ports sheet

- **Root:** `data-surface`
- **Reach:** the Other ports row in the Running card
- **Holds:**
  - every listener on the PC's common app ports, helper services folded under their parent
  - a Check again button
- **States:**
  - loading and failed lines
  - empty: Nothing running on common app ports
  - on another device, a listener on this PC alone says this PC only, with Open and Copy URL greyed out
  - the session host reads as "Session host", never as an app or with this PC only, and with Open and Copy URL greyed out
- **Leads to:** [Listener menu](#appslistener-menu-listener-menu) (row kebab)

### `apps.listener-menu` Listener menu

- **Root:** `data-surface`
- **Reach:** the kebab on a listener
- **Holds:**
  - Open
  - Copy URL
  - Stop process, which asks for confirmation
- **Leads to:** [Confirm dialog](#chromeconfirm-confirm-dialog) (Stop process)

### `apps.apps` Apps card

- **Root:** `data-surface`
- **Reach:** the Apps card of the Apps tab
- **Holds:**
  - a filter field
  - one row per registered app, Streamlit, web or tunnel, with its kind avatar and a kebab
  - a Scan for new apps row
- **Does:** a row launches the app
- **States:**
  - loading and failed lines
  - empty: No apps registered yet, with a Scan for apps button
  - filter with no match: No apps match the filter, with a Clear filter button
- **Leads to:**
  - [App row menu](#appsapp-menu-app-row-menu) (row kebab)
  - [New entries sheet](#appsscan-sheet-new-entries-sheet) (Scan for new apps)

### `apps.app-menu` App row menu

- **Root:** `data-surface`
- **Reach:** the kebab on an app or tray row
- **Holds:**
  - the kind as a header line
  - Launch visible, or launch hidden with no window
  - Autostart at boot
  - Open link and Copy URL, for a tunnel
  - Rename
  - Copy path
  - Remove, last
- **Leads to:**
  - [Rename app](#appsrename-dialog-rename-app) (Rename)
  - [Confirm dialog](#chromeconfirm-confirm-dialog) (Remove)

### `apps.rename-dialog` Rename app

- **Root:** `data-surface`
- **Reach:** Rename in the app menu
- **Holds:** a name field and a Save button

### `apps.scan-sheet` New entries sheet

- **Root:** `data-surface`
- **Reach:**
  - Scan for new apps in the Apps card
  - the empty-state scan buttons of Trays and Mini apps
- **Holds:**
  - the apps, trays and mini apps the scan found that are not registered yet, each selectable
  - an Add selected button
- **States:** the scan finding nothing says so

### `apps.trays` Trays card

- **Root:** `data-surface`
- **Reach:** the Trays card of the Apps tab
- **Holds:** one row per sister tray found
- **States:**
  - loading and failed lines
  - empty: No sister trays found yet, with a Scan for trays button
- **Leads to:**
  - [App row menu](#appsapp-menu-app-row-menu) (row kebab)
  - [New entries sheet](#appsscan-sheet-new-entries-sheet) (Scan for trays)

### `apps.mini-apps` Mini apps card

- **Root:** `data-surface`
- **Reach:** the Mini apps card, shown only when the scan folder has mini apps or after a scan
- **Holds:** one row per mini app
- **States:** empty: No mini apps found yet, with a Scan for mini apps button
- **Leads to:** [New entries sheet](#appsscan-sheet-new-entries-sheet) (Scan for mini apps)

### `apps.perf` Performance card

- **Root:** `data-surface`
- **Reach:** the last card of the Apps tab, folded by default
- **Holds:** the launcher's own timing readings drawn as a chart
- **States:**
  - loading and failed lines
  - an over-budget row whose issue closed after its measurement reads Issue closed, not re-measured; an unread issue state reads issue state unknown

## Life tab

```mermaid
flowchart LR
  s111["Life tab"]
  s112["Skills card"]
  s113["Skill launch model menu"]
  s114["Skill row menu"]
  s115["Conversations group"]
  s116["Archived conversations"]
  s117["System conversations"]
  s118["Conversation sheet"]
  s119["Model for this resume"]
  s120["Start new in"]
  s121["Skill source cards"]
  s122["Start a source skill"]
  s123["Conversation viewer"]
  s124["Skill browser"]
  s125["File viewer"]
  s126["Weekly recap card"]
  s0(["Nav · Chrome"])
  s159(["Skill row swipe · Gestures and keys"])
  s150(["Folders sheet · Settings"])
  s3(["Confirm dialog · Chrome"])
  s0 -->|"Life"| s111
  s111 -->|"Skills"| s112
  s111 -->|"a skill source's card"| s121
  s111 -->|"Conversations"| s115
  s111 -->|"Weekly recap"| s126
  s112 -->|"model picker"| s113
  s112 -->|"row kebab"| s114
  s112 -->|"swipe a row"| s159
  s112 -->|"Open Settings"| s150
  s114 -->|"Read"| s124
  s114 -->|"Conversations"| s115
  s114 -->|"Restart Telegram session"| s3
  s115 -->|"a row"| s118
  s115 -->|"Archived"| s116
  s115 -->|"System"| s117
  s115 -->|"Start new conversation with no skill in scope"| s120
  s118 -->|"Read"| s123
  s118 -->|"model row"| s119
  s118 -->|"Open raw"| s125
  s118 -->|"Delete"| s3
  s121 -->|"a skill row"| s122
  s121 -->|"the missing-folder line"| s150
  s123 -->|"close returns to the sheet it opened under"| s118
  s124 -->|"a file"| s125
  s125 -->|"Delete log"| s3
```

### `lifeos.tab` Life tab

- **Root:** `data-surface`
- **Reach:** the Life tab
- **Holds:**
  - the page header
  - the Skills card with its launch toolbar
  - the Conversations group, with Archived and System folds
  - the Weekly recap card
  - a card for each skill source saved in Settings, below the recap
- **Leads to:**
  - [Skills card](#lifeosskills-skills-card) (Skills)
  - [Skill source cards](#lifeossources-skill-source-cards) (a skill source's card)
  - [Conversations group](#lifeosconversations-conversations-group) (Conversations)
  - [Weekly recap card](#lifeosrecap-weekly-recap-card) (Weekly recap)

### `lifeos.skills` Skills card

- **Root:** `data-surface`
- **Reach:** the Skills card of the Life tab
- **Holds:**
  - a launch toolbar with a model picker, whose menu holds the Detached and Resume switches
  - a search field for skills and conversations, a clear button and a scope chip for the conversations
  - one row per skill in the life-os checkout with its avatar, a note for a Telegram binding or a restart that is due, when it was last used and a kebab
- **Does:** a row opens that skill's conversations
- **States:**
  - loading and failed lines
  - empty: No life-os skills found, with an Open Settings button
  - search with no match: No skills match the filter, with a Clear filter button
- **Leads to:**
  - [Skill launch model menu](#lifeosmodel-menu-skill-launch-model-menu) (model picker)
  - [Skill row menu](#lifeosskill-menu-skill-row-menu) (row kebab)
  - [Skill row swipe](#inputswipe-row-skill-row-swipe) (swipe a row)
  - [Folders sheet](#settingsfolders-folders-sheet) (Open Settings)

### `lifeos.model-menu` Skill launch model menu

- **Root:** `data-surface`
- **Reach:** the model picker on the Skills toolbar
- **Holds:**
  - the visible models grouped by agent
  - the Detached and Resume switches, under the list
  - a hint that the model is for new conversations and a resumed one keeps its own
- **Does:** the picker's label names any switch that is on

### `lifeos.skill-menu` Skill row menu

- **Root:** `data-surface`
- **Reach:** the kebab on a skill row
- **Holds:**
  - Resume last conversation, with its reason as the header when there is none
  - Start new conversation
  - Pick a session, which opens Claude's own session picker for the skill
  - Pin to top or Unpin
  - Restart Telegram session, when one is due
  - Read
  - Conversations
- **Leads to:**
  - [Skill browser](#lifeosbrowser-skill-browser) (Read)
  - [Conversations group](#lifeosconversations-conversations-group) (Conversations)
  - [Confirm dialog](#chromeconfirm-confirm-dialog) (Restart Telegram session)

### `lifeos.conversations` Conversations group

- **Root:** `data-surface`
- **Reach:** a skill's Conversations, or a search of two characters or more
- **Holds:**
  - a Start new conversation button
  - a Relevance, Recent and Created switch
  - the conversations, each with its title and when it ran
  - in a search, a divider above the partial, similar and closest hits in Relevance order, or a chip on each such row in a date order
  - Archived and System folds
- **Does:** a row opens the conversation sheet
- **States:** a status line for loading, empty and failed
- **Leads to:**
  - [Conversation sheet](#lifeosconvo-sheet-conversation-sheet) (a row)
  - [Archived conversations](#lifeosarchived-archived-conversations) (Archived)
  - [System conversations](#lifeossystem-system-conversations) (System)
  - [Start new in](#lifeosstart-picker-start-new-in) (Start new conversation with no skill in scope)

### `lifeos.archived` Archived conversations

- **Root:** `data-surface`
- **Reach:** the Archived fold in the Conversations group
- **Holds:** the conversations the skill has archived

### `lifeos.system` System conversations

- **Root:** `data-surface`
- **Reach:** the System fold in the Conversations group
- **Holds:** the conversations a Telegram bot or a job opened, kept apart from yours

### `lifeos.convo-sheet` Conversation sheet

- **Root:** `data-surface`
- **Reach:**
  - tap a conversation row
  - a link to a conversation
- **Holds:**
  - the conversation's title with a Rename button
  - Read, Start new, Open raw, Copy link and Delete
  - a model row that opens the resume model sheet
  - a Resume button and a toast area
- **Does:**
  - Resume reopens it with the agent's own resume
  - Delete asks the confirm dialog
- **States:** a conversation whose file is gone says so
- **Leads to:**
  - [Conversation viewer](#lifeosconvo-viewer-conversation-viewer) (Read)
  - [Model for this resume](#lifeosresume-model-sheet-model-for-this-resume) (model row)
  - [File viewer](#lifeosdoc-file-viewer) (Open raw)
  - [Confirm dialog](#chromeconfirm-confirm-dialog) (Delete)

### `lifeos.resume-model-sheet` Model for this resume

- **Root:** `data-surface`
- **Reach:** the model row in the conversation sheet
- **Holds:** the models the agent can resume with
- **Does:** Done closes

### `lifeos.start-picker` Start new in

- **Root:** `data-surface`
- **Reach:** Start new conversation in the Conversations group when no skill is in scope
- **Holds:** every skill as a row with its avatar
- **Does:**
  - a row starts a new conversation with that skill, on the toolbar's model
  - Done closes

### `lifeos.sources` Skill source cards

- **Root:** `data-surface`
- **Reach:** the Life tab, below the Weekly recap, once Settings has a skill source
- **Holds:**
  - one card per skill source, headed by its name and skill count
  - one row per skill with its avatar and description
- **Does:** a row opens the skill's launch sheet
- **States:**
  - a source whose skills folder is gone: a line sending you to Settings › Folders
  - the cards are absent while no source is saved
- **Leads to:**
  - [Start a source skill](#lifeossource-launch-start-a-source-skill) (a skill row)
  - [Folders sheet](#settingsfolders-folders-sheet) (the missing-folder line)

### `lifeos.source-launch` Start a source skill

- **Root:** `data-surface`
- **Reach:** a skill row in a skill source's card
- **Holds:**
  - the skill's name and description, and the source's working folder it starts in
  - an optional single-line Arguments field, sent after the skill's name
- **Does:**
  - Start opens a session in the source's working folder on the Skills toolbar's model, and closes the sheet
  - a refused line of arguments shows its reason under the field and keeps the sheet open
  - the close button dismisses it

### `lifeos.convo-viewer` Conversation viewer

- **Root:** `data-surface`
- **Reach:**
  - Read in the conversation sheet
  - a link with a convo parameter, which also selects the Life tab
- **Holds:**
  - the conversation as read-only chat cards
  - a Latest button that jumps to the end
- **States:** a state line for loading, a missing file and a reader that is unavailable
- **Leads to:** [Conversation sheet](#lifeosconvo-sheet-conversation-sheet) (close returns to the sheet it opened under)

### `lifeos.browser` Skill browser

- **Root:** `data-surface`
- **Reach:** Read in the skill menu
- **Holds:** the skill's files in a read-only list
- **Leads to:** [File viewer](#lifeosdoc-file-viewer) (a file)

### `lifeos.doc` File viewer

- **Root:** `data-surface`
- **Reach:**
  - a file in the skill browser
  - Open raw in the conversation sheet
- **Holds:**
  - the file's contents
  - Rename log and Delete log, for a log
- **Does:** Delete log asks the confirm dialog
- **Leads to:** [Confirm dialog](#chromeconfirm-confirm-dialog) (Delete log)

### `lifeos.recap` Weekly recap card

- **Root:** `data-surface`
- **Reach:** the card under the skills; it rises above them while it is the exception, due, overdue or a draft ready
- **Holds:** a notebook avatar and when it last ran
- **Does:** a tap reviews the weekly recap

## Settings

```mermaid
flowchart LR
  s8["Security group"]
  s9["Set password sheet"]
  s127["Settings page"]
  s128["Screen time sheet"]
  s129["Usage sheet"]
  s130["Document sheet"]
  s131["Data structure group"]
  s132["Data structure sheet"]
  s133["Update automatically row"]
  s134["Notifications group"]
  s135["Usage meter sheet"]
  s136["Launch defaults sheet"]
  s137["Launch preset menu"]
  s138["Agent sheet"]
  s139["Chief sheet"]
  s140["Telegram sheet"]
  s141["Bot sheet"]
  s142["Context filter sheet"]
  s143["Google connection group"]
  s144["Google connection sheet"]
  s145["Writable calendars sheet"]
  s146["Fleet scope sheet"]
  s147["Inspiration sheet"]
  s148["Inspiration entry menu"]
  s149["API tokens sheet"]
  s150["Folders sheet"]
  s151["Skill source menu"]
  s152["Chat file folder menu"]
  s153["Passkeys sheet"]
  s154["Terminal sheet"]
  s155["PC load sheet"]
  s156["PC load, night restart on"]
  s157["Local hub sheet"]
  s158["Admin rights needed sheet"]
  s1(["Page header · Chrome"])
  s20(["Chief row menu · Code tab"])
  s22(["Projects card · Code tab"])
  s23(["Launch model menu · Code tab"])
  s112(["Skills card · Life tab"])
  s121(["Skill source cards · Life tab"])
  s3(["Confirm dialog · Chrome"])
  s1 -->|"gear"| s127
  s8 -->|"Password"| s9
  s8 -->|"Passkeys"| s153
  s8 -->|"API tokens"| s149
  s20 -->|"Chief settings"| s139
  s22 -->|"Open Settings"| s150
  s23 -->|"models and presets come from here"| s136
  s112 -->|"Open Settings"| s150
  s121 -->|"the missing-folder line"| s150
  s127 -->|"Screen time"| s128
  s127 -->|"Usage"| s129
  s127 -->|"a document"| s130
  s127 -->|"the Data structure group"| s131
  s127 -->|"Usage meter"| s135
  s127 -->|"Launch defaults"| s136
  s127 -->|"Chief"| s139
  s127 -->|"the Google Calendar group"| s143
  s127 -->|"Writable calendars"| s145
  s127 -->|"Telegram"| s140
  s127 -->|"Context filter"| s142
  s127 -->|"Fleet scope"| s146
  s127 -->|"Inspiration"| s147
  s127 -->|"Password"| s9
  s127 -->|"API tokens"| s149
  s127 -->|"Folders"| s150
  s127 -->|"Passkeys"| s153
  s127 -->|"Terminal"| s154
  s127 -->|"PC load"| s155
  s127 -->|"Local hub"| s157
  s127 -->|"Hide shut down remotely, when Windows needs administrator rights"| s158
  s131 -->|"a database row"| s132
  s136 -->|"an agent"| s138
  s136 -->|"preset kebab"| s137
  s139 -->|"Open on Grok Bot directive or Chief prompt"| s130
  s140 -->|"a bot"| s141
  s143 -->|"the connection row"| s144
  s147 -->|"entry kebab"| s148
  s148 -->|"Remove"| s3
  s155 -->|"switch on"| s156
```

### `shared.security` Security group

- **Root:** `data-surface`
- **Reach:** Settings › Security
- **Holds:**
  - the Password row, reading Set, Not set (attention tone) or Unknown when it could not be read
  - the Passkeys and API tokens rows
- **Why:** the fleet's vendored Security group
- **Leads to:**
  - [Set password sheet](#sharedset-password-set-password-sheet) (Password)
  - [Passkeys sheet](#settingspasskeys-passkeys-sheet) (Passkeys)
  - [API tokens sheet](#settingstokens-api-tokens-sheet) (API tokens)

### `shared.set-password` Set password sheet

- **Root:** `data-surface`
- **Reach:** Settings › Security › Password
- **Holds:** New password and Confirm fields, one error line and Save
- **Does:** Save stores the new password; every later sign-in uses it
- **States:** the two entries differ, saving, saved (Done), saved and waiting for a restart (Restart now, Later)
- **Why:** the fleet's vendored security-settings; this app never needs the restart

### `settings.pane` Settings page

- **Root:** `data-surface`
- **Reach:** the gear in any page header
- **Holds:**
  - Header: the title and Close; under it, only when something needs a hand, that line, else the build
  - Activity: Screen time and Usage
  - Documents: the list of documents under named sections (Documents · Start here, · This app, · Fleet, · Other), the Chief section folded with its count, with Retry when it could not be read
  - Data structure: one row per launcher database
  - Appearance: Text size (Small, Default, Large) and Usage meter
  - Agents: Launch defaults and Chief
  - Sessions: Open in a new window switch, Window browser (Chrome, Edge, Default) and Open in Chat switch
  - Life OS: Refresh skills on resume switch
  - Google Calendar: the Google connection group
  - Calendar access: Writable calendars, and the Skills create events and Skills delete events switches (both off by default)
  - Photo compression: Photos (Off, Light, Standard)
  - Dictation: Auto-stop (Off, 2 s, 3 s, 5 s)
  - Notifications: This device, one switch per kind and Quiet hours
  - Connections: Telegram, Context filter, Fleet scope, Inspiration
  - Security: the Password row (Set, Not set, or Unknown), Passkeys and API tokens
  - This PC: Folders, Terminal, PC load, Local hub, and the Start at log on, Hide shut down remotely, Awake with lid closed and Prevent lock switches
  - Voice, in a Remote Desktop session only
- **Does:**
  - a row that shows a value opens its sheet; a switch saves when you tap anywhere on its row
  - Close or Escape returns to the tab underneath
- **States:**
  - the Voice group is absent outside a Remote Desktop session
  - the lid and shut-down switches show a status line saying what Windows reported
- **Leads to:**
  - [Screen time sheet](#settingsscreen-time-screen-time-sheet) (Screen time)
  - [Usage sheet](#settingsusage-usage-sheet) (Usage)
  - [Document sheet](#settingsdocument-document-sheet) (a document)
  - [Data structure group](#settingsdata-structure-data-structure-group) (the Data structure group)
  - [Usage meter sheet](#settingsusage-shows-usage-meter-sheet) (Usage meter)
  - [Launch defaults sheet](#settingslaunch-defaults-launch-defaults-sheet) (Launch defaults)
  - [Chief sheet](#settingschief-chief-sheet) (Chief)
  - [Google connection group](#settingsgoogle-google-connection-group) (the Google Calendar group)
  - [Writable calendars sheet](#settingslife-os-calendars-writable-calendars-sheet) (Writable calendars)
  - [Telegram sheet](#settingschannels-telegram-sheet) (Telegram)
  - [Context filter sheet](#settingscontext-filter-context-filter-sheet) (Context filter)
  - [Fleet scope sheet](#settingsfleet-scope-fleet-scope-sheet) (Fleet scope)
  - [Inspiration sheet](#settingsinspiration-inspiration-sheet) (Inspiration)
  - [Set password sheet](#sharedset-password-set-password-sheet) (Password)
  - [API tokens sheet](#settingstokens-api-tokens-sheet) (API tokens)
  - [Folders sheet](#settingsfolders-folders-sheet) (Folders)
  - [Passkeys sheet](#settingspasskeys-passkeys-sheet) (Passkeys)
  - [Terminal sheet](#settingsterminal-terminal-sheet) (Terminal)
  - [PC load sheet](#settingspc-load-pc-load-sheet) (PC load)
  - [Local hub sheet](#settingshub-local-hub-sheet) (Local hub)
  - [Admin rights needed sheet](#settingsremote-power-guard-admin-rights-needed-sheet) (Hide shut down remotely, when Windows needs administrator rights)

### `settings.screen-time` Screen time sheet

- **Root:** `data-surface`
- **Reach:** Settings › Activity › Screen time
- **Holds:**
  - You, Chief + lanes and Jobs + tests; it opens on You
  - Today, 7 days and 30 days
  - time by section and by feature
  - a note on how time is counted, an idle stretch of more than 15 minutes counts as 15
  - a Send to task-os button, which leaves out the chief, lanes, Jobs and tests
- **Does:** the back arrow returns to Settings

### `settings.usage` Usage sheet

- **Root:** `data-surface`
- **Reach:** Settings › Activity › Usage
- **Holds:**
  - You, Chief + lanes and Jobs + tests over the last 30 days; it opens on You
  - sessions opened: total, a day on average and the busiest hours, with the phone's share on You
  - You: most used (Board answers sent, chat messages sent, Apps tab opened), each a day
  - Chief + lanes: how many the chief opened and how many lanes opened
  - Jobs + tests: how many Jobs and tests opened, then page visits, views and taps
  - a note with the date origins were first recorded and what has no known origin
  - a Done button
- **Does:** the back arrow returns to Settings
- **States:** a tab with nothing says so; a failed read offers Retry

### `settings.document` Document sheet

- **Root:** `data-surface`
- **Reach:**
  - a document in Settings › Documents
  - Open on Grok Bot directive or Chief prompt in the Chief sheet
- **Holds:**
  - the document rendered
  - Copy Markdown, Open on GitHub and Retry
- **Does:**
  - a link to another listed document opens it in this sheet; any other relative link shows only its label
  - Back returns to the document the link was followed from, at the same place, then to where the sheet was opened
- **States:** a read that failed says so and offers Retry

### `settings.data-structure` Data structure group

- **Root:** `data-surface`
- **Reach:** Settings › Data structure
- **Holds:** one row per launcher database: how many tables it has, or Unknown
- **Does:**
  - a tap opens that database's sheet
  - the files are read each time Settings opens, never on a poll
- **States:**
  - Checking… while an answer is awaited, when the row opens nothing
  - Unknown when the database could not be read; never an empty one
- **Leads to:** [Data structure sheet](#settingsdata-structure-sheet-data-structure-sheet) (a database row)

### `settings.data-structure-sheet` Data structure sheet

- **Root:** `data-surface`
- **Reach:** Settings › Data structure › a database
- **Holds:**
  - the tables as a list or a diagram of their links
  - one table with its neighbours, columns, links and indexes
  - Copy Mermaid, and Try again when the database could not be read
- **Does:**
  - a tap on a table opens it with the tables it links to; the back arrow returns to all tables
  - structure only, never a row of data
- **States:**
  - a declared link is solid; one inferred from a column name is dashed and says so
  - a database that could not be read says why

### `settings.auto-update` Update automatically row

- **Root:** `data-surface`
- **Reach:** Settings › Updates
- **Holds:** a switch, Update automatically, off by default
- **Does:**
  - on, the app pulls a checkout that is only behind each time it starts, then offers Restart; it never restarts by itself
  - the switch shows what the app kept, and saving takes the passkey or the PC itself
- **States:**
  - hidden until the app answers the setting
  - a refused or failed save leaves the switch where it was and says why

### `settings.notifications` Notifications group

- **Root:** `data-surface`
- **Reach:** Settings › Notifications
- **Holds:**
  - a This device switch that subscribes this device to Board notifications
  - once subscribed, a switch each for Chief questions, Your session needs you and Nightly or Job failed (on by default) and Lane merged (off by default)
  - a Quiet hours switch named with its window, on by default from 23:00 to 06:30
  - a status line and a footnote
- **Does:**
  - This device asks the browser for permission, subscribes and saves the device; off unsubscribes it
  - each kind switch and the quiet switch save at once for this device, and the server honours them
  - a notification tap opens the matching Board card (a session's card, the Chief's plan card, or the PRs and Jobs lane)
  - saving takes the passkey; with none at hand the first tap unlocks and shows the saved switches
- **States:**
  - a device that cannot receive push (no HTTPS, an iPhone outside the Home Screen app, a browser without push, notifications blocked) shows only the reason, never a switch
  - a worktree or test copy of the launcher shows that it sends no notifications, never a switch
  - Unknown on the kind and quiet switches until the saved switches are read
  - read when Settings opens, never polled

### `settings.usage-shows` Usage meter sheet

- **Root:** `data-surface`
- **Reach:** Settings › Appearance › Usage meter
- **Holds:** a switch each for Claude, Codex, Grok and Antigravity
- **Does:** each switch saves at once and applies on every device
- **States:** all off hides the Usage card

### `settings.launch-defaults` Launch defaults sheet

- **Root:** `data-surface`
- **Reach:** Settings › Agents › Launch defaults
- **Holds:**
  - Favorite agent, the one that keeps its own launch button on every project row
  - Visible agents, a switch per agent
  - Models in the dropdowns, a switch per catalog model
  - Launch presets, with a model, an effort and (for a model with context tiers) a context for a new one and a kebab on each saved one
  - Per agent, a row that opens that agent's sheet
- **Leads to:**
  - [Agent sheet](#settingsagent-agent-sheet) (an agent)
  - [Launch preset menu](#settingspreset-menu-launch-preset-menu) (preset kebab)

### `settings.preset-menu` Launch preset menu

- **Root:** `data-surface`
- **Reach:** the kebab on a saved launch preset
- **Holds:** Remove

### `settings.agent` Agent sheet

- **Root:** `data-surface`
- **Reach:** an agent in Launch defaults
- **Holds:**
  - the agent's model, effort and permission choices, and its verbose and debug switches
  - a note on how that agent signs in
- **Does:** the back arrow returns to Launch defaults

### `settings.chief` Chief sheet

- **Root:** `data-surface`
- **Reach:**
  - Settings › Agents › Chief
  - Chief settings in the chief's row menu
- **Holds:**
  - the chief's model and the worker cap, 0 to 10 (0: the chief starts no lanes on its own)
  - Count only chief-dispatched sessions
  - Automations, one switch each: Doorbell, Auto-drain queue, Chief job failures, Chief CI failures, Job self-heal, Weekly proposals, Grok Bot and Grok auto-switch
  - Fallback check (minutes, 0 = off): the launcher's backup wake for the chief
  - Autopilot (Off, Dry run or On, off by default): the launcher closes out a finished lane without waking the chief
  - Queue triggers, each off by default: Label (with its label name), Red CI and Schedule (with its entries, one per line: daily or a weekday, a time, the issue, an optional brief)
  - Timings, one number each: Re-ring after, Re-offer mail after, Hold turn end once per and Stall watchdog
  - Admission, one number each: Heavy lanes max, CPU busy above and Free memory needed, then a read-only line on what counts as heavy
  - a one-line explanation under every control
  - How the chief works, read-only: the loop strip (Lane ends, Doorbell, Inbox, Verify, Stop and plan, Drain next)
  - Right now: the live values (worker cap, doorbell, fallback ring, auto-drain, compact and the four timings), each a button to its setting
  - Asks you when, Never does and the fixed safety rules with their numbers
  - Grok Bot directive and Chief prompt, each with an Open button
- **Does:**
  - each switch saves when tapped and needs no restart
  - the fallback minutes save on change and are read by the next 30 s check
  - the Autopilot choice saves on change and is read by the next 30 s check
  - the trigger label and schedule entries save on change; a schedule line that cannot be read is refused and named
  - each timing saves on change, and a value outside its range is refused with its range named
  - each admission limit saves on change, a value outside its range is refused with its range named, and the chief reads it from its settings block
  - tapping a loop step shows one sentence about it, and tapping it again hides it
  - tapping a Right now value scrolls to its setting and focuses it
  - a saved setting updates Right now without a reload
- **States:** a setting that cannot be read says unknown, and a failed read says the whole account is unknown
- **Leads to:** [Document sheet](#settingsdocument-document-sheet) (Open on Grok Bot directive or Chief prompt)

### `settings.channels` Telegram sheet

- **Root:** `data-surface`
- **Reach:** Settings › Connections › Telegram
- **Holds:**
  - the bots, with a green dot while one runs, "Not listening" when a running bot's plugin server is gone and a "Needs you" chip when the automatic restart did not bring it back
  - Sessions: the switch that hides Telegram sessions from the Board and the session list
  - the checks, the profiles, the skills a bot can bind, the setup steps and what to do if the bot does not answer
- **States:** No bots yet, with the step that adds them
- **Leads to:** [Bot sheet](#settingschannel-bot-bot-sheet) (a bot)

### `settings.channel-bot` Bot sheet

- **Root:** `data-surface`
- **Reach:** a bot in the Telegram sheet
- **Holds:**
  - Restart bot
  - the bot's name, skill and model
  - Earlier conversations: Relay, Offer a resume when a chat starts and the idle close time
  - the bot's status, with a Listening check while it runs
- **Does:**
  - a running bot picks up a new skill or model when it restarts
  - a running bot that stays deaf is restarted once automatically, then flagged

### `settings.context-filter` Context filter sheet

- **Root:** `data-surface`
- **Reach:** Settings › Connections › Context filter
- **Holds:**
  - the mode, which applies at once to every coding-agent session on this PC
  - the coding agents it covers
  - the savings recorded
- **States:** No savings recorded yet

### `settings.google` Google connection group

- **Root:** `data-surface`
- **Reach:** Settings › Google Calendar
- **Holds:** one row for the Life OS Google Calendar sign-in: Connected, or a Missing, Expired or Unknown chip
- **Does:**
  - a tap opens the connection's detail sheet
  - Google is asked each time Settings opens, never on a poll
- **States:**
  - Checking… while an answer is awaited, when the row opens nothing
  - Unknown when the state could not be read; it never reads Connected
- **Leads to:** [Google connection sheet](#settingsgoogle-detail-google-connection-sheet) (the connection row)

### `settings.google-detail` Google connection sheet

- **Root:** `data-surface`
- **Reach:** Settings › Google Calendar › the connection row
- **Holds:**
  - Status, the masked account, Permissions and Last used
  - when not connected, the reason and the command that reconnects it
- **States:** Not known for any value that could not be read

### `settings.life-os-calendars` Writable calendars sheet

- **Root:** `data-surface`
- **Reach:**
  - Settings › Google Calendar › Writable calendars
  - the list needs the passkey, over Tailscale
- **Holds:** one switch per calendar the Google account can write to, the primary one first
- **Does:** a switch saves at once; skills write only to the calendars that are on
- **States:**
  - Reading your calendars while the list is awaited
  - why the list could not be read, with Retry; picked calendars stay listed so they can be turned off
  - Google lists no calendar this account can write to

### `settings.fleet-scope` Fleet scope sheet

- **Root:** `data-surface`
- **Reach:** Settings › Connections › Fleet scope
- **Holds:** a filter field and one switch per repo
- **Does:** a switch off makes the repo dormant for fleet-wide runs, and applies at once
- **States:** No repos match the filter, with a Clear filter button

### `settings.inspiration` Inspiration sheet

- **Root:** `data-surface`
- **Reach:** Settings › Connections › Inspiration
- **Holds:**
  - the latest digest
  - What you like, a note or the path of a file that holds it, with a Save note button
  - Newsletters, YouTube channels and X accounts, each with a list, an add form and a kebab per entry
  - X login, with a Log into X button
- **States:** unavailable, with the reason
- **Leads to:** [Inspiration entry menu](#settingsinspiration-menu-inspiration-entry-menu) (entry kebab)

### `settings.inspiration-menu` Inspiration entry menu

- **Root:** `data-surface`
- **Reach:** the kebab on a newsletter, channel or account
- **Holds:**
  - Edit
  - Remove
- **Leads to:** [Confirm dialog](#chromeconfirm-confirm-dialog) (Remove)

### `settings.tokens` API tokens sheet

- **Root:** `data-surface`
- **Reach:** Settings › Security › API tokens
- **Holds:**
  - tokens that each run one job from a link, with a label and the job to bind, and a Create token button
  - the new token's value, shown once, with a Copy button
  - the delegate token for an outside agent, with Turn on, Turn off and Regenerate
- **States:** No tokens yet

### `settings.folders` Folders sheet

- **Root:** `data-surface`
- **Reach:**
  - Settings › This PC › Folders
  - an empty Code or Life tab's Open Settings button
- **Holds:**
  - the Projects, Apps, Life OS and fleet-config folders
  - the hidden projects, one per line
  - the chat file folders, with an Add button and a kebab per folder
  - the Open files anywhere on this computer switch, with what it never opens
  - the skill sources beside Life OS, each with its name, skills folder and working folder and a kebab, and a form (name, skills folder, working folder) with Add source, Save source and Cancel

### `settings.skill-source-menu` Skill source menu

- **Root:** `data-surface`
- **Reach:** the kebab on a skill source
- **Holds:**
  - Edit, which loads the source into the form
  - Remove

### `settings.outbox-menu` Chat file folder menu

- **Root:** `data-surface`
- **Reach:** the kebab on a chat file folder
- **Holds:** Remove

### `settings.passkeys` Passkeys sheet

- **Root:** `data-surface`
- **Reach:** Settings › Security › Passkeys
- **Holds:**
  - Enroll this device, with the steps to open the enrollment window from the tray menu
  - the enrolled passkeys, each removable
- **States:** Checking while it reads

### `settings.terminal` Terminal sheet

- **Root:** `data-surface`
- **Reach:** Settings › This PC › Terminal
- **Holds:**
  - Terminal history in lines
  - Large file limit in MB
  - Allow the private network, a switch (off by default) that asks first
  - Also allow screen view without Tailscale, a switch (off by default) that asks first and works only with the one above on

### `settings.pc-load` PC load sheet

- **Root:** `data-surface`
- **Reach:** Settings › This PC › PC load
- **Holds:** Restart at night, a switch with From and Until times
- **States:** nothing restarts outside the window or while the health reading is unknown
- **Leads to:** [PC load, night restart on](#settingspc-load-on-pc-load-night-restart-on) (switch on)

### `settings.pc-load-on` PC load, night restart on

- **Root:** none — the same sheet with the switch on and the window shown.
- **States:** the row in Settings reads Night restart with the window, 21:00 to 06:30 by default

### `settings.hub` Local hub sheet

- **Root:** `data-surface`
- **Reach:** Settings › This PC › Local hub
- **Holds:**
  - a switch for the hub, the address in use and where it came from
  - the saved address, empty to use this PC's own, with a Use the local hub button that fills it
- **Does:**
  - the switch turns the hub off and on, keeping the saved address; saving an address switches it on
  - an address is checked against the hub before it is saved; a refused one says why and changes nothing
  - a saved address applies at once, with no restart
- **States:**
  - the row in Settings reads This PC for a loopback address, the hub's host and port otherwise, Off, or Not confirmed when the address cannot be read
  - the PC health dot reads unknown, with its reason, while the address is empty or nothing answers

### `settings.remote-power-guard` Admin rights needed sheet

- **Root:** `data-surface`
- **Reach:** the Hide shut down remotely switch, when Windows only lets an administrator change it
- **Holds:**
  - the command to paste into an elevated PowerShell, with a Copy command button
  - how to shut down on purpose from a Remote Desktop session
- **Does:** Done closes

## Gestures and keys

```mermaid
flowchart LR
  s159["Skill row swipe"]
  s160["Long-press hint"]
  s161["Screen control gestures"]
  s162["Hardware keyboard in Control"]
  s163["Escape and arrow keys"]
  s164["Composer send key"]
  s53(["Screen view · Screen view"])
  s112(["Skills card · Life tab"])
  s53 -->|"touch in Control"| s161
  s112 -->|"swipe a row"| s159
```

### `input.swipe-row` Skill row swipe

- **Root:** none — a gesture on a Life skill row, drawn inside the row.
- **Reach:** swipe a skill row on a touch screen
- **Holds:** a swipe right resumes the newest conversation, a swipe left starts a new one
- **Does:** past the full-swipe line a release commits the action; short of it the row rests open on its pane
- **States:** Resume is disabled with the reason No conversation yet for a skill with none
- **Why:** the frequent action sits on the leading edge, like a mail app; both are also the kebab's first items

### `input.long-press-hint` Long-press hint

- **Root:** none — a gesture that shows the existing toast.
- **Reach:** hold an icon-only control for half a second on a touch screen
- **Does:** toasts the control's title; the hold never triggers the control
- **Why:** a touch screen has no hover to show a title

### `input.screen-gestures` Screen control gestures

- **Root:** none — gestures on the Screen view's stage.
- **Reach:** touch the stage in Control
- **Holds:**
  - tap clicks, two quick taps double-click, a long press right-clicks, press and drag drags
  - two fingers scroll or pinch to zoom, a two-finger tap right-clicks
  - Trackpad moves a cursor by how far the finger travels
- **States:** a loupe follows the finger in Touch

### `input.hardware-keys` Hardware keyboard in Control

- **Root:** none — keys typed on a hardware keyboard while the Screen view is open.
- **Reach:** type with a keyboard attached while Control is on
- **Does:** the keys go to the PC; held modifiers clear after the next key

### `input.escape` Escape and arrow keys

- **Root:** none — keyboard paths on menus, pickers and overlays.
- **Reach:** a keyboard on a desktop browser
- **Does:**
  - Escape closes an open row menu, a model picker or the Changed files overlay
  - the arrow keys, Home and End move through a menu or a model picker, and Enter or Space picks
- **Why:** the menus follow the standard menu and listbox keyboard patterns

### `input.composer-send` Composer send key

- **Root:** none — a keyboard path on the composer's text box.
- **Reach:** Ctrl or Command with Enter in a composer that enables it
- **Does:** sends the message instead of adding a new line

## Link index

| From | Via | To |
|---|---|---|
| [Nav](#chromenav-nav) | Board | [Board tab](#boardtab-board-tab) |
| [Nav](#chromenav-nav) | Code | [Code tab](#codetab-code-tab) |
| [Nav](#chromenav-nav) | Life | [Life tab](#lifeostab-life-tab) |
| [Nav](#chromenav-nav) | Apps | [Apps tab](#appstab-apps-tab) |
| [Nav](#chromenav-nav) | Jobs | [Jobs tab](#jobstab-jobs-tab) |
| [Page header](#chromepage-head-page-header) | CPU reading | [PC load sheet](#chromecpu-sheet-pc-load-sheet) |
| [Page header](#chromepage-head-page-header) | gear | [Settings page](#settingspane-settings-page) |
| [PC load sheet](#chromecpu-sheet-pc-load-sheet) | Screen | [Screen view](#screenview-screen-view) |
| [PC load sheet](#chromecpu-sheet-pc-load-sheet) | Restart on a flagged process | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [Security group](#sharedsecurity-security-group) | Password | [Set password sheet](#sharedset-password-set-password-sheet) |
| [Security group](#sharedsecurity-security-group) | Passkeys | [Passkeys sheet](#settingspasskeys-passkeys-sheet) |
| [Security group](#sharedsecurity-security-group) | API tokens | [API tokens sheet](#settingstokens-api-tokens-sheet) |
| [Code tab](#codetab-code-tab) | Usage card | [Usage card](#codeusage-usage-card) |
| [Code tab](#codetab-code-tab) | Sessions card | [Sessions card](#codesessions-sessions-card) |
| [Code tab](#codetab-code-tab) | Projects card | [Projects card](#codeprojects-projects-card) |
| [Code tab](#codetab-code-tab) | wide window with no session open | [Session detail, empty](#codedetail-empty-session-detail-empty) |
| [Usage card](#codeusage-usage-card) | tap the meters | [Usage sheet](#codeusage-sheet-usage-sheet) |
| [Usage card](#codeusage-usage-card) | card menu | [Usage menu](#codeusage-menu-usage-menu) |
| [Usage menu](#codeusage-menu-usage-menu) | Usage details | [Usage sheet](#codeusage-sheet-usage-sheet) |
| [Usage menu](#codeusage-menu-usage-menu) | History | [History sheet](#codehistory-sheet-history-sheet) |
| [Sessions card](#codesessions-sessions-card) | tap a row | [Session view](#terminaloverlay-session-view) |
| [Sessions card](#codesessions-sessions-card) | row kebab | [Session row menu](#codesession-menu-session-row-menu) |
| [Sessions card](#codesessions-sessions-card) | chief kebab | [Chief row menu](#codechief-menu-chief-row-menu) |
| [Sessions card](#codesessions-sessions-card) | Telegram row | [Telegram sessions list](#codechannel-list-telegram-sessions-list) |
| [Sessions card](#codesessions-sessions-card) | Show projects | [Projects card](#codeprojects-projects-card) |
| [Session row menu](#codesession-menu-session-row-menu) | Terminal and Chat | [Session view](#terminaloverlay-session-view) |
| [Session row menu](#codesession-menu-session-row-menu) | Background tasks | [Background tasks sheet](#terminalbg-tasks-sheet-background-tasks-sheet) |
| [Session row menu](#codesession-menu-session-row-menu) | Links | [Links sheet](#terminallinks-sheet-links-sheet) |
| [Session row menu](#codesession-menu-session-row-menu) | Rename | [Rename session](#terminalrename-dialog-rename-session) |
| [Session row menu](#codesession-menu-session-row-menu) | Restart | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [Chief row menu](#codechief-menu-chief-row-menu) | Chief settings | [Chief sheet](#settingschief-chief-sheet) |
| [Chief row menu](#codechief-menu-chief-row-menu) | Restart or Stop | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [Projects card](#codeprojects-projects-card) | model picker | [Launch model menu](#codemodel-menu-launch-model-menu) |
| [Projects card](#codeprojects-projects-card) | row kebab | [Project row menu](#codeproject-menu-project-row-menu) |
| [Projects card](#codeprojects-projects-card) | Sync all | [Sync all sheet](#codegit-sync-sheet-sync-all-sheet) |
| [Projects card](#codeprojects-projects-card) | launching on a repo that is behind | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [Projects card](#codeprojects-projects-card) | Open Settings | [Folders sheet](#settingsfolders-folders-sheet) |
| [Launch model menu](#codemodel-menu-launch-model-menu) | preset picker | [Launch preset menu](#codepreset-menu-launch-preset-menu) |
| [Launch model menu](#codemodel-menu-launch-model-menu) | models and presets come from here | [Launch defaults sheet](#settingslaunch-defaults-launch-defaults-sheet) |
| [Project row menu](#codeproject-menu-project-row-menu) | Show changes | [Changed files overlay](#codechanges-overlay-changed-files-overlay) |
| [Changed files overlay](#codechanges-overlay-changed-files-overlay) | nothing changed | [Changed files, nothing to show](#codechanges-empty-changed-files-nothing-to-show) |
| [Changed files overlay](#codechanges-overlay-changed-files-overlay) | file kebab | [Changed file menu](#codechanges-file-menu-changed-file-menu) |
| [Changed files overlay](#codechanges-overlay-changed-files-overlay) | project file row kebab | [Project changed file menu](#codechanges-row-menu-project-changed-file-menu) |
| [Changed files overlay](#codechanges-overlay-changed-files-overlay) | bar kebab | [Changed files bar menu](#codechanges-bar-menu-changed-files-bar-menu) |
| [Project changed file menu](#codechanges-row-menu-project-changed-file-menu) | Discard changes or Delete file | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [Changed files bar menu](#codechanges-bar-menu-changed-files-bar-menu) | a Discard all choice | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [Session view](#terminaloverlay-session-view) | Chat mode | [Chat mode](#chatoverlay-chat-mode) |
| [Session view](#terminaloverlay-session-view) | actions menu | [Session actions menu](#terminalsession-menu-session-actions-menu) |
| [Session view](#terminaloverlay-session-view) | model chip | [Switch model sheet](#terminalmodel-sheet-switch-model-sheet) |
| [Session view](#terminaloverlay-session-view) | composer attach | [Attach menu](#terminalattach-menu-attach-menu) |
| [Session view](#terminaloverlay-session-view) | composer keys | [On-screen keys](#terminalkeys-popover-on-screen-keys) |
| [Chat mode](#chatoverlay-chat-mode) | an agent question | [Agent question card](#chatquestion-card-agent-question-card) |
| [Chat mode](#chatoverlay-chat-mode) | a plan for approval | [Plan card](#chatplan-card-plan-card) |
| [Chat mode](#chatoverlay-chat-mode) | /resume | [Resume a session card](#chatresume-card-resume-a-session-card) |
| [Chat mode](#chatoverlay-chat-mode) | queued chip | [Queued messages sheet](#chatpending-sheet-queued-messages-sheet) |
| [Chat mode](#chatoverlay-chat-mode) | tap an image | [Image lightbox](#chatlightbox-image-lightbox) |
| [Chat mode](#chatoverlay-chat-mode) | tap a file chip | [File chip menu](#chatfile-menu-file-chip-menu) |
| [Chat mode](#chatoverlay-chat-mode) | tap a folder chip | [Folder view](#chatfolder-view-folder-view) |
| [Chat mode](#chatoverlay-chat-mode) | tap an HTML file | [HTML viewer](#chathtml-viewer-html-viewer) |
| [Chat mode](#chatoverlay-chat-mode) | Summarize and read | [Reply summary](#readbacksummary-modal-reply-summary) |
| [Chat mode](#chatoverlay-chat-mode) | sending a message that is already queued | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [Session actions menu](#terminalsession-menu-session-actions-menu) | Rename | [Rename session](#terminalrename-dialog-rename-session) |
| [Session actions menu](#terminalsession-menu-session-actions-menu) | Download snapshot | [Snapshot sheet](#terminalsnapshot-sheet-snapshot-sheet) |
| [Session actions menu](#terminalsession-menu-session-actions-menu) | Changed files | [Changed files overlay](#codechanges-overlay-changed-files-overlay) |
| [Session actions menu](#terminalsession-menu-session-actions-menu) | Background tasks | [Background tasks sheet](#terminalbg-tasks-sheet-background-tasks-sheet) |
| [Session actions menu](#terminalsession-menu-session-actions-menu) | Links | [Links sheet](#terminallinks-sheet-links-sheet) |
| [Session actions menu](#terminalsession-menu-session-actions-menu) | Summarize and read | [Reply summary](#readbacksummary-modal-reply-summary) |
| [Session actions menu](#terminalsession-menu-session-actions-menu) | Stop and kill on the chief or a Telegram session | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [Plan card](#chatplan-card-plan-card) | a plan waiting for you | [Waiting plan panel](#chatplan-panel-waiting-plan-panel) |
| [File chip menu](#chatfile-menu-file-chip-menu) | Open an image | [Image lightbox](#chatlightbox-image-lightbox) |
| [File chip menu](#chatfile-menu-file-chip-menu) | Open a text, Markdown or HTML file | [HTML viewer](#chathtml-viewer-html-viewer) |
| [File chip menu](#chatfile-menu-file-chip-menu) | Show changes | [Changed files overlay](#codechanges-overlay-changed-files-overlay) |
| [Folder view](#chatfolder-view-folder-view) | Open a file or image | [HTML viewer](#chathtml-viewer-html-viewer) |
| [Screen view](#screenview-screen-view) | keyboard | [Screen keys](#screenkeys-screen-keys) |
| [Screen view](#screenview-screen-view) | quality | [Quality sheet](#screenquality-sheet-quality-sheet) |
| [Screen view](#screenview-screen-view) | Paste to PC | [Paste to PC sheet](#screenpaste-sheet-paste-to-pc-sheet) |
| [Screen view](#screenview-screen-view) | touch in Control | [Screen control gestures](#inputscreen-gestures-screen-control-gestures) |
| [Quality sheet](#screenquality-sheet-quality-sheet) | Readout on | [Readout](#screenreadout-readout) |
| [Board tab](#boardtab-board-tab) | the morning card | [Overnight since 22:00](#boarddigest-overnight-since-2200) |
| [Board tab](#boardtab-board-tab) | Backlog | [Backlog card](#boardbacklog-backlog-card) |
| [Board tab](#boardtab-board-tab) | Since you last looked | [Since you last looked](#boardjournal-since-you-last-looked) |
| [Board tab](#boardtab-board-tab) | Chief's plan | [Chief's plan card](#boardchief-plan-chiefs-plan-card) |
| [Board tab](#boardtab-board-tab) | Claude's turn | [Claude's turn card](#boardclaude-turn-claudes-turn-card) |
| [Board tab](#boardtab-board-tab) | Ideas | [Ideas card](#boardideas-ideas-card) |
| [Board tab](#boardtab-board-tab) | Playbooks | [Playbooks card](#boardplaybooks-playbooks-card) |
| [Board tab](#boardtab-board-tab) | Leftover worktrees | [Leftover worktrees card](#boardworktrees-leftover-worktrees-card) |
| [Board tab](#boardtab-board-tab) | Your turn | [Your turn card](#boardyour-turn-your-turn-card) |
| [Board tab](#boardtab-board-tab) | PRs and jobs | [PRs and jobs card](#boardprs-jobs-prs-and-jobs-card) |
| [Board tab](#boardtab-board-tab) | Done today | [Done today card](#boarddone-done-today-card) |
| [Board tab](#boardtab-board-tab) | project filter | [Project filter suggestions](#boardrepo-list-project-filter-suggestions) |
| [Backlog card](#boardbacklog-backlog-card) | Start with | [Start with menu](#boardmodel-menu-start-with-menu) |
| [Backlog card](#boardbacklog-backlog-card) | row kebab | [Issue row menu](#boardissue-menu-issue-row-menu) |
| [Issue row menu](#boardissue-menu-issue-row-menu) | Start with playbook | [Start with a playbook sheet](#boardplaybook-start-start-with-a-playbook-sheet) |
| [Overnight since 22:00](#boarddigest-overnight-since-2200) | Answer | [Chief answer sheet](#boardanswer-sheet-chief-answer-sheet) |
| [Overnight since 22:00](#boarddigest-overnight-since-2200) | merged or failed | [Done today card](#boarddone-done-today-card) |
| [Overnight since 22:00](#boarddigest-overnight-since-2200) | red CI | [PRs and jobs card](#boardprs-jobs-prs-and-jobs-card) |
| [Overnight since 22:00](#boarddigest-overnight-since-2200) | sessions running | [Claude's turn card](#boardclaude-turn-claudes-turn-card) |
| [Chief's plan card](#boardchief-plan-chiefs-plan-card) | a row's note | [Plan note sheet](#boardplan-note-sheet-plan-note-sheet) |
| [Chief's plan card](#boardchief-plan-chiefs-plan-card) | a question | [Chief answer sheet](#boardanswer-sheet-chief-answer-sheet) |
| [Claude's turn card](#boardclaude-turn-claudes-turn-card) | tap a session | [Session drawer](#boarddrawer-session-drawer) |
| [Claude's turn card](#boardclaude-turn-claudes-turn-card) | Finished fold | [Finished sessions](#boardfinished-group-finished-sessions) |
| [Finished sessions](#boardfinished-group-finished-sessions) | row tap | [Session drawer](#boarddrawer-session-drawer) |
| [Leftover worktrees card](#boardworktrees-leftover-worktrees-card) | See changes | [Changed files overlay](#codechanges-overlay-changed-files-overlay) |
| [Leftover worktrees card](#boardworktrees-leftover-worktrees-card) | Remove | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [Ideas card](#boardideas-ideas-card) | tap an idea | [Idea sheet](#boardidea-sheet-idea-sheet) |
| [Playbooks card](#boardplaybooks-playbooks-card) | the kebab on a playbook | [Playbook row menu](#boardplaybook-menu-playbook-row-menu) |
| [Playbook row menu](#boardplaybook-menu-playbook-row-menu) | Delete | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [Your turn card](#boardyour-turn-your-turn-card) | tap a session | [Session drawer](#boarddrawer-session-drawer) |
| [Your turn card](#boardyour-turn-your-turn-card) | an owner group's answer button | [Chief answer sheet](#boardanswer-sheet-chief-answer-sheet) |
| [PRs and jobs card](#boardprs-jobs-prs-and-jobs-card) | a job run | [Job sheet](#jobsjob-sheet-job-sheet) |
| [Done today card](#boarddone-done-today-card) | File a fix | [File a fix sheet](#boardproof-fix-sheet-file-a-fix-sheet) |
| [Session drawer](#boarddrawer-session-drawer) | the steer row | [Drawer steer row](#boarddrawer-steer-drawer-steer-row) |
| [Session drawer](#boarddrawer-session-drawer) | kebab | [Drawer menu](#boarddrawer-menu-drawer-menu) |
| [Session drawer](#boarddrawer-session-drawer) | Chat or Terminal | [Session view](#terminaloverlay-session-view) |
| [Drawer steer row](#boarddrawer-steer-drawer-steer-row) | Restart | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [Drawer menu](#boarddrawer-menu-drawer-menu) | Stop | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [Jobs tab](#jobstab-jobs-tab) | Next up | [Next up card](#jobsnext-up-next-up-card) |
| [Jobs tab](#jobstab-jobs-tab) | Jobs | [Jobs card](#jobslist-jobs-card) |
| [Jobs tab](#jobstab-jobs-tab) | wide window with no job open | [This week pane](#jobsweek-pane-this-week-pane) |
| [Next up card](#jobsnext-up-next-up-card) | a row | [Job sheet](#jobsjob-sheet-job-sheet) |
| [Next up card](#jobsnext-up-next-up-card) | header | [Schedule sheet](#jobsagenda-sheet-schedule-sheet) |
| [Schedule sheet](#jobsagenda-sheet-schedule-sheet) | a fire | [Job sheet](#jobsjob-sheet-job-sheet) |
| [Jobs card](#jobslist-jobs-card) | tap a row | [Job sheet](#jobsjob-sheet-job-sheet) |
| [Jobs card](#jobslist-jobs-card) | row kebab | [Job row menu](#jobsjob-menu-job-row-menu) |
| [Jobs card](#jobslist-jobs-card) | Sort and filter | [Sort and filter sheet](#jobssort-sheet-sort-and-filter-sheet) |
| [Jobs card](#jobslist-jobs-card) | Add job | [Add or edit job](#jobsjob-dialog-add-or-edit-job) |
| [Job row menu](#jobsjob-menu-job-row-menu) | Run now on a job that needs confirmation | [Confirm a job run](#jobsconfirm-run-confirm-a-job-run) |
| [Job row menu](#jobsjob-menu-job-row-menu) | Edit | [Add or edit job](#jobsjob-dialog-add-or-edit-job) |
| [Job row menu](#jobsjob-menu-job-row-menu) | Remove | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [Job sheet](#jobsjob-sheet-job-sheet) | Kill stuck run | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [Job sheet](#jobsjob-sheet-job-sheet) | Run now with parameters | [Run job dialog](#jobsrun-dialog-run-job-dialog) |
| [Job sheet](#jobsjob-sheet-job-sheet) | Run now on a confirm job | [Confirm a job run](#jobsconfirm-run-confirm-a-job-run) |
| [Apps tab](#appstab-apps-tab) | Running | [Running card](#appsrunning-running-card) |
| [Apps tab](#appstab-apps-tab) | Other ports | [Other ports card](#appsother-ports-other-ports-card) |
| [Apps tab](#appstab-apps-tab) | Apps | [Apps card](#appsapps-apps-card) |
| [Apps tab](#appstab-apps-tab) | Trays | [Trays card](#appstrays-trays-card) |
| [Apps tab](#appstab-apps-tab) | Mini apps | [Mini apps card](#appsmini-apps-mini-apps-card) |
| [Apps tab](#appstab-apps-tab) | Performance | [Performance card](#appsperf-performance-card) |
| [Running card](#appsrunning-running-card) | row kebab | [Running app menu](#appsrunning-menu-running-app-menu) |
| [Running card](#appsrunning-running-card) | Other ports row | [Other ports sheet](#appsother-ports-sheet-other-ports-sheet) |
| [Running app menu](#appsrunning-menu-running-app-menu) | Stop | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [Other ports sheet](#appsother-ports-sheet-other-ports-sheet) | row kebab | [Listener menu](#appslistener-menu-listener-menu) |
| [Listener menu](#appslistener-menu-listener-menu) | Stop process | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [Apps card](#appsapps-apps-card) | row kebab | [App row menu](#appsapp-menu-app-row-menu) |
| [Apps card](#appsapps-apps-card) | Scan for new apps | [New entries sheet](#appsscan-sheet-new-entries-sheet) |
| [App row menu](#appsapp-menu-app-row-menu) | Rename | [Rename app](#appsrename-dialog-rename-app) |
| [App row menu](#appsapp-menu-app-row-menu) | Remove | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [Trays card](#appstrays-trays-card) | row kebab | [App row menu](#appsapp-menu-app-row-menu) |
| [Trays card](#appstrays-trays-card) | Scan for trays | [New entries sheet](#appsscan-sheet-new-entries-sheet) |
| [Mini apps card](#appsmini-apps-mini-apps-card) | Scan for mini apps | [New entries sheet](#appsscan-sheet-new-entries-sheet) |
| [Life tab](#lifeostab-life-tab) | Skills | [Skills card](#lifeosskills-skills-card) |
| [Life tab](#lifeostab-life-tab) | a skill source's card | [Skill source cards](#lifeossources-skill-source-cards) |
| [Life tab](#lifeostab-life-tab) | Conversations | [Conversations group](#lifeosconversations-conversations-group) |
| [Life tab](#lifeostab-life-tab) | Weekly recap | [Weekly recap card](#lifeosrecap-weekly-recap-card) |
| [Skills card](#lifeosskills-skills-card) | model picker | [Skill launch model menu](#lifeosmodel-menu-skill-launch-model-menu) |
| [Skills card](#lifeosskills-skills-card) | row kebab | [Skill row menu](#lifeosskill-menu-skill-row-menu) |
| [Skills card](#lifeosskills-skills-card) | swipe a row | [Skill row swipe](#inputswipe-row-skill-row-swipe) |
| [Skills card](#lifeosskills-skills-card) | Open Settings | [Folders sheet](#settingsfolders-folders-sheet) |
| [Skill row menu](#lifeosskill-menu-skill-row-menu) | Read | [Skill browser](#lifeosbrowser-skill-browser) |
| [Skill row menu](#lifeosskill-menu-skill-row-menu) | Conversations | [Conversations group](#lifeosconversations-conversations-group) |
| [Skill row menu](#lifeosskill-menu-skill-row-menu) | Restart Telegram session | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [Conversations group](#lifeosconversations-conversations-group) | a row | [Conversation sheet](#lifeosconvo-sheet-conversation-sheet) |
| [Conversations group](#lifeosconversations-conversations-group) | Archived | [Archived conversations](#lifeosarchived-archived-conversations) |
| [Conversations group](#lifeosconversations-conversations-group) | System | [System conversations](#lifeossystem-system-conversations) |
| [Conversations group](#lifeosconversations-conversations-group) | Start new conversation with no skill in scope | [Start new in](#lifeosstart-picker-start-new-in) |
| [Conversation sheet](#lifeosconvo-sheet-conversation-sheet) | Read | [Conversation viewer](#lifeosconvo-viewer-conversation-viewer) |
| [Conversation sheet](#lifeosconvo-sheet-conversation-sheet) | model row | [Model for this resume](#lifeosresume-model-sheet-model-for-this-resume) |
| [Conversation sheet](#lifeosconvo-sheet-conversation-sheet) | Open raw | [File viewer](#lifeosdoc-file-viewer) |
| [Conversation sheet](#lifeosconvo-sheet-conversation-sheet) | Delete | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [Skill source cards](#lifeossources-skill-source-cards) | a skill row | [Start a source skill](#lifeossource-launch-start-a-source-skill) |
| [Skill source cards](#lifeossources-skill-source-cards) | the missing-folder line | [Folders sheet](#settingsfolders-folders-sheet) |
| [Conversation viewer](#lifeosconvo-viewer-conversation-viewer) | close returns to the sheet it opened under | [Conversation sheet](#lifeosconvo-sheet-conversation-sheet) |
| [Skill browser](#lifeosbrowser-skill-browser) | a file | [File viewer](#lifeosdoc-file-viewer) |
| [File viewer](#lifeosdoc-file-viewer) | Delete log | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [Settings page](#settingspane-settings-page) | Screen time | [Screen time sheet](#settingsscreen-time-screen-time-sheet) |
| [Settings page](#settingspane-settings-page) | Usage | [Usage sheet](#settingsusage-usage-sheet) |
| [Settings page](#settingspane-settings-page) | a document | [Document sheet](#settingsdocument-document-sheet) |
| [Settings page](#settingspane-settings-page) | the Data structure group | [Data structure group](#settingsdata-structure-data-structure-group) |
| [Settings page](#settingspane-settings-page) | Usage meter | [Usage meter sheet](#settingsusage-shows-usage-meter-sheet) |
| [Settings page](#settingspane-settings-page) | Launch defaults | [Launch defaults sheet](#settingslaunch-defaults-launch-defaults-sheet) |
| [Settings page](#settingspane-settings-page) | Chief | [Chief sheet](#settingschief-chief-sheet) |
| [Settings page](#settingspane-settings-page) | the Google Calendar group | [Google connection group](#settingsgoogle-google-connection-group) |
| [Settings page](#settingspane-settings-page) | Writable calendars | [Writable calendars sheet](#settingslife-os-calendars-writable-calendars-sheet) |
| [Settings page](#settingspane-settings-page) | Telegram | [Telegram sheet](#settingschannels-telegram-sheet) |
| [Settings page](#settingspane-settings-page) | Context filter | [Context filter sheet](#settingscontext-filter-context-filter-sheet) |
| [Settings page](#settingspane-settings-page) | Fleet scope | [Fleet scope sheet](#settingsfleet-scope-fleet-scope-sheet) |
| [Settings page](#settingspane-settings-page) | Inspiration | [Inspiration sheet](#settingsinspiration-inspiration-sheet) |
| [Settings page](#settingspane-settings-page) | Password | [Set password sheet](#sharedset-password-set-password-sheet) |
| [Settings page](#settingspane-settings-page) | API tokens | [API tokens sheet](#settingstokens-api-tokens-sheet) |
| [Settings page](#settingspane-settings-page) | Folders | [Folders sheet](#settingsfolders-folders-sheet) |
| [Settings page](#settingspane-settings-page) | Passkeys | [Passkeys sheet](#settingspasskeys-passkeys-sheet) |
| [Settings page](#settingspane-settings-page) | Terminal | [Terminal sheet](#settingsterminal-terminal-sheet) |
| [Settings page](#settingspane-settings-page) | PC load | [PC load sheet](#settingspc-load-pc-load-sheet) |
| [Settings page](#settingspane-settings-page) | Local hub | [Local hub sheet](#settingshub-local-hub-sheet) |
| [Settings page](#settingspane-settings-page) | Hide shut down remotely, when Windows needs administrator rights | [Admin rights needed sheet](#settingsremote-power-guard-admin-rights-needed-sheet) |
| [Data structure group](#settingsdata-structure-data-structure-group) | a database row | [Data structure sheet](#settingsdata-structure-sheet-data-structure-sheet) |
| [Launch defaults sheet](#settingslaunch-defaults-launch-defaults-sheet) | an agent | [Agent sheet](#settingsagent-agent-sheet) |
| [Launch defaults sheet](#settingslaunch-defaults-launch-defaults-sheet) | preset kebab | [Launch preset menu](#settingspreset-menu-launch-preset-menu) |
| [Chief sheet](#settingschief-chief-sheet) | Open on Grok Bot directive or Chief prompt | [Document sheet](#settingsdocument-document-sheet) |
| [Telegram sheet](#settingschannels-telegram-sheet) | a bot | [Bot sheet](#settingschannel-bot-bot-sheet) |
| [Google connection group](#settingsgoogle-google-connection-group) | the connection row | [Google connection sheet](#settingsgoogle-detail-google-connection-sheet) |
| [Inspiration sheet](#settingsinspiration-inspiration-sheet) | entry kebab | [Inspiration entry menu](#settingsinspiration-menu-inspiration-entry-menu) |
| [Inspiration entry menu](#settingsinspiration-menu-inspiration-entry-menu) | Remove | [Confirm dialog](#chromeconfirm-confirm-dialog) |
| [PC load sheet](#settingspc-load-pc-load-sheet) | switch on | [PC load, night restart on](#settingspc-load-on-pc-load-night-restart-on) |
