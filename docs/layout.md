# Layout

```
app-launcher/
├── tray.bat                   # the day-to-day entrypoint (tray icon + webapp)
├── setup.bat                  # install or update this PC; runs src/installer.py (docs/install.md)
│
├── app/
│   ├── cli/                   # argparse dispatcher: tray | webapp | scan | session-host | voice-connector
│   ├── tray/                  # pystray icon — owns webapp + cloudflared + session-host (+ the voice connector while it is on)
│   └── webapp/
│       ├── server.py          # FastAPI routes + Tailscale gating + WS proxy
│       ├── bind.py            # feeds the vendored src/remote_bind.py this app's port and password; Settings' line
│       ├── manager.py         # adopt-or-spawn webapp lifecycle
│       ├── serve.py           # the one launch entry: hypercorn, HTTP/2 over TLS, selector loop, uvicorn as the fallback
│       ├── shell_html.py      # splices static/views/*.html into index.html where its include markers sit
│       ├── static_trim.py     # strips comments from the JS modules the static mount serves
│       ├── demand_cache.py    # a slow read kept in memory and rebuilt in the background while it is polled (/api/version, the channel list)
│       ├── restart_targets.py # the build readout's restart sheet: its two targets (app, session-host + live session count) and the passkey guard
│       ├── worktree_sweep.py  # when the worktree sweep runs: lane end, issue closed, webapp start, a viewed Board
│       ├── package_go_live.py # takes merged runtime package bumps live every 15 minutes (src/package_sync/golive.py)
│       ├── web_push_watch.py  # the Board events pushed to subscribed phones while nobody has the app open
│       ├── session_delivery.py # a send into a booting session: the launch path's readiness waits, then the turn confirmed, a dropped submit repeated once bare
│       ├── coding_flow_tick.py # the Coding page's hourly read of GitHub and the lane files into its event store
│       ├── tunnel_expiry.py   # the app tunnels' auto-off timer and the tunnel log's retention (src/tunnels/)
│       ├── supervisor.py      # the lifespan loop that probes each moving part of a session and flags it (src/supervisor/)
│       ├── session_host/      # loopback PTY host on :8446 — owns every claude ConPTY; a second HTTP
│       │                      #   surface with its own server.py, so the webapp mounts nothing from it
│       ├── voice_connector/   # the voice connector's MCP listener, loopback only, off by default; every request
│       │                      #   passes the Cloudflare Access token check first (docs/interaction/voice-connector.md)
│       ├── routers/           # split API routers (config, sessions, life_os, board, …)
│       └── static/            # SPA shell + PWA manifest + icons + vendored xterm.js
│           ├── views/         # each view's markup (panes, dialogs, overlays), spliced into index.html when served
│           ├── apps/          # Apps tab modules beside apps.js: the Coding list, its fetch / Pull / Sync all (git-sync.js, its wording git-sync-model.js), the app dialogs, the list listeners, the Performance card (apps-perf.js)
│           ├── board/         # Board tab modules beside board.js: dispatch, the answer sheet, the drawer, the Chief's plan card, the journal's Since you last looked card, its Clear merged control, the owner checks and their copyable step (owner/), the Done lane's earlier days and its PR / Proof / Playbook actions, the Playbooks card and its Start-with-playbook sheet (playbooks/playbooks.js), a session card's summary lines and PR chip (session-summary.js), the morning digest card, the desktop lane grid's column fit and wrapped-lane placement, the ?board= deep link
│           ├── links/         # the session ⋮ menus' Links sheet: every artifact and URL a session mentioned, grouped
│           ├── chief-lane/    # the session ⋮ menus' Hand to chief / Release from chief and the issue question
│           ├── background-tasks/ # the session ⋮ menus' Background tasks sheet: running and finished tasks, an output tail
│           ├── health/        # the header's health light (launcher-light.js), the sheet its tap opens (launcher-sheet.js) and the PC load sheet's alerts with their Clear (pc-alerts.js)
│           ├── progress/      # the Usage card's ⋮ menu and its History sheet: the reading of /api/progress (no DOM), the SVG charts, the figures the Coding page shares (progress-figures.js), the sheet
│           ├── coding-flow/   # the Coding page (/?page=coding): the reading of /api/coding-flow (no DOM), its cards, the page
│           ├── changes/       # Show changes and Changed files: the overlay, a diff, a file's view and its token colours
│           ├── chat/          # the session overlay's Chat pane: session-transcript.js, the entry renderer and its parts, the decision and resume cards
│           ├── jobs/          # Jobs tab modules beside jobs.js: a job row, a Recent runs row, the agenda, the job dialog
│           ├── skill-repo/    # Life OS tab modules beside skill-repo.js: conversations, the doc browser, the conversation viewer, the wide layout's conversation pane (convo-pane.js), the skill source cards and their launch sheet (skill-sources.js)
│           ├── snapshot/      # the session ⋮ menus' Download snapshot: the sheet, the transcript read, the one-file HTML page and its pure helpers
│           ├── screen/        # the Screen view: the socket and lifecycle (screen-view.js), control, keys, quality, and their pure helpers
│           ├── shared/        # modules several views import: the model picker, session-kind predicates, number/date formatting, the launch-size contract, the Mermaid diagram renderer (mermaid-render.js), the slow period switch's loading toast (load-toast.js), the build readout's restart wiring (build-restart.js)
│           ├── push/          # the push service worker (push-sw.js), served at /push-sw.js by routers/web_push/
│           ├── settings/      # Settings sheets and cards: launch defaults, API tokens, Telegram, Diagnostics with its lane wake trail (lane-trail.js), the context filter, fleet scope, inspiration sources, the Documents group and its reading sheet, the Skill sources list (skill-sources-settings.js), Security's Tunnels sheets (tunnels.js) and Voice connector sheet (voice-connector.js) with its Telegram (voice-telegram.js) and Memory (voice-memory.js) groups
│           ├── terminal/      # the Terminal pane's modules beside terminal.js: bar, composer bytes, socket, sizing, keys, mirror, read-aloud, theme, touch
│           └── styles/        # the app's own CSS: base.css (tokens, tabs, shell) + one file per view, linked in cascade order
│
├── src/                        # logic layer (no UI imports); flat modules first, then one subpackage per domain
│   ├── app_config.py           # log level, webapp embed section
│   ├── webapp_config.py        # host/port/scan-paths/agent settings/secrets/terminal knobs
│   ├── webapp_settings/        # webapp_config's parts: values.py (defaults and value sets), loaders.py (how each field is read), migrations.py (legacy keys), fleet_folders.py (the fleet-folder defaults, through fleet_paths), chief_timings.py, chief_admission.py, chief_gates.py
│   ├── agents.py               # coding-agent registry (claude/codex/agy/copilot/pi/grok) + PATH detection
│   ├── registry.py             # apps registry (load/save/scan) + live claude-code rows
│   ├── scanner.py              # bat classifier + project-dir discovery
│   ├── session_host.py         # PtySession + SessionManager (ConPTY via pywinpty)
│   ├── session_host_scan.py    # pure PTY-protocol byte scanning (OSC title, colour-OSC, bracketed-paste, prompt-title)
│   ├── session_host_composer.py # typed-but-unsent composer state inferred from PTY input (composer_dirty)
│   ├── session_host_input.py   # server-initiated input-delivery protocol (settle-then-submit, ingest/echo verify, outcome vocabulary)
│   ├── session_hosting/        # session-host parts: session kinds + stop modes, child env, detached console sessions, deferred-submit watcher
│   ├── supervisor/             # each moving part of a session: ok | down | unknown probes, the restart-once-then-flag engine, chief mailbox incidents
│   ├── session_host_paths.py   # session-host CLAUDE.md-declared path parsing (stale_relevant scoping)
│   ├── vt_snapshot.py          # headless pyte VT mirror per fullscreen session (reconnect snapshot)
│   ├── console_input.py        # per-send console-input helper, run as `python -m`, off the session-host closure
│   ├── audit.py                # terminal audit + per-session logs
│   ├── session_retention.py    # daily webapp/sessions retention sweep (session_retention_days)
│   ├── diagnostics.py          # log ring buffer + port-owner introspection
│   ├── request_health/         # `__init__.py`: the launcher's request classes and their limits; snapshot.py: the read-only `scripts/launcher.py health` report
│   ├── monitoring/             # the webapp's own output on disk (webapp_stderr.py), the event-loop stall dumps (stall_watch.py), the tray's forced restarts (heal_incidents.py), the evidence read around each (failure_evidence.py, network_check.py) and the likely cause it gives (failure_cause.py), the logs' last minutes as one text (log_window.py), the PC load alerts the owner cleared (pc_alerts.py), the gates in flight for the Code tab (gates.py), and the facts behind the header's health light (launcher_health.py)
│   ├── static_versioning.py    # content-hash query strings for asset cache-busting
│   ├── stylesheet_bundle.py    # the linked stylesheets concatenated into the one /static/bundle.css
│   ├── static_bundles/         # js_bundle.py: main.js's module graph bundled at start by a pinned esbuild into /static/js-bundle/
│   ├── subprocess_flags.py     # NO_WINDOW spawn-flag convention (single source)
│   ├── env_path.py             # effective-PATH resolution for coding-agent detection
│   ├── boot_autostart.py       # launch-on-login registration
│   ├── installer.py            # vendored: setup.bat's work (venv, requirements, configs from samples, never overwriting, checklist)
│   ├── installer_migrate.py    # vendored: setup.bat -MigrateFrom (copy the declared files, install, start, verify)
│   ├── installer_declaration.py # vendored: parses .fleet.toml [install.migrate] / [install.endpoint]
│   ├── installer_inplace.py    # vendored: setup.bat -Replace / -InPlace (stop, back up, swap in a fresh clone, migrate)
│   ├── remote_power_guard.py   # hide Start-menu power options over Remote Desktop
│   ├── app_runtime.py          # process-level bootstrap shared by the CLI commands
│   ├── _json_io.py             # shared JSON read/write helpers
│   ├── ports_scan.py           # vendored: who listens on a TCP port; a refused or partial scan is unknown, never empty (diagnostics.py reads it)
│   ├── runtime_files.py        # runtime writers (dirs, files, log handlers, SQLite, moves) that refuse a path under a code folder
│   ├── instance_role.py        # primary-checkout vs worktree role detection
│   ├── context_filter_state.py # Context-filter card's persisted UI state
│   ├── fleet_scope.py          # Settings › Fleet scope: fleet-config's active/dormant switch, via its own writer
│   ├── inspiration/            # Settings › Inspiration: sources.py (the scan's source list, validated by the skill's own parser, saved atomically with a backup), login.py (the X login window), toml_write.py (stdlib TOML writer)
│   ├── data_structure/         # Settings › Data structure: which of the launcher's databases are shown (__init__.py)
│   ├── documents/              # Settings › Documents: the allowlist's validation, the path jail and the read (__init__.py)
│   ├── git_utils.py            # shared `git` subprocess runner — every git spawn goes through it
│   ├── git_upstream/           # ahead/behind against origin, the fetch ledger, Sync all's guarded fast-forward, ref_memo.py (a ref answer kept until the ref files change)
│   ├── notifications.py        # notify_on_failure dispatch
│   ├── voice_connector/        # the voice connector's logic: config block, Access token check, the read tools (sessions.py, the waiting items in full in waiting_items.py, reading.py with its live steps collected from the tool calls in steps.py and how soon and how often a wait speaks in pacing.py, life_os.py), the write tools (steering.py, starting.py, board_writes.py) with their guards and armed window (guards.py, armed.py), its route-listed launcher client, the app domains (app_capabilities.py discovers them and reads their manifests, domains.py holds the list and run bodies), the proactive updates (notices.py: the watcher and the queue every vendor shares), batch confirm (batching.py: what may be confirmed together and the live switch) and the read-only list of every voice setting (settings_map.py), Settings' switches and setup fields, the tray supervisor's last state for Settings (supervisor_status.py), the call log with its full exchanges
│   ├── web_push/               # web push: VAPID keys and encryption (crypto.py), devices, switches, quiet hours, delivery (__init__.py)
│   ├── tunnels/                # the fleet's Cloudflare tunnels: which exist and their live state (catalog.py), the apps' switch file (switch.py), the tunnel log and cloudflared tails (events.py)
│   ├── auth/                   # credentials beyond the main token: api_tokens.py (job-scoped tokens), the delegate token,
│   │                           #   webauthn_gate.py (passkey enrollment / assertion + terminal tokens)
│   ├── middleware/             # the webapp's auth gate: trust.py (loopback/tailnet), credentials, routes (guard table), terminal_gate, bearer, unreadable_config (refusal), security_headers (anti-framing, nosniff, referrer)
│   ├── clients/                # loopback HTTP clients: the shared _loopback_http.py base, the session-host (session.py),
│   │                           #   local-llm-hub (llm.py, tts.py), the OCR app, voice-transcriber, folder-explorer's search status (folder_explorer.py), and `gh` (github.py, github_prs.py)
│   ├── launching/              # coding-agent launch: per-agent CLI flags (flags.py), spawn helpers (launcher.py),
│   │                           #   the model catalog, Antigravity's read from `agy models` (agy_models.py), Telegram channel profiles, VS Code workspaces, the tray-restart replacement check (restart_check.py), which checkout a running process serves from (process_checkout.py), the stop of a spawned child that never raises for one already gone (child_stop.py), the refusal to start a standalone webapp on a port already in use (port_guard.py, run by scripts/webapp.bat), the Apps row Refresh (app_refresh.py: stop a tracked instance, refuse the launcher's own bat and ports), the AllSigned-safe PowerShell launcher (ps_script.py), setup.bat's app-side checklist probes (install_checks.py)
│   ├── ports/                  # listening ports: the cached Other ports list (listeners.py), the address and scheme of every app link (app_links.py)
│   ├── perf_ledger/            # Apps tab: the read-only reader of fleet-config's perf-review ledger (latest result, cold-ready trend, row mapping)
│   ├── board/                  # Board backend: kanban assembly (__init__.py), session-state join (state.py),
│   │                           #   the morning digest's gate and read stamp (morning_digest.py),
│   │                           #   live-session enumeration (sessions.py), the drawer's last exchange (exchange.py),
│   │                           #   the transcript overlay (transcript.py, dispatch_ids.py, agy_tasks.py, transcript_exchange.py)
│   │                           #   a live Antigravity lane's status and age from its PTY until its first hook row lands (pty_status.py)
│   │                           #   a session card's own line, owner need, issue and PR, cached per transcript (card_summary.py)
│   │                           #   the Done lane's proof reports (proof_reports.py: a read-only view of each repo's `.proof/` store)
│   │                           #   the check of an unconfirmed message to the chief against its transcript (chief_receipt.py)
│   │                           #   the owner checks (owner_checks.py: fleet-config's owner_check list, cached, and the Pending / Pause / Close / Problem marks; owner_try.py: an old check's Try quoted from its issue)
│   │                           #   red GitHub CI per fleet repo (ci_runs.py: one Actions call per repo, cached; ci_nightly.py: the Mac nightly's adopter reds); the viewed Board's single-flight refresh (view_refresh.py)
│   ├── chief/                  # the fleet chief: identity.py (which live session is the chief), the plan card, its pointer,
│   │                           #   answered questions, dispatch briefs and the named playbooks kept from them, the job-failed, job-silent, ci-failed, machine-critical and cap-raised events,
│   │                           #   lane_handover.py (hand a session to the chief or release it),
│   │                           #   reminders.py (the tick's call that fires the plan's due follow-ups), ring_log.py (a doorbell ring's log words and why one was lost),
│   │                           #   wake_trail.py (Diagnostics' lane wake trail: did each lane's turn end reach the chief),
│   │                           #   fleet_constants.py (the numbers fleet-config's chief enforces, parsed from its source)
│   ├── session_view/           # a live Coding session's views: typed transcript pages, Changed files, the Chat outbox,
│   │                           #   background tasks, the plan and `/resume` pickers, Antigravity's ask_question, Copilot's ask_user form, transcript-file location, the working-tree diff, the context figure a statusline last saved
│   ├── transcript_flavors/     # per-harness transcript-line grammars (claude/codex/grok/pi/antigravity/copilot)
│   ├── desktop/                # the Screen view's PC side: capture, input, cursor, clipboard, browser, session kind (Console or Remote Desktop), the lid close action (lid_keep_awake.py), the Prevent lock nudge (prevent_lock.py)
│   ├── package_sync/           # Code tab Packages card: pins.py, repos.py, listing.py (state and the bot's open PR), origin.py (a base behind origin); run.py, move.py, preflight.py, restart.py, journal.py, superseded.py, waits.py (the Update run); live.py, golive.py (a merged runtime bump going live)
│   ├── worktrees/              # leftover lane worktrees: contract.py (fleet-config's sweep + safe remover), facts.py, service.py (passes, Keep, Remove)
│   ├── life_os/                # Life OS: capture, history, title, the delete routine, the index, a search hit's match fields (search_match.py), zombie sweep + backup, the relay registry, the calendar grant Settings reads (google_calendar.py), the skill sources beside Life OS and their launch arguments (skill_sources.py)
│   ├── skill_repo/             # the skill-repo library shared byte for byte with the other launchers (docs/jobs/skill-repo.md): roots + path jail, recap status, file listing + rename rules, the stat-keyed directory listing cache, the history-source registry
│   ├── progress/               # fleet progress: totals.py caches daily GitHub totals per repo (lines, PRs merged, issues opened/closed)
│   │                           #   in webapp/progress-totals.json; snapshot() reads it with no GitHub call, refresh() is explicit;
│   │                           #   run_tracker.py is the in-memory progress of a watched run (Sync all and the refresh);
│   │                           #   history.py/tokens.py/buckets.py answer GET /api/progress (the totals + the hub's token history, bucketed);
│   │                           #   flow/ is the Coding page's per-issue store and maths (lane files read-only, hourly refresh), GET /api/coding-flow
│   ├── usage/                  # usage meter: providers.py, auto_switch.py (the Grok fallback for Sonnet lanes),
│   │                           #   origin.py / origin_log.py / origin_report.py (who a usage-log event came from),
│   │                           #   quota.py, antigravity_quota.py (`agy usage` limits), export.py (Send to task-os),
│   │                           #   voice_time.py (voice connector use from its call log)
│   └── jobs/, jobs_kinds/      # Jobs backend: the facade (__init__.py), config chain, scheduling/trigger/queue/reap,
│                               #   history/stats/coverage/outcome, webhooks, secrets, per-kind executors
│                               #   (batch/http_check/inline_shell/powershell/python/shell_wsl)
│
├── scripts/
│   ├── launcher.py             # thin entry point — sys.path shim → app/cli/main (`scripts/launcher.py <command>`)
│   ├── webapp.bat              # webapp standalone, no tray (dev / headless)
│   ├── webapp_tunnel_named.bat # uvicorn + cloudflared (named tunnel)
│   ├── gen_icons.py            # thin caller onto project-scaffolding's shared brand_gen.py (rocket master);
│   │                           #   finds that checkout as this repo's sibling — PROJECT_SCAFFOLDING_DIR overrides
│   ├── gen_tailscale_cert.py   # tailscale cert (real LE) + --check auto-renew
│   ├── webapp_port.py          # prints the configured webapp / session-host port for the .bat and .ps1 launchers
│   ├── gen_token.py            # bearer token rotate / clear
│   ├── session_retention.py    # dry-run: what the webapp/sessions retention sweep would remove
│   ├── bench_requests.py       # p50/p95 benchmark of the slow-feeling requests + max in-flight, GETs only (docs/performance/request-timing.md)
│   ├── probe_repaints.py       # counts an agent's full-viewport repaints in a session transcript
│   │                           #   (#930's measurement — see docs/sessions/launcher-owned-pty.md)
│   ├── run_named_tunnel.py     # uvicorn + cloudflared (headless)
│   ├── telegram_relay.py       # the relay CLI a relay-enabled Telegram bot runs (#1639)
│   ├── classify_e2e.py         # diff-proportionate e2e-tier routing against `main`
│   ├── e2e-gate-route.ps1      # turns the classifier's verdict into the gate's pytest args + mutex flag
│   ├── run-e2e.ps1             # dev-loop e2e runner (dual-projection, or --browser chromium)
│   ├── restart-session-host.ps1 # confirmation-gated `:8446` restart — see CLAUDE.md `## session-host`
│   ├── unit_ledger.py, unit_ledger_pytest.py, spawn_probe/, weekly_burst.py  # vendored: the unit run ledger and weekly burst (docs/ratchets/testing/test-value-ratchet.md)
│   ├── run_unit_passes.py      # runs the gate's two unit passes and records them as one run, one ledger row per module
│   ├── run-weekly-burst.bat    # the weekly test value burst, run by a scheduled job
│   └── verify-before-ship.ps1  # the pre-ship gate — disposable webapp + session-host, no tray needed
│
├── tests/                      # pytest suite; shared helpers and the root conftest sit here, every test module in a folder below
│   ├── unit/                   # unit tests by domain: board/ chief/ clients/ core/ desktop/ jobs/ launching/ life_os/ pty/ repo/ skill_repo/
│   │                           #   probes/ progress/ scanner/ session_host/ sessions/ shell/ static_ui/ telegram/ transcript/ tray/ usage/ webapp_config/
│   ├── api/                    # API tests by router, with a shared-support module per tab (Life OS); webapp/ and nonblocking/ hold the webapp suite
│   ├── e2e/                    # Playwright browser suite (chromium + iPhone projections): one folder per tab (apps/ board/ chat/ code/
│   │                           #   compose/ jobs/ life_os/ screens/ session/ settings/ shell/ terminal/), fixtures/ for the conftest's parts
│   ├── js/                     # plain-Node tests for browser-side logic that a desktop engine cannot judge
│   └── fixtures/               # recorded transcripts and sample files the tests read
│
├── docs/                       # durable reference, one topic per file; architecture.mmd is the structural diagram
│
├── config/                     # *.sample.json committed, real files gitignored
│   ├── config.sample.json
│   ├── webapp_config.sample.json
│   ├── apps.sample.json
│   ├── jobs.sample.json
│   └── channel_profiles.sample.json  # Telegram channel launch profiles (#1366)
│
├── assets/                    # generated by scripts/gen_icons.py, committed
│   ├── tray/app-launcher.ico       # Windows tray icon (16/32/48/64/256)
│   └── stream-deck/app-launcher-144.png  # Elgato Stream Deck button
│
└── webapp/                    # runtime state — all gitignored except samples
    ├── certificates/          # cert.pem / key.pem from gen_tailscale_cert
    ├── cloudflared.sample.yml
    ├── cloudflared.yml        # your filled-in copy (gitignored)
    ├── terminal-themes.sample.json  # VS Code-style PTY terminal theme overrides (#381)
    ├── terminal-themes.json   # your tuned copy (gitignored) — per-mode xterm colors + contrast
    ├── last_tunnel_url.txt    # tray + run_named_tunnel write here
    └── auth.log               # failed-login audit
