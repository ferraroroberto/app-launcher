# Project Instructions

## This repository
Phone-first launcher hub for the rest of the home stack. Five tabs: **Coding**, **Apps**, **Jobs**, **Life OS** and **Board** (fleet kanban: the chief's plan and the questions it waits on you for, counted in the Board header and the tab badge from every tab), plus **Settings** behind the ⚙ gear in every page header. Sister project to `photo-ocr` and `voice-transcriber` (same conventions, auth model, Cloudflare tunnel pattern). Setup and usage: `README.md` (an index into `docs/`).

**Adding a coding agent?** Follow `fleet-config`'s [`docs/adding-a-coding-harness.md`](https://github.com/ferraroroberto/fleet-config/blob/main/docs/adding-a-coding-harness.md) (fleet-config#491) — the `fleet-config` side first (context file, skills, hooks, Board state, model tiers), then this repo's (`src/agents.py` entry, brand icon, flag builder, launch-router dispatch, README). Probe per-harness facts, never assume them.

**Project specifics:**

- **Stack:** FastAPI + vanilla JS — **not** Streamlit; do not introduce Streamlit. Contributors run no build step: at start the server bundles the ES modules with a pinned esbuild (`src/static_bundles/js_bundle.py`, via `npx`), and without Node the page loads the separate modules. An e2e test that imports a live module by URL is marked `unbundled`.
- **Config & secrets:** no `.env`. Project config in `config/config.json` (committed template only); runtime UI prefs + secrets in `config/webapp_config.json` (gitignored).
- **Registries:** apps in `config/apps.json` (gitignored, committed sample `config/apps.sample.json`), every row carrying a `kind` — `streamlit` | `webapp` | `tunnel` | `tray` — which back the **Apps** tab; jobs in `config/jobs.json`. **Coding** and **Life OS** need no registry (they list directories live).
- **Life's skill rows swipe (#1503).** The gesture is `static/swipe-row.js` behind `actionRow`'s optional `swipe` field. Code's rows and toolbar must stay byte-identical (goldens in `test_life_tab_glance.py` and `test_resume_toggle.py`). A swipe can't be judged in a desktop engine: thresholds are a plain-Node test (`tests/js/swipe_row.test.mjs`); the real check is on the iPhone.
- **Surface map.** A PR that changes what a person can see or do (a tab, card, sheet, dialog, menu or menu item, Settings row, gesture or key) updates its entry in `docs/ux-surfaces.yaml` in the same PR and keeps the surface root's `data-surface` id in step with its entry. `python -m fleet_ratchets.ux_surface_map` writes a readable page from the map, which is git-ignored and never committed. An `e2e` `surface(page, "<id>")` name is a map id (`tests/unit/repo/test_e2e_surface_names.py`).
- **Every `git` spawn goes through `src/git_utils.run_git` (#1111).** It carries `git_env()`'s `GIT_OPTIONAL_LOCKS=0`; this repo is the fleet's only *fleet-wide* git reader (`/api/claude-code/git-status` fans `git status` across every sibling repo), so a spawn without it strands 0-byte `.git/index.lock` files fleet-wide (fleet-config#939, #667). The conventions ratchet's `git-wrapper` rule (baseline zero) fails the build on a hand-rolled `git` spawn outside it, and `tests/unit/repo/test_git_spawn_gate.py` pins that the wrapper's own spawns pass `env=`. Never delete a stale lock you find, report it.
- **Gate ratchets.** Each is a gate stage running `python -m fleet_ratchets.<name>_ratchet` from the `fleet-ratchets` package pinned in `requirements.txt`, configured in its `.fleet.toml` table; the rule, its exit codes and how to fix a hit are in `docs/<name>-ratchet.md`. All but comment are never path-routed, and `tests/unit/repo/test_ratchet_gate_stages.py` runs the gate's real stage text to pin the exit-3 failure for docs, structure, instruction, doc-refs, dead-code, conventions, probe fake, port host and install standard. Stage detail: `docs/verification.md`.
  - `[static_ratchet]`: `docs/static-ratchet.md`. Needs Node and ruff in the gate's venv.
  - `[comment_ratchet]`: `docs/comment-ratchet.md`.
  - `[docs_ratchet]`: `docs/docs-ratchet.md`.
  - `[structure_ratchet]`: `docs/structure-ratchet.md`. Shape `webapp-tray`; where new code goes: `docs/layout.md`; splitting a baselined offender is its own issue.
  - `[instruction_ratchet]`: `docs/instruction-ratchet.md`.
  - `[doc_refs_ratchet]`: `docs/doc-refs-ratchet.md`.
  - `[dead_code_ratchet]`: `docs/dead-code-ratchet.md`. Remove a baselined entry by hand with its definition: the `--update-baseline` hint misleads here.
  - `[conventions_ratchet]`: `docs/conventions-ratchet.md`. Local: `git-wrapper` is `src/git_utils.py`, `must-use` is the pooled session in `src/clients/_loopback_http.py`, and `secret-compare` is off (`hmac.compare_digest` has six callers and no owning helper).
  - `[runtime_write_ratchet]`: `docs/runtime-write-ratchet.md`.
  - `[usage_track_ratchet]`: `docs/usage-track-ratchet.md`. A feature counted on success calls `usage.track('<id>')` from `static/usage.js`.
  - `[ux_surface_ratchet]`: `docs/ux-surface-ratchet.md`. A row menu's call site stamps `.dataset.surface` on what `attach(...)` returns.
  - `[design_lint_ratchet]`: `docs/design-lint-ratchet.md`.
  - `[request_budget_ratchet]`: `docs/request-budget-ratchet.md`. Local: page polls run on `app/webapp/static/_vendored/poll/`.
  - `[windows_only_ratchet]`: `docs/windows-only-ratchet.md`.
  - `[probe_fake_ratchet]`: `docs/probe-fake-ratchet.md`. A new probe module joins `probes` with its fakes in `tests/unit/probes/`; a `MAC_NIGHTLY: unverified` gate line is reported as such.
  - `[port_host_ratchet]`: `docs/port-host-ratchet.md`. A hub client asks `src.clients.hub_url.endpoint(cfg)`, which honours the Settings switch.
  - `[install_standard_ratchet]`: `docs/install-standard-ratchet.md`.
  - `[personal_data_ratchet]`: `docs/personal-data-ratchet.md`.
  - `[glossary_ratchet]`: `docs/glossary-ratchet.md`.
  - `[start_here_ratchet]`: `docs/start-here-ratchet.md`.
- **Test-to-code ratchet (#1753).** The gate fails when code lines under `tests/` over `src/` + `app/` rise above `.fleet.toml` `[test_weight] ratio_ceiling`; exit 3 (count not established) is a failure. After a trim, `python -m scripts.suite_weight_ratchet --update` lowers it; `--raise-ceiling` is the only way up, and its PR says why. Detail: `docs/verification.md`.
- **Docs links resolve (#1752).** `tests/unit/repo/test_docs_links.py` fails the build on a relative link or `#anchor` in `README.md`, `CLAUDE.md` or `docs/*.md` that does not resolve; fix a moved section's inbound links in the same PR.
- **Verification — the pre-ship gate is `C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -File scripts/verify-before-ship.ps1`** (boots its own disposable webapp + session-host, no tray needed); run it before declaring any webapp/launcher/session-host change done. Detail: [`docs/verification.md`](docs/verification.md).
  - **Never pipe the gate (#1086).** A pipeline's status is its *last* command's, so `verify-before-ship.ps1 | tail -40` reports `tail`'s exit code. Redirect and read the file: `C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -File scripts/verify-before-ship.ps1 > gate.log 2>&1; echo "exit=$?"` then `tail -40 gate.log`. Where a pipe is unavoidable, assert on the final line, `GATE-RESULT: PASS` / `GATE-RESULT: FAIL`; its *absence* (killed, timed out, never parsed) is not a pass either. Under bash, `${PIPESTATUS[0]}` works too.
  - Dev loop with the tray up: `.\scripts\run-e2e.ps1` (both projections) or `--browser chromium` for a faster pass. Targeting the live `:8445` tray is an explicit opt-in (#386): the script sets `LAUNCHER_E2E_LIVE=1`; a bare `pytest tests/e2e` (no `LAUNCHER_E2E_AUTOBOOT=1` either) exits with a guard message. Never point ad-hoc pytest at the live webapp.
  - Suite = `tests/e2e/shell/test_smoke.py` plus one regression test per closed iPhone bite; `tests/e2e/` is its own index. PTY write-boundary byte-loss has a non-browser guard, `tests/unit/session_host/test_session_host_pty_realpty.py`. Non-browser suite alone: `pytest tests -m "not smoke" -v`.
  - **Screenshot baseline (#1820):** the gate's last stage compares `tests/e2e/shots/` (five tabs, phone + desktop, light + dark; fictional data) via the vendored `scripts/shot_baseline.py`; a move-only PR quotes `shot baseline: PASS -- N of N ... 0 drifted` and touches no PNG. A deliberate UI change re-baselines in the same PR: `LAUNCHER_E2E_AUTOBOOT=1 python -m pytest tests/e2e/screens/test_screen_shots.py`, check `git diff --stat -- tests/e2e/shots`, `git add tests/e2e/shots`. Detail: [`docs/verification.md`](docs/verification.md).
  - **Modal contract (#545): a dialog has a header ✕ close plus one full-width primary action.**
  - **WebKit/iPhone is opt-in per test (#1220):** only a test marked `iphone` also runs on WebKit/iPhone, and a new test that measures anything visual gets `@pytest.mark.iphone`. What qualifies and the test that enforces it: `docs/verification.md`.
  - **The e2e phase is diff-proportionate (#568):** byte-compile + the non-e2e pytest suite always run; the *browser* slice is routed against `main` by `scripts/classify_e2e.py` (the scaffold's classifier, byte-verbatim; rules in `.fleet.toml` `[e2e]`, #955): a static-asset-only diff runs Chromium-only smoke, a backend/docs-only diff runs no browser suite, and any `.js`/`.css`/real-page/session-host/e2e-test change (or any mixed/ambiguous diff) runs the full dual-projection suite, narrowed to one declared `[[e2e.surface]]` (Board, Life OS) when every such path sits in it. Uncertainty escalates to full, never narrows; the tier + triggering paths print to console and `webapp/verify-progress.log`.
  - **Gate runtime is a property of this host: re-measure before trusting any figure** (#1512, #1515). Worker counts: `$UnitDefaultWorkers` (override `UNIT_WORKERS`) and `$E2EDefaultWorkers` (override `E2E_WORKERS`; `1` = serial) in `scripts/e2e-gate-route.ps1`. Keep the disposable webapp scoped to the launch target (`pin_launch_target`, #1512). Tests marked `serial` run after the workers. Progress goes to gitignored `webapp/verify-progress.log` (lines tagged `[gw1]`); on a run that looks wedged, every `START` without a matching `DONE` is a test still in flight — read them all before killing anything.
- **Restart and verify before hand-off** — procedure: [`docs/restart-and-liveness.md`](docs/restart-and-liveness.md). Recipe: after the gate passes (unless I said not to), `.\tray.bat --restart` (reclaims `:8445`, preserves `:8446`), from PowerShell (`./tray.bat --restart` in Git Bash; never the bare `tray.bat --restart`, which is found by no shell here, and never Git Bash `cmd.exe /c "tray.bat --restart"`, which exits 0 having restarted nothing), between `python -m src.launching.restart_check snapshot` and `verify` (a bounded poll of `GET /api/version` that passes only on a new `pid` from this checkout plus `git_sha` matching `HEAD`; exit 1/2 = not confirmed, never "live"). A session-host-path change is not live until `:8446` restarts: gate on `session_host.stale_relevant` (`true` → report "merged, not yet live"), and never restart `:8446` as a side effect of finishing an issue.

## session-host
- what/why: the `:8446` session-host (`app/webapp/session_host/`, `app/__init__.py`, `app/webapp/__init__.py`, `src/__init__.py`, `src/agents.py`, `src/app_config.py`, `src/audit.py`, `src/chief_session_end.py`, `src/diagnostics.py`, `src/env_path.py`, `src/ports_scan.py`, `src/runtime_files.py`, `src/session_host.py`, `src/session_host_composer.py`, `src/session_host_input.py`, `src/session_host_scan.py`, `src/session_hosting/`, `src/subprocess_flags.py`, `src/vt_snapshot.py`, and `src.build_info` from the pinned `fleet-helpers` package) hosts the user's live Coding/PTY sessions. Spawned detached from the tray subtree (`cmd /c start`, re-parented per project-scaffolding#35) so a `taskkill /T` subtree kill can't reach it, and the fresh tray re-adopts it; deliberately excluded from `tray.bat --restart`'s port-reclaim sweep to protect those live sessions (#611/#615).
- path list: that list is the session-host server module's **first-party import closure** — `src.session_host_paths.session_host_import_closure()` computes it statically from the import graph and `tests/unit/session_host/test_session_host_paths.py` fails when the declaration drifts from it (#923). Add the module here in the same PR that makes the session-host import it — the test tells you. Out of scope: the argparse bootstrap above the server module (scripts/launcher.py → the CLI dispatcher). Deliberately *kept off* the closure: `src/console_input.py` (#967), which `RemoteSession.submit_input` runs as a fresh `python -m` subprocess per message — a fix there is live on the next send without a `:8446` restart.
- update command: `.venv\Scripts\python.exe -m src.launching.ps_script scripts\restart-session-host.ps1 -Confirm` (confirmation-gated, manual/operator-only — kills every live PTY including a standing fleet chief; never wired into a normal ship flow; bare, without `-Confirm`, it exits 1 and does nothing). Wraps `tray_lifecycle.ps1 reclaim` on the configured session-host port, then `tray.bat --restart`, then polls `/api/version` until `session_host.freshness` is `fresh` or `stale-irrelevant`.
- liveness signal: `GET /api/version`'s `session_host.freshness`, one of `unreachable`, `unknown`, `fresh`, `stale-irrelevant`, `stale-relevant`, `stale-unknown`; it folds `reachable`, `stale` (the raw sha-diff fact) and `stale_relevant` (whether a declared path here was actually touched — #635), which stay in the payload
- NOT restarted/deployed by: `tray.bat --restart`

## Internal architecture

[`docs/architecture.mmd`](docs/architecture.mmd) is a hand-authored Mermaid diagram of this repo's internal structure. Update it in the same PR as any material structural change (a new tab/router, a process split, a script relocated) — same anti-staleness contract as `.fleet.toml`. Only one slice is enforced: `tests/unit/repo/test_architecture_diagram.py` fails when a mounted router isn't named in the routers subgraph (#725); the rest is convention.

## UX surface
*The design-conformance gate the `/issue-{start,finish,yolo}` skills read (convention: `project-scaffolding#83`). This is a live, parseable block — the product is the FastAPI + static PWA under `app/webapp/`.*

- design spec applies: yes        # `no` would make the gate a permanent no-op; this repo serves a real PWA
- paths:
  - app/webapp/static/**/*.css
  - app/webapp/static/**/*.{js,html}
- key views:                      # single tabbed SPA served at `/`
  - /          (Coding · Apps · Jobs · Life OS · Board tabs, plus the Settings pane)

## CI expectations
- **No hosted workflow.** The fleet's Mac Mini nightly (`nightly-mac` in project-scaffolding, configured by this repo's `.fleet.toml` `[ci.nightly]` table) is this repo's only CI: a fresh `.venv` from `requirements.txt` and the committed samples, the unit suite without the `windows_only` tests, then the e2e suite on WebKit. Detail: [`docs/verification.md`](docs/verification.md), "The Mac nightly".
- **It checks `main` after the fact and gates nothing.** The Windows local gate stays the contract: it runs every test, and a browser-visible change is proven only by it on this box. A red `app-launcher` job in a night is fixed first, before anything else lands on that surface.

## E2E browser suite — local gate only
Reasoning and examples: [`docs/e2e-conventions.md`](docs/e2e-conventions.md).

- **A timeout in a flaky leg is a flake, not the diff, so rerun once** (PTY input delivery #58, the webkit kill test #286). The real-agent replay pin (#444) is load-sensitive: a red there means check host load. Tunables: `docs/e2e-conventions.md`.
- **Mock non-deterministic boot fetches before `goto()`, don't widen a timeout** (#510).
- **Poll with the fake clock** (`tests/e2e/_fake_clock.py`) and wait on requests (`wait_until`, `flush_requests`); never sleep on a guess (#1376).
- **Assert on a polled-re-render surface** only through auto-retrying `expect()` or `stable_read` / `stable_eval`, never a raw `evaluate()` / `bounding_box()` read (#680, #1346).
- **A test that opens the terminal overlay uses `E2E_OVERLAY_OPEN_MS` (#887), never a literal.**
- **The default Playwright action + navigation timeout is capped at 15s** (`E2E_DEFAULT_TIMEOUT_MS`, #186) so a hang names its locator.
