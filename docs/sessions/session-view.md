# Session view — reference

The session view is the launcher's main interaction surface for a running coding session: one full-screen overlay over the Coding tab, with two modes — **Terminal** and **Chat** — and a shared bar. This page is the durable reference; the README carries a short summary and links here.

Contents: [Opening a session](#opening-a-session) · [The shared bar and menu](#the-shared-bar-and-menu) · [Quit session](#quit-session) · [Terminal ⇄ Chat](#terminal--chat) · [Chat mode: reading](#chat-mode-reading) · [Live refresh](#live-refresh) · [Loading older and newer turns](#loading-older-and-newer-turns) · [Answering a question the agent asks](#answering-a-question-the-agent-asks) · [Approving a plan from the phone](#approving-a-plan-from-the-phone) · [Resuming a session](#resuming-a-session) · [Sending from Chat](#sending-from-chat) · [Detached sessions](#detached-sessions) · [Rename and link](#rename-and-link) · [Agent readers and their limits](#agent-readers-and-their-limits)

## Opening a session

The Code tab's Sessions card lists running sessions, the chief's row first, on the Life tab's conversation row: the title and one line of `folder · model · status · age · up uptime` (the model is the short name the session runs now, or absent when unknown; the Board's status word and last-activity age through `glance.js::sessionStatusParts`, the word dropped where the chip says it; the age and `up uptime` are figures in the vendored `.action-row-meta-tail`, so on a narrow row the folder ellipsizes, then the model goes, then `up uptime`, then the folder, and only then does the status word end in an ellipsis; a figure that shows is whole). Chips only for exceptions: the Board's `needs you` or `stalled`, a red `down`, and a neutral `detached` on a detached session. No avatar and no sign of which agent runs the session. Before the kebab sit two rings 4px apart, drawn by the one component the session view's header also uses (`session-rings.js`), with no legend and no click: hovering (or holding a finger) says the details. The first is the session's [CPU share](lane-cpu.md) while the agent's turn is in flight; otherwise the same track holds an icon: a moon when idle (the chief's `standing by` included), a pause sign when the turn ended and it waits for you, a check when it finished, a red cross from a Quit until the row leaves, a question mark when the status cannot be read. The second is the context window in use, always there: neutral under 30%, orange from 30%, red from 50%, a dash when unknown (the list reads the figure the statusline last saved for the conversation, `context_percent` on `/api/claude-code/sessions`). On a touch screen a row swipes right to Stop and left to Copy link; with a mouse the whole row highlights on hover. Each row has one **⋮ kebab**, in one column across the rows. It opens a floating menu of icon + label rows:

- **⌨ Terminal** — full-control rows only.
- **💬 Chat** — every row whose agent has a transcript reader.
- **✏️ Rename / link**.
- **✕ Stop-and-kill**.

Tapping the kebab opens the menu and never the session. **Tap the row itself** to open the session view in the mode it was last viewed in:

- A row opens in the view it was last in; one never opened starts in Chat wherever its agent has a transcript reader, or in Terminal when **Settings › Sessions › Open in Chat** is off (`open_sessions_in_chat`, on by default). On a desktop browser, Terminal is in the page, or the PC window with **Open in a new window** on (`open_sessions_in_window`, off by default); the row's ⋮ menu **Open in new window** opens that window on demand, on a desktop browser only.
- A detached row whose agent has a transcript reader — Claude, Codex, Grok Build, Pi, Antigravity CLI and GitHub Copilot CLI — opens in Chat.
- **Every** row opens, including a detached one of an agent with no reader: both mode segments are greyed and Chat shows the reason, because the view is where that session's Rename and Stop live.

The Board tab's drill-down drawer offers the same four actions as one row of equal buttons.

### Opening a conversation from another app

Another fleet app links to a Claude conversation as `https://<launcher>/#resume/<conversation-id>`, or `#resume/<conversation-id>?project=<coding project id>` when it knows the project. Opening the link shows that conversation in this session view, and the browser's Back returns to the app that linked it (the hash is cleared once read, so a reload never re-runs it).

- One call, `GET /api/claude-code/resolve-conversation/<id>`, finds the transcript (`~/.claude/projects/<folder>/<id>.jsonl`), the Coding project whose folder it ran in, and the live session already on it.
- **A live session on that conversation opens as it is.** No second session starts: a resume launch re-checks under a per-conversation lock and refuses with a 409 when one is live. Where the session list can't name the session (several sessions share a folder and none has a hook row), Claude Code's per-process registry still says a running process holds the conversation. The link then pairs that process with its session by start time, and when it can't, the toast says the conversation is already running and nothing is launched.
- **Otherwise it launches that project resumed** (`claude --resume <id>`) and opens the new session. A conversation of any age resumes: the launch checks that one transcript, not the conversation list, which shows the newest only.
- An unknown id (the toast names its first 8 characters), a folder that is not a Coding project, or a print-mode conversation each get their own toast. An unreadable session list is a 503, and nothing launches while it is unreadable.
- The link carries the id only, never a token; the route keeps the Tailscale and passkey gate of every session open.
- Timing: the server logs `resolve-conversation <id8>: … (located N ms, total N ms)` and the page logs `[resume-link] live|launched <id8>: overlay open in N ms` to the console. On this box the resolve takes under 15 ms.

## The shared bar and menu

The bar carries *‹* back (labelled *Back to Life*, *Back to Board* and so on: it returns to the tab the view was opened from, scrolled where it was, and to Code after a link straight to a session), the title, an icon-only **Terminal ⇄ Chat** toggle, and the **⋮** menu:

The menu holds every session command, under one name in every menu of the app (the `SESSION_COMMANDS` table in `static/shared/session-kinds.js`): the commands first, mildest to most destructive, then what only shows something, then **Quit session** last. The Coding tab's row menu is the subset for managing many sessions at once: it has no **Interrupt**, and of the view items only Issue, Brief, Background tasks, Links and Processes.

On a **phone** (a touch screen up to 520px wide) both menus open whole, without scrolling, because what a desktop or another gesture does better is left out. Every other screen keeps every item.

| Menu | Not on a phone | Instead |
| --- | --- | --- |
| Row | Copy link (any touch screen) | swipe the row left |
| Row | Background tasks, Links, Processes | the session view's own menu |
| Row, session view | Copy path | a desktop |
| Session view | Download snapshot | a desktop |
| Session view | Show repo diff | the link at the top of Changed files |
| Session view | Summarize & read | the choice Read aloud offers |


- **Rename · Copy link · Copy path · Quit session** — always (Copy path where the session has a folder).
- **Compact and quit** — for a full-control Claude session other than the chief's and a Telegram one, and **Restart** — for a session the server says can resume (the chief has its own).
- **Interrupt** — first, for a full-control session. It presses the agent's interrupt key in its terminal (Esc, or Ctrl+C for Grok Build, which ignores Esc), which ends its current action and leaves the session open, and works in Chat too with no terminal connected. Nothing can see the agent take the key, so the toast names the key that was sent, not that the agent stopped. A detached session and a hidden Telegram session have none, and in Chat a Claude session whose turn has finished hides it.
- Every item's tap is counted in the usage log under its own constant id (`terminal.session-menu.stop` and the like).
- **Issue `repo#N`** — in both menus, for a session whose active-issue marker names one. It opens the issue in a new tab on the host the repo's `origin` remote names: `/issues/N` on GitHub, GitLab's `/-/issues/N` on any other host. The server builds the link (`issue_url` on the session list), and a remote that names no web host gives no item.
- **Brief** — in both menus, for a lane whose issue has a dispatch brief on file. It shows the text as Markdown in the file viewer. Briefs are kept per issue (the newest 100), so a lane started again shows its newest one. `GET /api/claude-code/sessions/{sid}/brief` returns it, passkey-gated, and answers 404 for a session with no issue or no brief.
- **Download snapshot** — for any agent with a transcript reader, in either mode. See [Download snapshot](#download-snapshot).
- **Hide steps** (or **Show steps** once hidden) and **Hide automatic** (or **Show automatic**) — while Chat is showing.
- **Compact** — for a Claude session. One tap sends `/compact` through the same verified input route as Chat's Send, in either mode, and the toast says whether it landed.
- **Changed files** — for any agent with a transcript reader, in either mode. See [Changed files](#changed-files).
- **Background tasks** — for a Claude session, in either mode and in the Coding tab's row menu. See [Background tasks](#background-tasks).

- **Links** — for any agent with a transcript reader, in either mode and in the Coding tab's row menu. See [Links](#links).
- **Processes** — for a session with a CPU reading, in either mode and in the Coding tab's row menu: the processes behind its [CPU share](lane-cpu.md#processes).
- **Hand to chief** or **Release from chief** — whichever applies, in either mode and in the Coding tab's row menu. See [Hand to chief](#hand-to-chief).
- **Read aloud** and **Summarize & read** — in either mode. Read aloud turns into **Stop reading** while speech plays, and the ⋮ button pulses green so a read in progress shows with the menu closed. Summarize & read appears once the hub answers its health probe; on a phone Read aloud then asks which of the two in a small sheet. See [Read aloud](interactive-terminal.md).

The phone's floating tab bar hides while the session view is open.

## Hand to chief

A session you started can become one of the Chief's lanes, and a lane can come back to you, from either ⋮ menu.

- **Hand to chief** marks the session in fleet-config's `chief-managed.json` with its repo and issue, then posts one `lane-handed` event to the chief's mailbox, so the chief adds the lane to its plan. The session's turn ends go to the chief from then on, it counts against the worker cap, and its own questions go to the chief instead of a card. The issue is read off the session: its active-issue marker, else its `<repo>-wt-<N>` folder, else its branch (`fix/58-...`), unless another session has claimed that branch's issue. When nothing names one, a small dialog asks for the number.
- **Release from chief** removes the mark, so turn ends notify you again, and posts one `lane-released` event so the chief drops the lane. The session keeps running.
- **The chief chip.** A session the chief manages wears a neutral `chief` chip on its row in the Code list and on its Board card.
- **Where neither shows.** The chief's own session, a Telegram session, a session that has ended, and one that is not Claude, Codex or Pi (no other agent reports its turn ends to the mailbox). An unreadable `chief-managed.json` shows neither too: unknown is never read as "not managed".
- The toast says so when the mark was made but the mailbox could not be written, or when no chief is running to read it (an event waits 24 hours).

The route is `POST /api/claude-code/sessions/{sid}/chief-lane` (Tailscale + passkey). The rules are `src/chief/lanes/lane_handover.py`; the mark is written only by fleet-config's `chief_managed.py`, and the event's shape is fleet-config's `docs/chief-mailbox.md`.

## Download snapshot

**Download snapshot** keeps a session as documentation: one self-contained `.html` file, named `<repo>-<session-title>-<YYYYMMDD-HHMM>.html`, saved on the device that asked and nowhere else. A sheet builds it, then **Save snapshot** saves it; the two steps exist because iOS drops a download that starts after the page has waited on a request.

- **The conversation only.** Your messages, the agent's replies, and what Chat still shows with **Hide steps** on: a question with its answer, a plan with its verdict, and the files sent to you. Tool calls, their results, thinking and harness entries are left out.
- **The whole session.** It reads every transcript page back to the start and the full text of each capped message, through the same passkey-gated GET routes as Chat. A page that cannot be read fails the snapshot rather than saving half of it; a message or image that cannot be read is named in the file and in the sheet.
- **Two views in one file.** A **Chat** / **Terminal** switch at the top. Chat is drawn by the app's own renderer with the app's own rules, so it reads as it did; Terminal is the same conversation as terminal text. It is not a copy of the terminal's screen buffer, which holds the tool output the file leaves out and exists only for a connected terminal.
- **A header** with repo, agent, model, start and end time, when the snapshot was taken, the launcher's `?session=` link and, where the session has one, its web link. Both links work only while the session does.
- **Offline and inert.** No scripts and no requests: images are embedded, the switch and the image zoom are CSS, and the file's own Content-Security-Policy refuses anything else. Light and dark follow the device that opens it.
- **Images are embedded; other files are not.** A sent PDF or archive shows its name only.
- **Automatic turns** fold as the Chat view currently folds them for that session, and open with a tap.

## Links

The **Links** sheet lists the URLs in your prompts and in the agent's own replies, plus every artifact the session published, so a published artifact, a pull request or a phone preview from an hour ago is one tap away instead of a scroll through Chat. Rows are grouped **Artifacts**, **GitHub**, **Servers & previews** (localhost, LAN, tailnet hosts, with `host:port` as the label) and **Other**. Every group opens folded, showing its name and count; a tap unfolds it into rows, newest first, each with when it was last mentioned (`12 min ago`, `3 h ago`, then the day and time). A row opens in a new tab; its copy button puts the URL on the clipboard.

- **Only what was said.** A URL inside a tool call, a tool result, a file read, command output, thinking or a sub-agent's traffic is not listed; a long session holds hundreds of those. The text is read through the same per-agent entry builders the Chat pane renders, so it holds for every agent with a transcript reader. A published artifact is the exception: the URL the Artifact tool returned is listed even when no reply repeats it.
- **Deduplicated.** A link mentioned ten times is one row; the trailing slash and any fragment do not make a second one. A published artifact is titled with the title the call was given, else the `<title>` in the first 8 KiB of the page file when it is still on disk (an absolute `.html` path; the rest of the file is never read), else the file's name. An artifact URL the session only quoted takes the title its own Artifact `list` result gave it, else keeps the short id: the session holds no name for a page published elsewhere, and the app never asks claude.ai.
- **A real title per row.** Any other link is looked up server-side when the sheet opens: a pull request or issue reads `owner/repo#N · title` (through `gh`, so a private repo answers), a server on this PC `host:port · page title`, and an artifact or web page its `<title>`. A lookup gives up after 3 s, the request waits at most 4 s and runs at most 40 lookups; results are cached per URL in memory (hours for a hit, minutes for a miss), and a lookup that finishes late lands in the cache for the next open. A link with no title found keeps its old label (`Artifact` plus the id's first eight characters, the host and path, `owner/repo#N`). Only the cleaned URL is requested, so nothing credential-shaped leaves; the lookups are plain unauthenticated GETs through the vendored `safe_outbound`, because a transcript can name any address: a LAN, tailnet or cloud-metadata address (and a redirect to one) is refused with no title, and only this PC's own loopback is reachable.
- **Folded from the transcript**, like Changed files, so it still answers after the session ends. `GET /api/claude-code/sessions/{sid}/links` answers it (passkey-gated), reading one window of at most 64 MiB per request and listing the newest 100 per group.
- **Long transcripts read a window at a time.** The newest 64 MiB is read first. When older transcript remains the sheet ends with *Read back to Oct 31, 07:28 PM* (the timestamp of the oldest line read) and a **Read more** button; each tap sends `?before=<offset>` (the `offset` the previous response returned) for the next older window and merges its links in without duplicate rows. A row named only by its short id in a newer window takes its real title once the window holding its publish call is read. At the start of the transcript the note says *Whole session read*.
- **Nothing credential-shaped is shown.** A URL with `user:password@` is skipped; a query string holding a key-like parameter name (`token`, `key`, `sig`, `auth`, `code` …) or a long opaque value is dropped, so the link shows and copies without it.

## Background tasks

The **Background tasks** sheet lists what the session launched with `run_in_background` (Bash, PowerShell) or `Monitor`, the way Claude Code's own apps do: **Running** first, newest first, each with its elapsed time, then **Finished N** with the status Claude Code reported (a `failed` or `killed` task carries a chip; `completed` none). A row opens the task's summary, its command and the end of its output. A session with none says *No background tasks*.

- **Read-only.** Claude Code has no way to stop a task from outside its session, so the sheet has no stop control.
- **Folded from the transcript.** A launch with no `<task-notification>` carrying a status is running; the first one with a status finishes it. A `Monitor` sends one notification per event, which leave it running until its stream ends. `GET /api/claude-code/sessions/{sid}/background-tasks` answers it (passkey-gated, Claude only, `unsupported_agent` otherwise), reading at most the newest 64 MiB of the transcript and listing the newest 30 finished tasks.
- **Output tails come from the session's own task files only.** `?task=<id>` reads the last 8 KiB of `<temp>/claude/<project>/<session id>/tasks/<task id>.output`, at that exact shape for that session and task, never through a link and never from a path in the request; anything else is `output_not_found`. Terminal colour codes are stripped.

## Changed files

The ⋮ menu's **Changed files** lists every file this session's edits created, modified or deleted, in the same panel as the Coding tab's Show diff, so the two viewers match. It is the session's own edits, not the repo's state: the ⋮ menu's **Show repo diff** is the other view, git's diff of the folder the session runs in, also linked at the top of this panel (`GET /api/claude-code/sessions/{sid}/repo-changes`, read-only, with a note that it includes work from outside the session):

- The summary line says what was read: `3 files · +9 −3 · from this session's transcript`.
- Each file carries a badge — **A** created by the session, **M** modified, **D** deleted, **R** moved by a shell command — and its `+N −M`. A removal or move done in a shell (`rm`, `git rm`, `mv`, `git mv`) is read off the recorded command, best effort, and shows a *via* hint; a command the fold can't read (glob, variable, `xargs`, `find -delete`) adds a footer pointing at Show repo diff. The totals are the sum of the Chat steps' own counts; a failed step counts nowhere.
- Tapping a file opens each of the session's edits to it, in order, labelled *Created* / *Edit 2 of 3* / *Deleted* with the time, each drawn like a Chat step. Claude's diffs are numbered; the other agents record only an edit's own text, so theirs show no line numbers and the panel says so.
- **Built from the transcript, never `git diff`.** The working tree mixes this session's edits with any other work in the folder, and shows nothing once the work is committed or a worktree removed; the transcript still holds after both.
- **Deleted is mostly best effort.** Apart from a Codex patch's own *Delete File* step, the session deletes through shell commands, which record no diff, so **D** usually means "the session edited it and it is no longer on disk". With the project folder itself gone (a removed worktree) nothing is marked deleted, and the panel says why.
- **Bounded:** one read of the transcript per request, and at most one window of it: the newest part on open, which the panel says when it applies. **Load older** (beside that line) reads the next older window (`before` is the previous answer's `next_cursor`, a byte offset; null at the start of the transcript) and merges it into the list: a file edited in two windows stays one row with the counts summed, and the line goes once the start is read. A file's diff, File view and Open on PC pass the oldest cursor loaded (`since`) so a file only an older window holds still opens. Claude's fold parses only its recorded-diff lines (about 0.1 s for a 111 MB file, newest 256 MB). Every other agent's fold runs the same entry reader Chat uses, in 16 MiB windows over at most the newest 64 MiB (the largest Codex rollout on the dev box, 33.8 MB, takes 0.22 s). It does not update itself; ↻ re-reads.
- **Other agents.** Codex, Pi, Grok, Antigravity and Copilot edits are folded from the steps Chat already draws, skipping any step the harness marked failed, so the totals equal the sum of the Chat steps. Codex edits through `apply_patch`, direct or inside an `exec` script; a patch that Codex rejected (its own `apply_patch verification failed` message) counts nowhere. Codex, Antigravity and Copilot record only some tool failures (see Chat's outcome note), so a failed edit they did not mark still counts. Relative paths (a Codex patch names files from its working folder) are resolved against the session's project folder. Copilot's `apply_patch` tool is not recognised yet (only `edit` and `create`, whose keys were probed).
- **Diff | File.** An opened file starts on its diff; **File** shows the file as it is on disk now, drawn for its type: JSON pretty-printed and tinted, code and Markdown in a monospace listing with line numbers, anything else as plain text. The ⋮ menu's **Preview** (HTML and Markdown files only) opens the rendered page in the dialog a sent HTML file opens in, fed from the same read: HTML in its empty-sandbox frame (no script, no same-origin access), Markdown through the escape-first renderer. Every byte is shown as text, never markup, so a file holding HTML or a script reads as exactly that. It is read on the first tap and kept, so switching back and forth costs nothing (`GET /api/claude-code/sessions/{sid}/changed-files/content?path=`). Only a file this session's edits touched is served: the path is looked up in the same transcript fold as the list, never joined and opened, so any other path, a `..` or a file the session only read answers *This session didn't edit this file*. The other refusals each say why: the file is no longer on disk, it is over 256 KB (with its size), or it is not UTF-8 text.
- **Under the switch, the file's absolute path** in Windows form, as text you can select, and **Copy path**, which puts it on the clipboard and toasts *Path copied*.
- **Open on PC** (the monitor glyph) shows only when the page runs on the PC itself (a loopback page or a session's mirror window), never on the phone, where the editor would open in front of nobody; the route also refuses anyone else (403). It opens the file in **VS Code**, or, without VS Code, selects it in Explorer. Never the file's default app, which would run a changed `.bat` or `.ps1`. A disposable e2e / verify instance opens nothing.
- A session with no edits, no transcript, or one that has ended each gets its own sentence.
- **Rows read name first:** the file's name in mono, its folder under it as the hint (*project root* for a file at the top), then the counts. The Coding tab's Show diff uses the same row.
- **Opened from a turn's Edited card** (see [Edited N files](#edited-n-files)), the panel starts on **This turn**: only the files that turn edited, with that turn's own counts, and each file opens into that turn's own steps on it. It is drawn from the steps Chat already loaded, so it costs no request. **Whole session** switches to the list above. A card row opens the panel with that file already open and scrolled to the top, in either scope; the card's header opens it on the turn with nothing open. From the ⋮ menu there is no switch: the panel is the whole session, as before.

## Quit session

**Quit session** asks the agent to quit cleanly with its own command (`/quit`, Copilot's `/exit`) so its shutdown hooks run, waits briefly for the clean exit, then force-terminates as a fallback. The window always closes; there is no confirm, except for the fleet chief and a Telegram session.

The quit command is typed as **three separate keystrokes with a beat between them** — Esc, the command, then Enter — because sending them as one burst broke on four of the six agents:

- A TUI that binds Alt-keys reads an Esc arriving together with the following `/` as a single meta-key press and swallows the slash (Pi, Antigravity and GitHub Copilot all did, so the harness saw a bare `quit` and answered it as a prompt).
- A command arriving together with its Enter races the harness's own slash-command popup (Codex left `/quit` sitting in an open popup and never acted on the Enter, so every Codex quit fell through to the force-terminate).

Same bytes, same order, just not glued together.

**Every stop, resume, hand-off and start answers the tap at once.** One wrapper (`static/shared/sensitive-action.js`) serves the Coding tab, the terminal overlay, the Board drawer and Life OS. The pending toast ("Quitting X…") shows before the request is sent, and a repeat tap on the same target (a session, a capture, a skill, an issue) sends nothing while the first is in flight. The toast is then replaced by the outcome: *done*; *failed*, with the server's reason; or *not confirmed*, when the request outlives 20 seconds or the connection dies with no answer, so the server may have acted. A timeout never reads as success, and the target stays held until the late request really settles. A tap inside the Life OS conversation sheet uses the sheet's own toast, since the page's would sit under the modal. The chief guard and the Telegram protection still run before the wrapper does.

## Terminal ⇄ Chat

Switching modes never reconnects or reloads anything: the live terminal keeps its socket and scrollback while Chat is up (no repaint, no duplicated output), and Chat keeps its loaded pages while the terminal is up.

A segment the session can't offer is greyed, and a tap on it says why — *Detached session — no terminal* (also shown under a detached chat), or *No transcript reader for <agent>*.

For the terminal itself — the socket, the key bar, the composer and the security model — see [Interactive terminal](interactive-terminal.md).

## Chat mode: reading

Chat shows the session's whole conversation as a chat-style list that reads on the phone:

- **Every time says how old it is**, in your own local day: the clock alone today, *Yesterday · 07:36 PM*, else the date alone (*Dec 9*, with the year when it isn't this one). That covers the prompt's foot, the turn header, a question or plan card, a step run's line, the queued-messages sheet and the edit labels in Changed files. Hovering shows the full date and time; on the phone a long-press puts it in place of the label for a few seconds. A view left open past midnight relabels itself on its next live read. A downloaded snapshot is read later, so it carries the full date and time everywhere.
- **Your prompt is a right-aligned bubble** (at most 85% of the column, 560px on a wide window), with its time, a copy button and a fold chevron under it. Folded, it shows only its first line, and a tap opens it again.
- **The agent's turn is one block:** everything it does until your next prompt (each stretch of reply text, the step lines between them, a question or plan card) sits under a single header with the agent's icon and name, the time, **copy** and a collapse chevron. Copy takes the whole turn's text, one blank line between fragments. Collapse folds the turn to its header and first line. The text sits on the page, not in a card. Before, each stretch of text was its own card with its own header.
- URLs in any text are clickable.
- Everything else — tool calls with their results, thinking, harness plumbing, sub-agent traffic — is folded per run into one quiet **step line**: a chevron, the run's newest step in plain words (the call's own description where the agent writes one — Claude's Bash, PowerShell and Agent calls, Copilot's and Grok's commands, Antigravity's step label — else its command or file, *Read main.js*), then, muted, the run's counts, *· Edited 3 files, ran 2 commands, read main.js* (edits first: they are what the counts after it add up), then the edits' total `+N −M`, a `N failed` chip and how long the run took. Those last three are never cut off: on a narrow phone only the words ellipse. A failed edit changed nothing, so it counts as a call, never toward the `+N −M`. The duration runs from the run's first step to the reply that follows it (to its last step while nothing follows yet). While the agent is working and its newest call has no result yet, that call's line shows a ⏱ counter from the call's start in the duration's place; the result landing puts the duration back. Opened, the run's body leads with one muted line: when it finished (dated as below when it isn't today), how long it took, and the session's age at that point, *finished 11:30 · took 9s · session 1h 21m*, with the session figure rolling up into days past 24 hours (*2d 5h*). A run with no reply after it yet reads *started 11:29 · 12s* (the time so far, once it has more than one step) instead of a false finish. The session age counts from the transcript's first entry once the list reaches the start, else from the session's own start; a part whose timestamps don't parse is left out, and the folded line shows none of it.
- Opened, the run's items hang off a thin rail under the chevron, each a row with a glyph for what it did (run, read, edit, search, thinking): a call's description with its command beside it (or the command's first line where there is none), or a file's name with its folder beside it and an edit's `+N −M`. Each item opens on its own: an edit as its diff, anything else as a card with a small header (the tool, the file as *folder / name*, a recorded `exit N`), the command as a `$` block with light shell highlighting, and the output in a block of its own. Every piece is drawn as text, never markup, so a command or output holding HTML reads as exactly that.
- Step lines are **shown by default**, so a turn that edited four files says so. The ⋮ menu's **Hide steps** leaves a plain you ↔ agent exchange (and **Show steps** brings them back where they were). A turn that is only tool calls, with no text, hides with them.
- **Hide automatic** folds the turns nobody typed. Each one and the reply to it collapse into a slim divider, *3 automatic turns ›*, that a tap expands in place and folds again. A turn counts as automatic only when its origin is established: the chief's doorbell line, which the webapp also writes to a per-session ledger (`webapp/sessions/<id>.injected.log`: time, SHA-256 of the text, origin) when it rings; the summary Claude writes after a compaction, which carries its own `isCompactSummary` flag; or a Stop hook's hold on a turn end (the chief's idle-slot and compact-due holds), which Claude records as an `isMeta` row opening `Stop hook feedback:`, so a message you type that quotes it is not marked. The server marks such a prompt with `auto`; the client never decides it. Anything unmarked stays visible, a ledger that cannot be read marks nothing, and your own messages (typed, dictated or a Board answer) are never marked. A turn holding a question, a plan or a file sent to you never folds. The toggle is on by default for the chief and off for other sessions, and is remembered per session in the browser. Lane steers the chief types into worker sessions are not marked.
- **A rewound conversation shows only what the agent still remembers** (Claude Code). After a rewind (Esc Esc or `/rewind`), the turns it removed leave the Chat with your next prompt, on the next live read, and a fresh open never shows them. Until that prompt is sent the old turns stay, because Claude Code records the rewind only then. Its log keeps the removed turns, so the reader finds them by each entry's `parentUuid` (`src/session_view/reading/rewind.py`); a rewind that reaches back over more than 16 MB of log is not found and its turns stay in view. The reload logs one line, `cursor reset at ...: rewound`.
- New text, tool calls and cards arriving while you read join the turn they belong to, under its existing header. An older page that ends partway through a turn joins the turn already on screen.

### Edited N files

A turn that edited files ends with an **Edited N files** card: a header with the turn's total `+N −M`, then one row per file: an **A** / **M** / **D** badge, the file's name with its folder as the hint, and its own `+N −M`. The first 3 rows show, then **Show N more**, on every width.

- **When it appears:** once the turn is over, that is, your next prompt follows it, or it is the newest turn and the bottom strip's activity line does not say the agent is working. While the agent works the strip carries the progress; the card arrives when it stops. When the activity can't be read at all, the card shows.
- **What it counts:** the turn's successful edit, write and delete steps, folded in the browser from the steps already loaded, so the numbers are the step lines' own. A failed step counts nowhere. **A** means the turn's first touch created the file, **D** that a step deleted it.
- **A tap on a row** opens [Changed files](#changed-files) on **This turn**, focused on that file; the header opens it on the turn as a whole.
- **A turn cut by a page boundary** (its start is on an older page) counts what is loaded and says *Earlier steps not loaded · Load older*; Load older pulls the previous page in and the card recounts.
- The card stays when ⋮ **Hide steps** hides the step lines, so the work still has a trace. It collapses with its turn. The Life OS conversation viewer, which draws a capture with this same renderer, has no card: a capture has no session for the panel to open.

### File chips

A reply that names a file, in a code span or as a bare path in its text, shows a **file chip** there when the file is one this session edited or one the launcher may show: the code chip in the accent colour, with a file glyph and the file's name (plus a line reference such as `:12` when the reply gave one). A folder the launcher may show gets a chip with a folder glyph, whose tap opens the [folder view](#folder-view). A file chip's tap opens its menu, with the file's full path as its header:

- **Open** shows the file in the app: an image in the lightbox, a PDF in a new tab, Markdown and HTML in the viewer (HTML without scripts, as a sent file is), and any other text file as one listing (cut at 200,000 characters; Download has the whole file).
- **Download** saves it under its own name.
- **Show changes**, only for a file this session edited, opens its diff in [Changed files](#changed-files): on **This turn** when the chip's own turn edited the file, as its Edited card row does, otherwise on the whole session, focused on the file either way.
- **Copy path** copies the full path.

A markdown link with a `file:` target, as Antigravity names a file, is judged by that target and labelled by the link's text, even when the target is broken across two lines. Where no chip applies (and in any other markdown viewer) it reads as a code chip with that text, its path on hover.

The menu is read-only: nothing in it writes, renames or deletes. It stays open while the Chat refreshes live, and closes only if its chip leaves the page.

- **Where a file may come from.** The session's folder, a worktree of it (a sibling folder named `<project>-wt-<N>`), the `outbox_scratch_roots` folders ([config.md](../setup/config.md)), and the machine's top-level temp folder (`C:\tmp` on Windows, `/tmp` elsewhere). A relative name is taken against the session's folder. **Settings › Folders › Open files anywhere on this computer** (`outbox_allow_any_local_path`, off by default) widens this to any file or folder on a local drive, for the chips, the folder view and the session and Job outboxes alike; while it is off, a refusal for a file it would open names it. The checks are the outbox's (*Files an agent sends to Chat* in [interactive-terminal.md](interactive-terminal.md)): the path is fully resolved, `..`, symlinks and junctions included, before it is compared with those folders, and a worktree folder counts only as it resolves, so a `<project>-wt-<N>` junction to another folder admits nothing. Images, PDF, Markdown, HTML and archives are typed by their bytes as a sent file is; any other extension opens only when its bytes are UTF-8 text. 15 MB at most, 25 MB for HTML.
- **Secret files.** A path the [folder view](#folder-view) hides is refused for Open and Download too, by its resolved path and before the file is read: both ask one rule, spelled out under **Hidden** there. The rule goes by names and by what a repo declares, so a secret kept under another name is not recognised; it covers the file chips and the folder view, not [Changed files](#changed-files). app-launcher-lite keeps a counterpart rule.
- **Never opened, with the setting on.** Wherever the path sits, judged on the resolved path: `.env` files; SSH keys and the `.ssh`, `.aws`, `.azure`, `.gnupg`, `.kube`, `.docker`, `.oci` and `gcloud` folders; browser profiles (Chrome, Edge, Brave, Firefox and the rest by their folders, and any folder holding a profile's `Local State`, `Login Data`, `key4.db` or `cookies.sqlite`); credential stores (`glab`, `gh` and Copilot CLI sign-ins, the Windows credential folders, keys, certificates and password databases); this app's own `config/`, certificates and config and password files; and every network or device path, mapped drives included. Each refusal says which. The **Secret files** and **Hidden** rules still apply to the chips and the folder view. The list goes by names and places, so a secret kept under another name elsewhere is not recognised. app-launcher-lite keeps a counterpart rule.
- **Out of reach or missing.** A code span holding a path with a folder that the launcher won't open (outside those folders, not there, too large, a secret file, or a type it won't show) is a muted chip; its menu greys Open and Download and its header says why, and nothing is read. Any other name it can't open stays a plain code chip.
- **How it is asked.** Each name, and each chipped edited file's path, is checked once per open Chat, in batches, by `POST /api/claude-code/sessions/<id>/files/probe` (a stat, with no read of the file asked about); the bytes come from `GET .../files/raw?path=…` (`&download=1` for an attachment) when a chip is tapped. Both are Tailscale + passkey, like the transcript. A chip's tap fetches the bytes ahead of the choice for a file up to 5 MB, because iOS drops a download or a new tab started after a wait.
- **Edited files link by name**, and only when the name is unambiguous: the reply's text must be the file's whole path, or its name with any of the folders above it (`styles.css`, `static/styles.css`), that no other edited file also ends with. In plain text a run is a chip only if it looks like a path, with a folder or an extension. The chip's Open and Download are checked and fetched by the edited file's own path, not by the reply's text, so a short name never reaches another file of that name. When that file can't be opened (deleted, say), both are greyed and the header says why; Show changes and Copy path stay.
- **"Edited" means the steps Chat has loaded.** A file edited on an older page links once that page is loaded; a file edited after the reply named it links when the edit arrives.
- Copy and read-aloud take the reply's own text, so chips change neither. The Life OS conversation viewer has no chips, for the same reason it has no Edited card.

### Folder view

A folder chip opens the folder itself, on every device. It lists the entries, folders first, with each one's size and date. A sub-folder opens in place and **Up** returns, never above the chip's own folder; the phone's back gesture closes the view. Each entry and the folder have a copy-path button. On the launcher's own computer (a loopback connection) the primary button is **Open in Explorer**; everywhere else it is **Copy path**, and the server refuses to start Explorer for a remote caller.

- **What opens.** Text, Markdown and code up to 1 MB, HTML up to 5 MB (without scripts), images and PDF up to 15 MB, in the same viewer the file chips use. Anything else is listed as *not viewable*; a file whose bytes turn out to be binary is refused when tapped.
- **Reach.** The file chips' folders and path checks. An entry whose link or junction resolves outside them is left out.
- **Hidden.** Files named `.env*`, `*.key`, `*.pem` or a credentials file (`credentials` in the name, with no extension or a data one such as `.json`, `.yaml` or `.txt`), plus the names the fleet's secret scan flags (`*secret*`, `*token*.json`, `*credential*.json` and `*config*` with a `.json`, `.yaml`, `.yml`, `.toml` or `.ini` extension, sample and example copies excepted), plus password data files by name, and whatever a repo holding the path declares in its `.fleet.toml` `[install.migrate] secrets` (backups of those too), for files and folders alike: never listed, never served. A `.fleet.toml` that can't be read shows nothing below it. In the folder view only, a text file holding a recognisable credential (the scan's token shapes) is also refused when opened. The view says how many entries it hid.
- **Limits.** 500 entries a folder, with the rest counted. Read-only, and read only when opened, never polled: `GET .../files/folder?path=…` and `GET .../files/folder/raw?path=…`, with `POST .../files/folder/open` for Explorer, all Tailscale + passkey.

### Edit steps open as their diff

An Edit, Write or MultiEdit step (and the other agents' edit and write tools the reader recognises) opens as a unified diff: added lines green, removed lines red, each keeping its `+`/`−` prefix. The diff is headed *folder / name* (the folder relative to the session's project, or just the parent folder for a file outside it; the whole path shows on hover), and the tool's own "file has been updated" line no longer sits under it.

- **Line numbers only where they are real.** A Claude step uses the diff Claude Code records after the edit ran (`toolUseResult.structuredPatch`), so it shows a line-number gutter and `@@` headers; a Write that created a file counts from line 1. Everything else is worked out from the tool's own old and new text, which carries no file position, so it shows no gutter and separates its hunks with `⋯`, rather than inventing numbers.
- **Counts follow the recorded diff.** For a Claude step the row's `+N −M` comes from that recorded diff, so a Write over an existing file counts the lines it replaced.
- **Capped per step.** A page carries at most 80 lines (6 KB) of each step's diff; **Show full diff** fetches the rest (`GET /api/claude-code/sessions/{sid}/transcript/diff?offset=&n=`, capped at 200 KB like Show changes). Long lines wrap inside the diff box; the page never scrolls sideways.
- A failed step keeps its usual body: it changed nothing, so it shows no diff.

### Failed tool calls

A tool call that failed is marked: a red glyph and a `failed` chip on its row, and a `1 failed` chip on the closed step line so you see it without unfolding. Nothing is guessed from the text of a result — a `grep` that successfully finds the word "error" is not a failure.

How far the mark can be trusted depends on the agent, and the card says so rather than letting silence read as success — see [Agent readers and their limits](#agent-readers-and-their-limits).

### Errors and empty states

Agents without a history file and missing or unreadable files say so explicitly: "No transcript found" is a different line from "Couldn't read the transcript".

## Live refresh

The conversation keeps itself up to date while you are reading it: new prompts, replies and tool calls appear on their own, with no pull-to-refresh and no tap.

- **Only for the chat you are looking at.** A window showing Terminal does not also fetch chat, a closed session view fetches nothing, and a backgrounded tab or a locked phone stops entirely and does one catch-up fetch when you come back, rather than replaying every tick it missed. On the PC, where several session windows can be open at once, each window refreshes only its own conversation, and only while it is showing Chat.
- **Incremental.** Only what the agent has appended is fetched and added to the bottom, so your scroll position, an open tool-call group and read-aloud are never disturbed. An unchanged session costs the PC one file-size check rather than a re-read (measured flat at ~2.8 ms of server time per check whatever the session's size, versus 5-45 ms to re-read the newest page of a long one).
- **A session that ends** stops refreshing and says so instead of polling a dead session.
- **A session that moves to another history file** (a resume, `/clear`) reloads the chat from that file. Each read names its file (`log_id`), because the position the last read reached means nothing in another one. A read asked for while that page is loading (a pull up, the check after a send, a returning tab) waits for it and starts from the position the page reached.
- **The turn in progress**, as one line in the bottom strip: `⏱ 15:02 · 10 actions · Running Bash`. It shows elapsed time since your last message, how many tool calls the agent has made since, and its newest step, and it is gone when the turn ends. It rides the same read as the refresh above, so it costs no request of its own, and the counter ticks on the phone. "Working" is Claude's busy title on a PTY that is still producing output, or, for every agent, a transcript that ends mid-turn and was written within the last two minutes; an interrupted turn that stopped writing does not stay lit. Copilot writes its sub-agents into the same log, so the turn is read off the main agent's lines alone, and while sub-agents run (also after the main reply, for background ones) the newest step reads `1 sub-agent running`, under the same two-minute limit. An agent whose history records no tool calls would show the time alone, never a guessed `0 actions`. A connection status ("Reconnecting…") always takes the strip instead, and the line returns when it clears.

A **pull up** past the bottom of the list fetches only what came after the newest turn shown — the live refresh's own read, forced now — and appends it without rebuilding anything. It says *No new messages* briefly when there are none, in the same bottom strip. Reopening the chat re-reads the conversation from scratch. A **pull down** at the top loads older turns (this also works on a list too short to scroll). Both gestures only read the drag, so ordinary scrolling, iOS's bounce and the Latest pill behave as before.

## Loading older and newer turns

The launcher reads the agent's own history — Claude Code's session JSONL, a Codex rollout, Grok Build's `updates.jsonl` stream, a Pi session JSONL, an Antigravity CLI conversation log, or a GitHub Copilot CLI `events.jsonl` — in **bounded pages**. The newest turns load first, and **Load older** (or scrolling to the top) pulls in the previous page, so a multi-MB session is never read whole.

**A resumed session shows its whole history.** Claude Code appends a resumed conversation to its own file. Copilot appends it to its original folder too, but a launch through the picker (or `/resume`) also leaves a new folder with no turn in it, and `--resume=<id>` creates none. So a Copilot log is the folder created at the launch or, when there is none, the one older folder in that directory the launch reopened (a live process took its `inuse.<pid>.lock` then, or its log records a `session.resume`). While that folder holds no turn, the reader follows the same process's locks to the conversation it opened last, and keeps that answer for 10 seconds. `/resume` typed after you have already sent turns in the current session still shows that session.

One tap always surfaces an older prompt or reply. A stretch of heavy tool output (screenshot results are ~1 MB each) could fill a page with nothing but tool calls, so the reader:

- charges a huge line only 64 KB against the page's 2 MiB budget, capped at 16 MiB of real reads per request (worst case measured at ~75 ms);
- keeps fetching on the phone, up to 8 pages or 2.5 s, until a turn arrives;
- when it hits that bound, says on the button how many tool calls it loaded;
- when the file start holds only tool calls, ends the list on *Start of transcript — no older messages*.

## Answering a question the agent asks

When Claude Code calls `AskUserQuestion`, Chat shows the question with its numbered options (bold label, muted description) as its own card, visible even with the steps hidden, instead of a folded `AskUserQuestion` row.

- While it is the question the session is waiting on, **tap an option** to answer it. One tap sends a single-choice question; a multi-choice or several-question call takes your picks and a **Submit answers**. Every question also takes a typed answer (Claude Code's *Type something*); on a multi-choice one the text goes beside any ticked options, and text alone is an answer too. The field takes several lines and they arrive as lines: return adds one, Ctrl/Cmd+Enter sends. A typed answer or plan feedback has one ceiling, 20,000 characters (`FREE_TEXT_MAX`, `src/ask_user_question.py`); past it the field says so and nothing is sent.
- The launcher re-checks against the transcript that the question is still waiting before it types anything, then types the picker's own keystrokes: raw keys over the terminal socket for a full-control session, one console-input call per key for a detached one.
- The card locks until the agent's answer lands in the transcript, then shows what was picked and any typed text.
- **Several calls in one turn.** One call holds at most four questions, so a longer round arrives as two or more. The terminal shows them one call at a time, oldest first, and Chat follows it: the oldest waiting card is the one you can answer, and each later one reads *Next: answer the question above first* until the ones before it have their results. The launcher refuses an answer to a later call and types nothing (`src/board/live/pending_decision.py`). Copilot's log does not say which of several open forms is on screen, so those cards send you to the terminal.
- An older question, or one the agent has moved past, is plain history with nothing to tap. So is every card in the Life OS conversation viewer.

Antigravity's `ask_question` gets the same card (`src/session_view/screen/agy_question.py`). Its log names no call id, so the card's id is the step index plus the call's place in that step. The option the agent wrote as `(Recommended) …` carries a *Recommended* tag, and each question has a **Skip** button, which is the picker's Esc. The keys differ from Claude Code's. On a single-choice question a digit picks and moves on, with no review tab. On a multi-choice one the digits tick and Enter submits. A typed answer is digit `n + 1`, then the text, then Enter. The answer comes back as `A<i>:` lines in the call's result, where a skipped question reads *Skipped*. The Board reads an open `ask_question` as `awaiting-decision` even though `agy`'s hooks still say `working` (see [board.md](../jobs/board.md)).

Copilot CLI's `ask_user` form gets the same card too (`src/session_view/screen/copilot_ask.py`): one question per field, a choice list as its options, a yes/no field as *Yes* and *No*, and a text or number field as a question with only the typed answer. A form of several fields shows its message once above them. A form with a field shape the card can't draw stays a plain tool step. Copilot's form takes no digits, so the answer is not a fixed run of keys: the launcher reads the terminal's screen (the session-host's VT mirror), moves the cursor with Ctrl+N / Ctrl+P, ticks with Space and types into the *Other* box, re-reading the screen after every write, and presses Enter on a field only once the screen shows exactly the answer (`src/session_view/screen/copilot_ask_screen.py`, `app/webapp/routers/sessions/session_answer_copilot/`). A terminal too short to show the form is made taller while the answer is typed and given its size back afterwards. The answer is confirmed once the event log shows the question closed. A detached Copilot session is answered in the PC console. The answers come from the event log's `human_response.recorded`; a declined or cancelled form shows as dismissed.

## Approving a plan from the phone

A plan the agent asks you to approve is a card too. Claude Code's `ExitPlanMode` shows the whole plan rendered as markdown, like a reply, and how it was answered: *Approved* (or *Approved after your edits*), *Sent back with feedback* with your feedback quoted, *Not approved*, or *Never shown* when the agent called it outside plan mode.

**You can approve or send back a waiting plan from Chat, for a full-control session.**

The transcript can't be trusted to say a plan is waiting (Claude Code can hold the pending call back from its history file until it is answered), and the picker's first option changes with the session's permission mode ("auto-accept edits", or "switch to BYPASS PERMISSIONS" in a skip-permissions session). So Chat reads the **terminal's screen** instead:

1. While the picker is up, a panel under the conversation shows its options exactly as the terminal lists them, with the plan itself when the transcript doesn't show it yet. A waiting plan card points at that panel.
2. Tap a *Yes* option to approve, or type what should change and tap **Send back**.
3. Right before it types anything, the launcher reads the screen again, and it sends nothing if that option number no longer carries the label you tapped or the terminal is mid-answer. A tap can never approve into a mode you didn't see.

When Chat can't see the picker it says so and to answer in the terminal. For a detached session, which has no screen the launcher can read, it says to answer in the PC console.

## Resuming a session

Resuming is a searchable card. It appears while a full-control Claude session's terminal shows Claude Code's own `/resume` picker, or when you type `/resume` in Chat's composer (which then sends nothing to the terminal). It also comes up for a session launched with `--resume`, which opens on that picker with no transcript yet, and takes the place of the *No transcript found* line.

- Chat lists the project's conversations newest first, each by its title (the custom one, else Claude's own, else the first prompt) and how long ago it was active, with a search box that filters as you type. Nothing else from those transcripts reaches the phone. Print-mode (`claude -p`) runs are left out, because `/resume` can't resume them.
- **Tap one to resume it.** The launcher checks the list and the screen again first.
- **Picker up:** it never leaves the picker with Escape, because Escape on a `--resume` launch's picker exits Claude Code. Instead it moves the picker's highlight down one row at a time, reads the screen after each step, and presses Enter only once the highlighted row's title can be nothing but the one you tapped. If no row can be told apart that way (another session shares the title, or the row shows too little of it), it selects nothing and says to pick in the terminal.
- **No picker up:** it types `/resume <id>`, which resumes exactly that conversation (probed on Claude Code 2.1.283).
- It then reads the result back off the terminal, and the toast says *Resumed*, *could not find that session* or *Sent: check the terminal*. If the picker has closed by the time you tap, nothing is sent.

## Sending from Chat

The same composer as the terminal — tall predictive textarea plus mic · keys / image · send — is docked under the chat. **➤ Send** posts the message to the session's input route, and the sent turn appears a few seconds later through the same live refresh as everything else, appended without rebuilding the pane. A full-control session sends this way even while its terminal is connected, because Chat can't show the terminal and the route's verdict is the only feedback it has.

### What the toast says

The toast reports what actually happened rather than just "sent":

| Toast | Meaning |
|---|---|
| *Sent* | The session-host confirmed the submit, or Enter went in with nothing to verify it (a short message). For the second, Chat then looks for up to 15 s: a new turn carrying the text in the transcript, or the agent going busy. Finding either says nothing more. |
| *Sent, but the agent hasn’t picked it up* (red) | That look found neither within the window. The text goes back into the box so it can be resent. |
| *Sent, not confirmed: typed into the PC console* | A detached session: there is no transcript to look at, so it says what it can’t know. |
| *Queued* | The agent was still busy; Enter goes in once it settles. |
| *Not submitted* (red) | The text reached the agent but Enter never did. |
| *Send failed* | The terminal never echoed it, the console did not take it, or the session exited. The text is kept to retry. |

### Queued messages

A message sent while the agent works is not lost, but it is not answered yet either: it waits in the agent's input box while the session-host waits for the moment to press Enter, or in the agent's own queue once Enter went in mid-turn. Copilot has its own queue: the session-host presses its enqueue key (Ctrl+Q) within seconds, so the message leaves the input box for Copilot's *Queued* block and runs when the turn ends. A **N queued** chip above the composer counts those messages, so it is visible from Chat without opening Terminal. Tapping it opens a sheet with each message as typed, when it was sent and where it waits. The list rides the transcript reads Chat already makes (`pending_input`). A message drops off as soon as the transcript shows the agent took it, or when the session-host sees the agent idle at its prompt, since an idle agent has submitted its queue. An agent that takes a queued message at a tool boundary never goes idle, so a confirmed entry also leaves while the turn runs once the queue footer is no longer painted: a spinner in the last second, no dialog, the entry confirmed for at least three seconds, and the footer absent from recent output. A quiet or dialog-covered screen proves nothing and keeps the entry, and each retirement leaves an info line in the session-host log. The open sheet is rebuilt only when its rows change, and a rebuild keeps the scroll offset of the sheet and of each message's text box, so a long message can be read across polls.

**Discard** removes a message the agent has not taken. It never presses Enter. It is offered only for an agent whose queue was probed (Claude Code: `queue_edit` in `src/agents.py`), and only when the keys can reach nothing but the composer:

- **Queued in the agent:** the session-host presses Up, which pulls every queued message back into the composer, then Ctrl-U until it is empty. That needs the turn visibly running (a spinner in the last second, which a dialog stops), an input box with nothing else typed in it and no dialog on screen. Otherwise nothing is pressed and the toast says which condition stopped it. Up takes the whole queue, so discarding one queued message discards all of them, and the sheet says so when there are several.
- **In the input box:** the deferred watcher clears it with Ctrl-U instead of pressing Enter, at the moment and after the checks Enter would have needed. While it waits, a new send is refused (`409`, nothing written), since it would land behind the discarded text and be submitted with it.

A message an agent without the probe holds, or one pasted over somebody's half-typed text, is listed as *can't be removed from here*. Sending text identical to a message still pending asks first (*Already queued*), and a "no" keeps the draft.

### Keyboard, attachments and keys

- **Ctrl+Enter sends** on a desktop browser with a real keyboard (⌘+Enter on a Mac). The plain return key still inserts a newline everywhere — multi-line prompts are the normal case, and a phone's on-screen keyboard has no Ctrl or Cmd key, so nothing about the soft keyboard changes. The shortcut goes through the same Send as a tap, so on a session whose Send is greyed out it says why rather than sneaking the message through. Chat and the Code (terminal) composer both take it; the terminal send path, including its attachment wait, applies unchanged.
- The **image button** attaches a file the same way it does in the terminal: the file is stored next to the project and its path is added to the message for review, so attach works for a detached session too. For a full-control session, Send holds Enter until Claude Code has turned an attached image path into its `[Image #N]` attachment, as the terminal does, so the conversion can't swallow it.
- The **⌨ keys** drive a full-control session's live terminal even while Chat is showing (answer a y/n prompt without switching) once Terminal has been shown for that session. A detached session has no terminal, so its keys are greyed out.

## Detached sessions

Chat never needs the launcher's terminal capture, so a detached session of a readable agent started on the PC reads exactly the same from the phone. A detached row of an agent with no transcript reader has no Chat item.

For a detached session, Send types the text into the session's console window on the PC and presses Enter, so a long detached run can be steered from the phone without converting it to a full-control session. Its chat shows *Detached session — no terminal. Delivery is typed into the PC console and not confirmed.* above the composer, and the placeholder reads *Message for the agent*.

- **Delivery is unconfirmed by design.** A detached console has no output stream the launcher can read, so the API reports `delivered: "unconfirmed"` (never `true`) and the toast says *Sent, not confirmed* — check the console, or the chat after its reload, if it matters.
- **Which agents.** Send is enabled only for agents a recorded probe proved take console input this way, and all six do: Claude Code, Codex, Pi, GitHub Copilot and Antigravity, plus Grok Build (its probe was blocked on a device-code login the first time round, never on a failure). An agent added later without a probe keeps the composer usable but greys ➤ Send out.
- **A tap on a greyed Send says why.** It is `aria-disabled`, not a genuinely disabled button, because a disabled button fires no tap at all on a phone — the reason would be stranded in a hover tooltip no phone can show.
- **Stale session-host.** If the PC's session-host is still running a build from before detached input, the toast says *session-host restart needed* (with the running build's sha) rather than a bare HTTP error.
- **Newlines.** A newline in the message becomes a soft line break in the agent's composer; the one Enter that submits is sent separately after a short settle.

## Rename and link

The menu's pencil opens **Rename / link** for Claude, Codex, Antigravity and GitHub Copilot full-control sessions:

- Claude exposes and copies the provider-native `claude.ai/code/session_…` remote-control URL captured from its terminal. A session started without remote control prints no such card, so it has no link.
- Copilot exposes `https://<host>/copilot/tasks/<task id>` (for example `https://ghe.example.com/copilot/tasks/<task id>`): the host is the GitHub Enterprise host the Copilot CLI is signed in to, read from its own `~/.copilot/config.json`. The task id is `mc_task_id` in the `workspace.yaml` of Copilot's own session folder, matched to the launch by folder and start time; Copilot writes it once the session is shared remotely (`/remote on`), at any point of the session. It is not the session id the folder is named by: GitHub's task API answers "not found" for that one (probed on CLI 1.0.114). `copilot_web_url_prefix` overrides the prefix ([config](../setup/config.md)). A github.com sign-in with no override, no single matching folder, or no task id yet says **Not available yet**, and **Copy link** falls back to the launcher link. Whether the built link opens on a GitHub Enterprise host is `unknown`: no such account has been tried.
- Antigravity exposes the `https://antigravity.google.com/r/<id>` Remote Control link it prints after `Remote control on for this session.`: every agy launch and resume carries `--remote-control`, and the link is read whole from the terminal's hyperlink target, so a wrapped line does not break it. Signed out, or with Remote Control not set up, agy still starts and prints no link: the field says **Not available yet**, its tooltip, the **Copy link** toast and the snapshot's notes give the reason (`web_url_note`), and **Copy link** falls back to the launcher link. The one-time setup is the owner's: [Antigravity Remote Control](../setup/installing-agent-clis.md#antigravity-remote-control).
- Codex says **Not available yet**, because its local sessions currently have no web URL.

The server resolves the link per agent as the session's `web_url`, so this dialog and both ⋮ **Copy link** items (the session bar's and the sessions-list row's) always agree. Claude's and Antigravity's cards are looked for in the first and last 512 KB of the terminal output; when neither holds a link, the rest is searched once for the card itself, then only new output. While an open session has no link yet, the sessions list keeps being read under the view, so **Copy link** picks it up as soon as the agent writes it.

Detached sessions and other agents keep the rename-only dialog.

## Agent readers and their limits

The reader for each agent, and how much of a tool failure it can see:

| Agent | Reads | Tool failures recorded |
|---|---|---|
| Claude Code | session JSONL | all |
| Grok Build | `updates.jsonl` stream | all |
| Pi | session JSONL | all |
| Antigravity CLI | conversation log | some — a tool that could not run is recorded; a shell command that merely exits non-zero is not |
| GitHub Copilot CLI | `events.jsonl` | some — same as Antigravity |
| Codex | rollout | none |

Where a reader records all failures, an unmarked call really did work. For Antigravity CLI, GitHub Copilot CLI and Codex, an opened card whose call is unmarked says the outcome was never recorded.