```

## Stylesheets

`app/webapp/static/styles/` holds the app's own rules, cut into files of at most 1,000 lines. `index.html` links them one by one, and that link order is the cascade: a rule in a later file wins a tie against an earlier one exactly as it did when they were a single sheet.

- **Tokens, tabs, cards and the page header** live in `base.css`; the bottom-tab nav's token and overlay-hide rules are there, so they stay first.
- **A view's rules go in that view's file**: `settings.css`, `jobs.css`, `lifeos.css`, `board.css`, `code.css`, `apps.css`, `terminal.css`, and `chat.css` / `chat-cards.css` for the transcript pane. Rules several views share go in `shared.css` (toasts, dialogs, the Glance kit, row menus) or `lists.css` (collapsible cards, option rows, card lists).
- **A rule that overrides another stays after it.** The `wide.css` desktop media blocks restyle the views above, so they sit below those views' files; a new file goes where its rules must win, not alphabetically.
- **A file that would pass 1,000 lines splits at a section comment**, never inside a block, and its link goes right after the file it was cut from.
- **The browser fetches one stylesheet.** The source files stay separate, but at server start `src/stylesheet_bundle.py` concatenates every sheet `index.html` links, vendored ones included, in link order into `/static/bundle.css`, without their comments, and the served page links only that: over HTTP/1.1 a phone queues behind six connections per origin, so 31 requests cost far more than one. A new file needs only its `<link>` in `index.html`; the bundle sheets must use no `@import`, `@charset` or relative `url()`, which `tests/unit/static_ui/test_stylesheet_bundle.py` pins. `xterm.css` loads lazily and goes first in the head, ahead of the bundle, so the app's terminal rules still override it.
- **Cache-busting is automatic**: `src/static_versioning.py` stamps the bundle URL with the fleet hash, which also covers the built bundle, so a reorder of `index.html`'s links or a change to how the bundle is built busts the immutable cache.
- **Tests read the sheets through `tests/_css.py`**, which concatenates them in `index.html`'s link order.

## Page shell

`app/webapp/static/index.html` is the shell: the head, the icon sprite, the bottom-tab nav, the toast and login mount points and the scripts. Everything a view draws lives in `app/webapp/static/views/<name>.html`, named for its view (`board-pane.html`, `jobs-dialogs.html`, `overlays.html`), and `index.html` pulls each in with a marker line on its own:

```html
<!-- @include views/board-pane.html -->
```

- **The server splices, the browser sees one page.** `app/webapp/shell_html.py` replaces each marker with its fragment's text, so `GET /` returns the same bytes a single-file `index.html` would, with no client-side render and no first-paint gap. A module's import-time `getElementById` therefore still finds its element.
- **Marker order is document order.** A dialog moves only by moving its marker or its text, never by renaming a fragment; a fragment holds contiguous markup, indented as it sits in the page.
- **A new view's markup goes in its own fragment**, with a marker where it belongs in `index.html`. The shell stays under 1,000 lines and holds no pane or dialog; `tests/unit/shell/test_shell_html.py` pins both.
- **Fragments do not nest and must sit under `views/`.** The page cache keys on `index.html` and every fragment, so an edit on disk shows on the next load without a restart.
- **Tests that read the page as source go through `assemble_shell`**, not `read_text`, so they see the fragments.

## Structure ratchet

`fleet_ratchets.structure_ratchet` (the pinned `fleet-ratchets` package, one line in `requirements.txt`) runs in the pre-ship gate. It fails a new file over 1,000 lines, a new function over 100 lines, a directory past 40 modules, a `src` file that imports `app`, and a root folder the declared shape does not list. A finding already in `.ratchets/structure.json` may not grow past its recorded size. Shrinking one means lowering the baseline with `--update-baseline`; raising or adding an entry needs `--allow-additions`, which shows in review.

- **Shared helpers are not in the tree:** the ones every fleet app uses (build identity, sign-in, restart and Pull, usage log and the rest) come from the pinned `fleet-helpers` package, which `src/__init__.py` puts on `src`, so `from src.build_info import ...` works as for a local file. A local file of the same name wins.
- **Where new code goes:** a view's browser code in `app/webapp/static/`, its API in `app/webapp/routers/`, logic with no UI import in `src/`, tests under `tests/unit/<domain>/` (logic), `tests/api/<router>/` (routers) or `tests/e2e/<tab>/` (browser), never loose in `tests/` or `tests/e2e/`, which hold only shared helpers and the conftests. A new module in a full directory goes in a subpackage (`src/notify/`, `src/jobs_kinds/` and `src/transcript_flavors/` are the pattern), never loose in the directory.
- **Second HTTP surface:** the session-host is `app/webapp/session_host/`, the shape's home for a separately bound listener: it has its own `server.py` and entry point (`scripts/launcher.py session-host`), and the webapp only reaches it over loopback HTTP through `src/clients/session.py`.
- **Declared shape:** `webapp-tray`, with `webapp/` as the one extra root. It is the tray's runtime-state folder: only the two `*.sample.*` files in it are tracked, and the rest is gitignored. The preset itself lists `assets/` and `config/`.
- **Flat directories:** `tests/` and `tests/e2e/` hold only helpers and conftests, so a test module never goes loose in either. `src/` is under the limit because its domains sit in subpackages; a new module goes in its domain's package, not loose in `src/`. `app/webapp/static/` is under the limit because its views' modules sit in the subfolders above; a new module goes in its view's folder, not loose beside `main.js`.
- **The e2e conftest is a registrar.** `tests/e2e/conftest.py` holds the pytest hooks, the `_autoboot_server` session fixture and the fixtures it re-exports; the code behind them is in `tests/e2e/fixtures/`: `env.py` (paths, env-var names, run state), `waits.py` (waiting helpers and timeout budgets), `ui.py` (page-driving helpers), `processes.py` (spawning and leak scans), `autoboot.py` (the disposable servers' boot and isolation checks), `launch_target.py`, `sessions.py` and `pages.py`.
- **Oversized files and functions:** every one over the limits is in the baseline at its current size. Splitting them is separate work, and a split lowers its entry.
