# Jobs tab — reference

The launcher's third surface — a remote-fireable definition + trigger + history layer for one-shot Python scripts and scheduled jobs. Each job is defined once, then any trigger (phone tap, Stream Deck button, schedule) funnels through one executor and produces a uniform run record.

## Why a third surface

The Apps tab launches long-running services (Streamlit, FastAPI siblings, tunnels). The Coding tab launches coding agents in project folders. Both have completely different lifecycles from one-shot scripts: the latter run, exit, and need a "did it work?" record. The Stream Deck can already fire them from the desk, but with no status feedback and no remote trigger. Jobs is the missing piece — same fire-and-forget contract, but reachable from the phone and tied into a uniform history.

## Architecture

```
   phone tap  --+
 Stream Deck  --+--> POST /api/jobs/<id>/run --+
   schedule   --+                              +--> scripts/launcher.py run-job <id>
 (Task Sched) ----------------------------------+         |
                                                          +-- resolve interpreter
                                                          +-- capture output + exit code
                                                          +-- write run record
                                                                     |
                                              webapp/jobs/<id>/<run>/  <-- history
```

The single executor is `app/cli/commands/run_job_cmd.py` (`scripts/launcher.py run-job <id>`). Task Scheduler calls it directly; the webapp's `POST /api/jobs/<id>/run` route pre-creates the run dir, returns the new `run_id` immediately, then spawns the executor detached so the request never blocks.

## Data model — `config/jobs.json`

Gitignored. Committed template at `config/jobs.sample.json`. Separate file from `apps.json` because the shape is materially different (schedule, run lifecycle).

```json
{
  "jobs": [
    {
      "id": "reporting-daily",
      "name": "Daily Reporting",
      "script_path": "<root>\\content-management\\launch_reporting.bat",
      "args": "auto",
      "schedule": { "type": "daily", "at": "06:00" },
      "added_at": "2026-05-23T07:00:00"
    },
    {
      "id": "linkedin-scrape",
      "name": "LinkedIn Scrape",
      "script_path": "<root>\\content-management\\engagement\\linkedin\\scrape_comments.py",
      "args": "",
      "schedule": { "type": "daily_times", "at": ["06:00", "12:00", "18:00"] },
      "added_at": "2026-05-23T07:00:00"
    }
  ]
}
```

### Job kinds

Dispatch goes through a small registry, `src/jobs_kinds/` — one module per kind, each contributing a `validate()` (save-time pre-flight) and a `build_argv()` (the actual invocation). `app/cli/commands/run_job_cmd.py::build_invocation` just resolves which kind a job is and delegates; there is no `if suffix == …` ladder anymore.

A job's `kind` field selects the module. **`kind` is optional** — when absent, the kind is inferred from `script_path`'s suffix (`.py` → `python`, `.bat` → `batch`), exactly the two cases that worked before this registry existed. Every pre-existing `jobs.json` row keeps dispatching identically with no migration. New kinds (`powershell`, `shell-wsl`, `inline-shell`, `http-check`) always require an explicit `kind` — suffix-inference never expands beyond `.py`/`.bat`.

| `kind` | `script_path` | `kind_config` | How it runs | cwd |
| --- | --- | --- | --- | --- |
| `python` (or omitted, `.py` suffix) | required, `.py` | — | `<venv>/python.exe <script> <args>`, `PYTHONPATH = <project root>` | project root (dir containing the resolved `.venv`) |
| `batch` (or omitted, `.bat` suffix) | required, `.bat` | — | `cmd.exe /c <script> <args>` | `script_path.parent` |
| `powershell` | required, `.ps1` | — | through `src/launching/ps_script.py`, which never overrides the execution policy: `powershell.exe -NoProfile -NonInteractive -File <script> <args>` (absolute pwsh-5.1 path) where the policy lets a local file run (`Bypass`, `Unrestricted`, `RemoteSigned`), otherwise (`AllSigned`, `Restricted`, or a policy that could not be read) the script is loaded as text and run as a ScriptBlock, its path and arguments passed in the child's environment. Under the ScriptBlock launch `$PSScriptRoot` is the script's folder, but `$PSCommandPath` and `$MyInvocation.MyCommand.Path` are empty | `script_path.parent` |
| `shell-wsl` | required, `.sh` | — | `wsl bash <script> <args>` | `script_path.parent` |
| `inline-shell` | must be empty | `{script_body, ext}` | body written to `webapp/jobs/<id>/<run>/_inline<ext>`, then dispatched through whichever of the three shapes above matches `ext` (`.ps1`/`.bat`/`.sh`) | matches the delegated kind |
| `http-check` | must be empty | `{url, method?, expect_status?, timeout?, allow_loopback?}` | `python -m src.jobs_kinds.http_check_probe --url … --method … --expect-status … --timeout …` — a tiny built-in probe, no external script | project root |

`python`'s venv walk-up (`src.jobs.run.spawn.resolve_venv_python`) starts from `script_path.parent` and falls back to `sys.executable` if no ancestor `.venv\Scripts\python.exe` is found — the PYTHONPATH bit fixes the "out-of-tree script imports project packages" gotcha (see global CLAUDE.md). `shell-wsl` is opt-in: pre-flight surfaces a warning (not a blocking error) when `wsl.exe` isn't resolvable on PATH.

`args` is split on whitespace and appended to every kind's argv tail except `http-check` (its probe takes fixed flags only). If you need an argument containing spaces, put it inside the script/wrapper rather than relying on shell quoting.

#### `inline-shell` — a body instead of a file

For a script small enough that a standalone file on disk is more ceremony than the job is worth. `kind_config.script_body` carries the literal contents; `kind_config.ext` (`.ps1` / `.bat` / `.sh`) picks which of the three native shapes runs it:

```json
{
  "id": "disk-cleanup-inline",
  "name": "Disk cleanup",
  "kind": "inline-shell",
  "kind_config": {
    "script_body": "Get-ChildItem -Path $env:TEMP -Recurse | Remove-Item -Force -ErrorAction SilentlyContinue\n",
    "ext": ".ps1"
  },
  "schedule": { "type": "weekly", "day": "SUN", "at": "03:00" }
}
```

At fire time the body is written to `webapp/jobs/<id>/<run_id>/_inline<ext>` — inside the run's own directory, so it's preserved alongside `run.json` / `output.log` for reproducibility (not a throwaway temp file elsewhere) — then dispatched exactly like a `powershell`/`batch`/`shell-wsl` job pointed at that file.

#### `http-check` — a synthetic kind, no script at all

Polls a URL and succeeds/fails on the response status — the "executor" is `src/jobs_kinds/http_check_probe.py`, a tiny script invoked via `python -m` (no user-authored script needed):

```json
{
  "id": "launcher-health-check",
  "name": "Launcher health check",
  "kind": "http-check",
  "kind_config": { "url": "https://127.0.0.1:8445/api/version", "expect_status": 200, "allow_loopback": true },
  "schedule": { "type": "hourly", "every": 1 }
}
```

`method` defaults to `GET`, `expect_status` to `200`, `timeout` to `10` seconds. The URL goes through the vendored `src/safe_outbound.py`: a private, link-local or cloud-metadata address is refused with its own reason, a redirect to one is refused at that hop, redirects are capped at 3 and a response body past 5 MiB fails the check. Loopback is refused too unless the job sets `allow_loopback: true`, which opens this PC only, never the LAN. The probe's stdout (status/timing/body-tail) lands in `output.log` exactly like any other job's script output — it reuses the executor's normal `subprocess.Popen`/tee/resource-sampler/exit-code machinery, nothing kind-specific.

#### Adding a new kind

1. Add a module under `src/jobs_kinds/` implementing the `JobKind` protocol (`base.py`): `name`, `validate(job) -> List[Problem]`, `build_argv(job, tail, param_env, run_dir) -> (argv, cwd, env_overlay)`.
2. Register it in `src/jobs_kinds/__init__.py`'s `KINDS` dict.
3. If it needs settings, read them from `job.kind_config` (a free-form dict) — no change to the `Job` dataclass required.

That's the whole surface — the executor, pre-flight, and router never need to know a new kind exists.

### Schedule types

A deliberately bounded set — no raw cron expressions, no Quartz-style strings. Adding a new schedule shape is a code change, not a config change.

| `type` | Fields | Materialises as |
| --- | --- | --- |
| `none` | — | No Task Scheduler entry (manual / Stream Deck only) |
| `minutes` | `every: int (>0)` | one task with `/SC MINUTE /MO <every>` |
| `hourly` | `every: int (1..23)` | one task with `/SC HOURLY /MO <every>` |
| `daily` | `at: "HH:MM"` | one task with `/SC DAILY /ST <at>` |
| `daily_times` | `at: ["HH:MM", …]` | **N tasks**, one per HH:MM, suffixed `-1`, `-2`, … |
| `weekly` | `day: "MON"…"SUN"`, `at: "HH:MM"` | one task with `/SC WEEKLY /D <day> /ST <at>` |
| `monthly` | `day: "MON"…"SUN"`, `at: "HH:MM"`: the first such weekday of each month, chip `1st THU 22:00` | one task with `/SC MONTHLY /MO FIRST /D <day> /ST <at>` |
| `once`   | `at: "YYYY-MM-DDTHH:MM"`          | one task registered from XML with that local start time — self-cleaning, see below |

`daily_times` is the one schedule type that fans out into multiple Task Scheduler entries. It exists because "every 6 hours at 06:00 / 12:00 / 18:00 (skip midnight)" doesn't fit any single preset cleanly — `hourly /MO 6` would also fire at 00:00, and three separate jobs would clutter the Jobs tab. The fan-out is invisible to the user: one row in `jobs.json` → one row in the Jobs tab → three wake-ups per day under the hood.

### Visible console

A job can carry `"visible": true` (omitted / `false` is the default). It changes two things, both aimed at a job you want to *watch* run on the PC while still capturing output for remote run-history:

```json
{
  "id": "codebase-audit-fleet",
  "name": "Monthly Codebase Audit (fleet)",
  "script_path": "<root>\\fleet-config\\audit-fleet.bat",
  "schedule": { "type": "monthly", "day": "THU", "at": "22:00" },
  "visible": true
}
```

- **Interpreter.** The scheduled task's `/TR` runs under `python.exe` (console subsystem) instead of the default silent `pythonw.exe`, so a console window appears when the task fires in the logged-on session. `src.jobs.task_run_command(job_id, visible=…)` picks the interpreter via `src.jobs.run.spawn.launcher_python(visible=…)`, which resolves the launcher venv's `python.exe`/`pythonw.exe` with a PATH fallback.
- **Output tee.** The executor spawns the child with `stdout=PIPE` and streams its combined output to **both** `output.log` (the remote run-history record, unchanged) and the launcher's own console (`sys.stdout.buffer`, guarded). A pythonw / detached fire has no console, so the console half is never started while the file half always works. A non-visible job keeps the original direct-to-file spawn — no pipe, no reader, byte-for-byte unchanged.
- **The console half is best-effort and lossy; the file half is the record.** The thread reading the child's pipe writes to `output.log` and nothing else — console chunks go onto a bounded queue (`_CONSOLE_QUEUE_MAX_CHUNKS`, ~256 KB) drained by a separate daemon thread, and a full queue **drops** the chunk. That is deliberate: a console that stops *draining* — a Windows console put into mark/select mode by a click is the classic trigger — blocks `write()` indefinitely with no exception and no timeout. When that write sits on the reader thread it stops the child's pipe being drained, the pipe fills, and the whole process tree deadlocks — the symptom is a `running` job that never progresses, with `output.log` frozen mid-write. At EOF the reader waits `_CONSOLE_DRAIN_TIMEOUT_SECONDS` for the console writer and then moves on regardless. Dropping is never silent — a run that drops emits a `console tee fell behind — dropped N chunk(s)` warning, from a throwaway thread because the root logger's `StreamHandler` writes to `stderr`, i.e. that same wedged console. So: watch the console for live progress, read `output.log` for what actually happened. The console writer only ever writes whole UTF-8 characters, carrying a split one to the next chunk: a Windows console `flush()` of part of a character never returns, which leaves the runner alive and pinning a core after the run is recorded.

`visible` round-trips through `POST`/`PUT` like `confirm` and is omitted from the stored row when false. It only affects **scheduled** fires meaningfully — a webapp/Stream-Deck fire spawns the executor detached with no console regardless, so the tee's console half no-ops there (the log half still works).

### Elevated (admin) jobs

A job can carry `"elevated": true` (omitted / `false` is the default) for a script whose target needs admin rights to do its work — e.g. restarting an app whose manifest requires elevation (`Start-Process`/`subprocess.Popen` from a non-elevated context fails silently: "the operation was canceled by the user", the signature of a blocked UAC prompt with nothing present to click "Yes").

```json
{
  "id": "hwinfo-restart",
  "name": "HWiNFO restart",
  "script_path": "<root>\\automation\\system\\hwinfo_restart.py",
  "schedule": { "type": "hourly", "every": 8 },
  "elevated": true
}
```

**The launcher never *creates* a Task Scheduler entry for an elevated job.** `/RL HIGHEST` — Task Scheduler's own silent elevation, needed so the scheduled fire runs elevated with no interactive UAC prompt — can only be set by an already-elevated *calling* process (empirically verified: an admin account running non-elevated gets `ERROR: Access is denied` on the `/Create` call; being in the Administrators group is not enough, the token itself must be elevated). The launcher's webapp always runs non-elevated, so `sync_schtasks()` never issues a `/Create` the moment `job.elevated` is true, on `POST /api/jobs`, `PUT /api/jobs/<id>` (any field edit), `pause`, or `resume`. A save still removes a stale **un-elevated** entry — otherwise a job that used to be non-elevated leaves its old scheduled task behind, still firing on its old schedule indefinitely — but it never removes a scheduled name registered with highest privileges, or one whose entry cannot be read: the launcher's delete would succeed and nothing it runs could put the entry back. Setting the schedule to `none`, or deleting the job, removes the entry, since there is nothing to recreate. A changed schedule keeps the old entry until it is re-registered by hand. An elevated job's real Task Scheduler entry is treated as **externally-managed**: everything else (registry row, run history, stats, the computed `next_run` sortable field) keeps working normally, but the entry itself must be registered and updated by hand, from an elevated shell:

```
schtasks /Create /F /TN "\AppLauncher\hwinfo-restart" /TR '"<root>\app-launcher\.venv\Scripts\pythonw.exe" "<root>\app-launcher\scripts\launcher.py" run-job hwinfo-restart' /SC HOURLY /MO 8 /RL HIGHEST
```

(Single-quote the `/TR` value in PowerShell — double-quoted strings there don't pass embedded `"` through literally.) The Jobs tab marks an elevated job with a `🔒 external schedule` flag in its job sheet so it's obvious which jobs the app isn't managing. The row still opens the sheet with its run history, and the kebab still offers the side-effect-free dry-run check. Run now is disabled (in the kebab and the sheet, with the reason as its label), pause/resume is withheld, and their API endpoints return `409`: the non-elevated launcher cannot honor those actions safely against an externally managed `/RL HIGHEST` task. `elevated` round-trips through `POST`/`PUT` like `visible` and is omitted from the stored row when false. There's no dedicated UI checkbox yet (same as `visible`) — set it directly in `config/jobs.json` or via the API.

### Logged-out (session-less) jobs

`schtasks /Create` takes no principal flags here, so Windows applies its default: `LogonType=InteractiveToken`, the "Run only when the user is logged on" checkbox. When no interactive session for the user exists at the trigger moment, Task Scheduler skips the trigger **silently** — no run, no error, no `LastTaskResult`, and (see the `StartWhenAvailable` note below) no catch-up once a session returns. An `\AppLauncher\` task with the default principal (no `session_less`) is exposed to this: a Windows Update servicing chain, or any other stretch that leaves the box logged out across a trigger, drops that run outright.

A job opts out with `"session_less": true`:

```json
{
  "id": "fleet-private-backup-daily",
  "name": "Fleet private backup",
  "script_path": "<root>\\fleet-config\\scripts\\backup.py",
  "schedule": { "type": "daily", "at": "03:00" },
  "session_less": true
}
```

**Mutually exclusive with `visible`** — an S4U task runs in session 0 with no desktop, so a console window has nowhere to render. Setting both is rejected with a 400 on `POST`/`PUT` and a `ValueError` on load, rather than resolved by precedence: which one you want is a real trade, not a default.

**The launcher never touches a session-less job's Task Scheduler entry at all** — no `/Create`, and unlike the elevated carve-out above, no *delete* either. Registering an S4U principal ("run whether the user is logged on or not", no stored password) needs elevation, which the webapp process never has: a measurement from a non-elevated shell showed that `/RU`+`/RP`, a direct `-LogonType S4U` registration at both `\AppLauncher\` and `\`, *and* the create-then-`Set-ScheduledTask` patch that works fine for *Settings* all return `Access is denied`. Deleting is skipped because a delete **would** succeed — and would destroy an entry this process can never recreate, silently killing the job. The cost of not deleting is that a schedule edit can leave a stale entry behind; that is reported loudly (see below) rather than papered over by destroying state.

Capability is not in question: a probe ran a real S4U token on this host and got 12/12 — same SID, `SessionId=0`, both backup destinations writable, loopback hub and outbound HTTPS reachable, `gh`'s Credential-Manager token still resolving, and headless `claude -p` working. The one measured delta is a shorter `PATH` (1429 vs 1701 chars), harmless while every job invokes absolute interpreter paths per the fleet convention — but worth a glance for a job that depends on a tool only present on the interactive `PATH`.

The registration command is generated for you: `GET /api/jobs` returns it as `registration_command` on any session-less row (`null` on every other job), built from the job's own schedule by `src.jobs.schedule.session_less_registration.registration_script`. Paste it into an **elevated** PowerShell. It fans out `daily_times` into the same `…-1`/`…-2` task names the rest of the app expects, and re-applies the fleet-wide on-battery/`StartWhenAvailable` settings, because `Register-ScheduledTask` replaces the whole settings object instead of merging into it. A `monthly` job is registered from task XML carrying the same action, principal and settings: `New-ScheduledTaskTrigger` has no monthly shape, and `Register-ScheduledTask` refuses a client-built `MSFT_TaskMonthlyDOWTrigger`. Each trigger's `StartBoundary` is rewritten as an offset-free local timestamp before registering, because `New-ScheduledTaskTrigger` stamps an absolute UTC instant that would otherwise leave the job an hour off after a daylight-saving change.

**Whether the entry actually carries that principal is checked, not assumed.** The missed-fire coverage scan reads `Logon Mode` out of the bulk `schtasks /Query /FO LIST /V` it already pays for, and reports a `principal_interactive` problem for a session-less job whose entry is still `Interactive only` — the failure mode where everything looks healthy (entry present, enabled, next-run populated) and nothing runs while logged out. An unreadable `Logon Mode` yields `unknown`, never a confident pass.

The Jobs tab marks the job's sheet with a `🌙 logged-out` flag. Pause/resume are withheld and return `409` (the entry is externally managed, so parking the schedule here would leave Task Scheduler firing on the old one), but **Run-now stays available** — that spawns the executor in this session directly and never touches the scheduled entry. Like `visible` and `elevated`, there's no dedicated UI checkbox: set it in `config/jobs.json` or via the API.

**`StartWhenAvailable` does *not* rescue a no-session skip.** Windows documents the flag as catching up a *"machine was down"* window — a reboot, not a sign-out — and that distinction holds here too: a trigger that comes due while the box is signed out (but still powered on and running) logs Task Scheduler operational event **332** (*"did not launch task ... because user ... was not logged on when the launching conditions were met"*) and never runs, `StartWhenAvailable` or not. On the next sign-in the task fires at most once, on its next natural schedule slot — it does not queue or replay the triggers it missed while logged out.

**So the exposure of a default-principal `\AppLauncher\` task is loss, not delay.** Every trigger that comes due while the box sits logged out is dropped outright and silently, and `StartWhenAvailable` buys nothing against it — the flag stays worth having for genuine machine-down windows, but it is not a mitigation for this loss. The only fix is the S4U principal (`session_less: true`), decided per job against the `visible` trade, never as a blanket change.

### Grok Bot ensure (every 10 minutes)

The sample `grokbot-ensure` row runs fleet-config's `skills/_lib/grokbot/status.py ensure` every 10 minutes (`minutes` schedule). It is a `.py` job, so the venv walk-up from the script finds fleet-config's own `.venv`. `ensure` runs synchronously, finishes well inside a minute, never kills a process, and starts the Grok Bot desktop app minimized when it is down. Its exit code is the run's outcome:

| Exit | Meaning | Run |
| --- | --- | --- |
| `0` | App is up and signed in | success |
| `1` | App is down (and was started) or signed out | failed |
| `3` | State could not be established; nothing was started | failed |

The row sets no `alert_on_failure` and declares no `exit_outcomes`: `1` and `3` show as failed runs on the Board, and the helper sends its own single attention ping per outage after two failed checks, so a second alert from the launcher would only double it. The sample is committed; enabling it on a machine is an add through the Jobs tab or `POST /api/jobs`, never a hand edit of `config/jobs.json`.

### Cooldown

A job can declare a per-job `cooldown_seconds`: a debounce window that prevents rapid manual fires (phone double-tap, Stream Deck button mash) from spawning overlapping runs of the same script.

```json
{
  "id": "reporting-daily",
  "name": "Daily Reporting",
  "script_path": "<root>\\content-management\\launch_reporting.bat",
  "args": "auto",
  "schedule": { "type": "daily", "at": "06:00" },
  "cooldown_seconds": 120
}
```

- **Range.** `null` (or omitted) and `0` both mean "no cooldown". Otherwise the value must be an `int` in `[1, 86400]` — the upper bound (one day) catches obvious typos like millisecond values; bools are rejected explicitly because `bool` is a subclass of `int` in Python.
- **Anchor.** The window is measured from the **most recent non-skipped run's** `started_at`. Skipped records are deliberately ignored: anchoring on them would turn the fixed cooldown into a sliding debounce, where every rejected mash-fire pushed the next allowed fire further away.
- **Manual fires inside the window** (phone tap, Stream Deck, any `POST /api/jobs/<id>/run`) are rejected at the route with `HTTP 429`. Response:
  - `Retry-After: <seconds>` header (HTTP-standard, for unsophisticated clients).
  - JSON body: `{"detail": {"detail": "cooldown", "retry_after_seconds": <int>, "cooldown_seconds": <int>}}`.
  - No run dir is created — a rejected manual fire leaves zero on-disk footprint.
  - The UI surfaces a toast: *"⏭ Skipped — cooled down for N more s."*
- **Scheduled fires inside the window** (Task Scheduler firing the executor directly) cannot be intercepted at the route, so the executor itself performs the same admission check. It writes a `skipped` run record (no spawn, no `output.log`) and exits 0. The record carries `status="skipped"`, `note="cooldown"`, `cooldown_seconds`, `cooldown_remaining_seconds`, and `cooldown_anchor_run_id` for audit clarity. Skipped records do **not** contribute to p50/p95/success-rate stats and do **not** count toward the failure-streak notification gate.

### `once` schedule + pause/resume

#### `once`

A `once` schedule fires exactly one time at the named instant, then deletes itself. The `at` is ISO-style `YYYY-MM-DDTHH:MM` (no seconds, no timezone) — the format that `<input type="datetime-local">` emits, so the dialog round-trips without conversion.

```json
{ "schedule": { "type": "once", "at": "2026-06-01T14:30" } }
```

- **schtasks fan-out:** one task, registered with `/Create /XML`: a `TimeTrigger` whose `StartBoundary` is the ISO local time. `/SC ONCE /SD` is not used because `schtasks` reads `/SD` in the PC's short date pattern: a `dd/mm/yyyy` PC rejects `YYYY/MM/DD`, `YYYY-MM-DD` and `MM/DD/YYYY`.
- **Self-cleaning:** when a `once` job fires via Task Scheduler (`trigger="scheduled"`), the executor's finalisation removes the schtasks entry and flips the registry's `schedule` to `type: "none"` so the row stops advertising a past-tense "once" instant. **Manual fires of a `once` job leave the schedule intact** so a deferred future fire is still possible.

#### Pause / resume

Any schedule can be paused. Pause is a **state marker, not a new schedule shape** — the live `schedule` flips to `none` (so the schtasks resync layer deletes the entries) and the original is parked under `paused_schedule`. Resume restores it byte-for-byte.

```json
{
  "schedule":        { "type": "none" },
  "paused_schedule": { "type": "daily", "at": "06:00" }
}
```

- **Endpoints:** `POST /api/jobs/<id>/pause` and `POST /api/jobs/<id>/resume`. Pause on a manual-only job returns `400 cannot pause a job whose schedule is 'none'` (no parked payload would survive a load → save cycle anyway). Pause is idempotent: pausing an already-paused job is a no-op so accidentally pressing ⏸ twice doesn't lose the parked payload.
- **`schedule_chip`** for a paused job reads "paused — was <original chip>" so the user can see at a glance both that the schedule isn't ticking and what it will restore to.
- **UI:** **Pause** / **Resume** in the kebab of every row whose live or parked schedule isn't `none`. A paused row's meta reads "Was daily 07:00" beside a neutral **paused** chip, and its fires leave Next up.

### DAG chaining

A job can declare downstream consequences:

```json
{
  "id": "scrape",
  "name": "Scrape",
  "script_path": "...",
  "on_success": ["transform"],
  "on_failure": ["alert-failure"]
}
```

After the executor finalises a run, it loads the current registry (so a user edit between spawn and finalise takes effect on the next chain hop without a webapp restart), picks `on_success` if `status == "success"` or `on_failure` if `status == "failed"`, and dispatches each downstream via the same mutex-aware admission path the route uses. The downstream run carries `trigger="chain:<upstream_id>"` and `chained_from=<upstream_id>` on its `run.json`.

A run that [failed before it started](#failure-notifications) fires `on_failure` too, once per failure: the once-per-streak rule is for alerts only. A run nothing ever picked up fires it when the reaper fails the run, or at the next sweep if that happened in the middle of another Job's admission.

- **Cycle guard.** Both `add_job` and `update_job` run a DFS over the union of `on_success ∪ on_failure` and reject any change that introduces a cycle. The error message names the cycle path (e.g. `chain cycle detected: a → b → a`). Self-chains are rejected with a separate, clearer error.
- **Reference guard.** Every entry must point at an existing job id. A typo'd downstream is rejected at save time, so the dialog catches it instead of letting the chain silently no-op forever.
- **Cascade strip on delete.** Deleting a job strips its id from every other job's `on_success` / `on_failure` so the registry stays referentially clean (no dangling ids).
- **Interaction with mutex groups.** Chain fires go through `dispatch_chain_run`, which runs the same `mutex_collision` check as the route. A chained downstream that hits a busy mutex group lands in the queue with `status="queued"` and waits for drain like any other queued entry.
- **Interaction with cooldown.** Chain fires are intentionally exempt from cooldown — they're an explicit downstream consequence, not a user click. (Mirrors the executor's `scheduled`-only cooldown check from the other side.)

### Mutex groups

A job can declare a `mutex_group` — labelled **Exclusive group** in the job dialog — a free-form lowercase identifier (alnum + `_`/`-`, must start with a letter, ≤32 chars). Two jobs sharing a `mutex_group` are not allowed to have overlapping in-flight runs: when one is already `running` or `pending`, a fresh fire of any other member is **queued** rather than rejected, and the head run's finalisation pops the next queued entry and spawns it detached.

```json
{
  "id": "linkedin-scrape",
  "name": "LinkedIn Scrape",
  "script_path": "...",
  "mutex_group": "chrome-profile"
}
```

- **Admission points.** Every fire is gated before it runs, on whichever side of the process boundary it arrives: manual / webhook / API fires at `admit_and_spawn_http` (`app/webapp/routers/jobs/jobs_run.py`), chain fires at `dispatch_chain_run` (`src/jobs/run/queue.py`), and **schtasks fires in the executor itself** (`_finalize_mutex_queue`, `app/cli/commands/run_job_cmd.py`) — Task Scheduler launches `run-job` directly and never touches the webapp, so without that third gate the weekly fleet chain, the main reason the feature exists, ran unserialized. The executor gate is scoped to `trigger == "scheduled"` **with no `--run-id`**: every already-admitted path pre-creates its run dir and passes `--run-id`, so the discriminator is what stops a drained entry (which replays its original `trigger="scheduled"`) being pushed straight back onto the queue it was just released from. Mirrors the `scheduled`-only cooldown gate next to it, and runs *after* it — a cooled-down fire is a no-op and shouldn't occupy a queue slot.
- **One implementation behind those three points.** The gates differ in *when* they run and what they do with the outcome, but the admission itself — collision check, run-dir creation, the queued record, the enqueue, the spawn — is `src.jobs.run.queue.admit_and_spawn`, called by all three. It had been copied three times and had already drifted (a chain-spawn failure wrote `status="failed"` to disk while returning `"pending"`). What stays per call site is genuinely site-specific: the route owns the cooldown gate and the HTTP framing, the executor owns the `scheduled`-with-no-`--run-id` scoping and passes `spawn_when_free=False` (it is already the process that will run the job inline, so with no collision the helper touches nothing and the executor proceeds), and the chain dispatcher supplies `chained_from`.
- **Failed spawns record why.** When `spawn_run_job_detached` raises `OSError` (the spawn itself failed) or `ArgvRejected` (the argv was refused before the spawn — see "cmd.exe-unsafe values" below), the run is finalised on disk as `status="failed"` / `exit_code=-1` with the reason on the record — `spawn_error` for route fires, `chain_spawn_error` for chain fires — plus a `refused` bool, instead of stranding a `pending` record with no explanation. The route answers `500 spawn failed: <reason>` for a genuine `OSError`, or `400 refused: <reason>` for a refused argv — a rejected request isn't "the server broke". (Executor fires never reach this branch: they queue or run inline, they never spawn.)
- **Queue file.** `webapp/jobs/_queue.json` — one JSON document, keyed by group → FIFO list of `{job_id, run_id, trigger, params}`. Mutations go through `os.replace` so the file is always a complete document. Empty groups are pruned out so the file stays tidy.
- **`status: "queued"`.** Queued runs land in history with `status="queued"`, `mutex_group`, and `mutex_blocked_by` (the id of the job currently holding the group). Queued runs do **not** contribute to p50/p95/success-rate stats and do **not** count toward the failure-streak gate. The route returns `{run_id, job_id, status: "queued", mutex_group, mutex_blocked_by}` so the UI can render a queue toast.
- **Drain triggers.** The mutex queue drains wherever a run of the group ends: the executor's finalisation block, after the head's `run.json` flips to `success`/`failed`; the kill endpoint; the stranded-run reaper; and every failure before the child process exists. A queued entry that cannot be started is failed, fires its `on_failure` chain, and the next entry is tried.
- **One run at a time.** `drain_mutex_queue` starts nothing while any run of the group is live, and that run's own end drains the queue instead. This covers a chained Job of the same group (it goes ahead of the queue) and a released run whose executor has not started yet: that one still reads `queued`, so its `released_at` stamp holds the group for the reaper's 120 s grace.
- **Double-spawn guard.** Just before spawning the drained head, `drain_mutex_queue` re-reads the head's `run.json` and refuses to spawn if its `status` is not `queued`. A concurrent finaliser racing us advances the queue forward (the head is popped) but does not double-fire the executor.
- **A release starts the run in its own Job's session.** A detached child inherits its parent's Windows session, so a queued or chained run whose Job belongs in the other kind of session (a `session_less` Job released from the desktop, a desktop Job released from session 0) is started through its own Task Scheduler entry (`src/jobs/run/release.py`): the record goes `pending` with `released_via: "task"`, and the executor the entry starts adopts that run instead of beginning its own. With no entry to start (schedule `none`), another run of the Job active, nobody logged on for a desktop Job, or a refused start, the run is spawned here and `release_note` says why. An accepted start that never reaches an executor is failed by the reaper like any `pending` run with no pid. A manual or webhook fire that finds its group free stays in the session it was asked from.
- **Every run record carries its session.** `session_id` is the Windows session the executor ran in (`"unknown"` where it cannot be read), and `session_note` gives the reason whenever that is not the kind of session the Job belongs in. A record whose executor never started (a refused spawn, a dry-run check) has no session to report.
- **Cross-host coordination.** Single-host only. Multi-host coordination is explicitly out of scope (see the umbrella issue).

### Parameters

A job can declare typed inputs collected at run-time. With no `params`, **Run now** (the row kebab's first item, or the job sheet's primary action) fires immediately. With one or more `params`, Run now opens a small dialog so the user supplies values; the executor composes them into argv (and env) safely.

```json
{
  "id": "linkedin-scrape",
  "name": "LinkedIn Scrape",
  "script_path": "<root>\\content-management\\engagement\\linkedin\\scrape_comments.py",
  "args": "",
  "schedule": { "type": "none" },
  "params": [
    { "name": "since", "kind": "date", "flag": "--since" },
    { "name": "tier", "kind": "enum",
      "options": ["smb", "mid", "enterprise"],
      "default": "smb", "flag": "--tier" },
    { "name": "verbose", "kind": "bool", "flag": "--verbose",
      "default": false }
  ]
}
```

Submitting the dialog with `since = 2026-06-01`, `tier = mid`, `verbose = true` runs:

<!-- bare-command-exempt: the argv the executor composes for another project's job script, which that project's own interpreter runs -->
```
python scrape_comments.py --since 2026-06-01 --tier mid --verbose
```

#### Param schema

| Field      | Type                                                   | Notes                                                                                 |
|------------|--------------------------------------------------------|---------------------------------------------------------------------------------------|
| `name`     | snake_case string, unique within the job               | identifier used to key user input and to label the dialog field                       |
| `kind`     | one of `string` \| `int` \| `enum` \| `bool` \| `date` | bounded; anything else fails validation                                               |
| `default`  | kind-typed, optional                                   | pre-fills the dialog; presence makes the param non-required unless `required: true`   |
| `required` | bool, optional                                         | defaults to `false` when `default` is set, else `true`                                |
| `options`  | non-empty list of strings, required iff `kind: enum`   | renders as a `<select>`                                                               |
| `flag`     | string (`--…`), optional                               | when set, emits `<flag> <value>` (or just `<flag>` for truthy bool); absent → positional |
| `env`      | UPPER_SNAKE_CASE string, optional                      | when set, value lands in the executor's env overlay instead of argv (mutually exclusive with `flag`) |

Bool params require either `flag` or `env` — they have no useful positional encoding.

#### Composition rules

- Params iterate in declaration order; positional + flag args interleave in that order, so the list controls argv layout.
- `kind: bool` with `flag` emits just `<flag>` when truthy and is omitted when falsy.
- `env`-mapped params contribute to the env overlay, never argv.
- The legacy free-form `args` field is composed **after** the param-driven argv as a whitespace-split tail. Existing jobs continue to work unchanged.

#### cmd.exe-unsafe values

A param value bound for a `.bat` dispatch or the `cmd /c start` re-parent hop
(`src.jobs.run.spawn.spawn_run_job_detached`) is tokenized a second time by
`cmd.exe`, which doesn't honour Python's argv-quoting convention. `src.jobs.registry.argv.reject_cmd_unsafe`
(the single source for both hops) refuses:

- Any of `"&|^<>` — cmd operators that flip the value out of quoting.
- A `%name%`-shaped substring (e.g. `%PATH%`, `%USERPROFILE%`) — cmd expands
  this to the PC's own environment variable at that hop, an
  information-disclosure risk for a webhook-mapped value the HMAC only
  proves the *sender* of, not the *content* of.

A bare `%` is otherwise allowed — an ordinary URL-encoded value (`...%20...`)
is not rejected, only a pair that resembles a real environment-variable
reference. A refused value never reaches the spawn: it raises
`src.jobs.registry.argv.ArgvRejected` (a `ValueError` subclass), which `POST
/api/jobs/<id>/run` and the webhook route answer with `400 refused: <reason>`
rather than firing the job.

#### Re-run from history

A run record persists the typed payload as `params: {name: value}`. Each row in the runs list grows a small ↻ button that opens the run dialog **pre-filled** with that record's values. If the job's schema has changed since the run (a param was removed or renamed), the dialog drops the unknown keys and surfaces a yellow note before letting the user submit.

## Webhook-target jobs

Phone tap, Stream Deck, and schedule are all *pull* triggers — something the
user owns decides to fire the job. A webhook is the *push* direction: an
external service (GitHub, Stripe, IFTTT/Zapier/a custom script) POSTs
straight into `POST /api/jobs/<id>/hook` and the job fires, with the payload
turned into the same typed `params` a manual run would supply.

### Security boundary — no bearer, ever

`/hook` sits **outside** the bearer-token gate entirely (`src/middleware/routes.py`'s
`is_webhook_hook_path`) — an external service can't be handed the SPA's
all-powerful bearer, and baking it into a third-party integration's URL store
would be the same blast radius as leaking the token outright. Instead the
route trusts **only** the job's own provider-specific signature:

- **`github`** — `X-Hub-Signature-256: sha256=<hex>`, an HMAC-SHA256 of the
  raw request body, `hmac.compare_digest`-checked. The `X-GitHub-Delivery` id
  is required and each id is accepted once per job inside a one-hour window.
- **`stripe`** — `Stripe-Signature: t=<epoch>,v1=<hex>`, HMAC-SHA256 of
  `f"{t}.{body}"`; `t` must be within 300 s (Stripe's own SDK default) of
  now, rejecting a replayed-but-otherwise-valid signature.
- **`generic`** — the catch-all for IFTTT, Zapier, or any custom script.
  `X-Webhook-Timestamp` (epoch seconds), `X-Webhook-Nonce` (`A-Za-z0-9_-`,
  up to 200 characters) and `X-Webhook-Signature: [sha256=]<hex>`, an
  HMAC-SHA256 of `f"{timestamp}.{nonce}.{body}"`. The signature covers the
  timestamp and nonce, so a replayer cannot refresh either. A bare shared
  token is not accepted.

After the signature, the event filter and the mapping check, a replay guard
(`src/webhook_replay.py`) refuses a repeat or a stale delivery with its own
reason in the `detail`: `refused: replayed` (`409`), `refused: stale` or
`from_future` (a generic timestamp outside the 5-minute window), `refused:
no_id` and `no_timestamp` (all `400`), and `refused: store_full` (`503`). A
refused delivery writes no run record. Ids live in memory: a restart forgets
them, and for GitHub (which signs no timestamp) a delivery replayed after the
window or a restart is not caught. GitHub's own "Redeliver" button reuses the
delivery id, so it is refused inside the window.

A request that fails signature verification (or names an unknown/missing
provider secret) gets a `401` and **writes no run record at all** — nothing
touches disk until the signature is verified. This means the `/hook` URL
itself is safe to hand to the external service in plaintext.

### Job shape

```json
{
  "id": "gh-push-deploy",
  "name": "Deploy on GitHub push",
  "script_path": "<root>\\automation\\deploy\\deploy.py",
  "params": [
    { "name": "repo", "kind": "string", "flag": "--repo" },
    { "name": "branch", "kind": "string", "flag": "--branch" }
  ],
  "webhook": {
    "provider": "github",
    "secret": "$secret:gh_deploy",
    "mapping": {
      "repo": "$.repository.full_name",
      "branch": "$.ref"
    },
    "events": ["push"]
  }
}
```

| Field | Type | Notes |
| --- | --- | --- |
| `provider` | `"github"` \| `"stripe"` \| `"generic"` | Selects the verification scheme above |
| `secret` | string | A literal value, or `$secret:<key>` resolved against `webapp_config.json`'s `secrets` block at fire time (see below) |
| `mapping` | `{param_name: jsonpath}` | Keys **must match a name in this job's `params`** — resolution reuses the exact same `compose_argv` composition a manual run goes through, so there is no separate argv-building logic for a webhook fire |
| `events` | list of strings, GitHub only | `X-GitHub-Event` allowlist; empty (or omitted) accepts every event. A filtered-out event returns `204` with no run record |

### Payload → params mapping

`mapping` values are a small JSONPath-lite dot-path: `$.repository.full_name`,
with optional list indices (`$.commits[0].id`). A path that doesn't resolve
against a *particular* event's shape is silently omitted from the mapped
params — not fatal — so one job's mapping can list fields from several event
types without erroring on whichever one didn't fire. A mapping key that
doesn't match any declared `Param` name **does** fail (`400`, no run record)
— the same "unknown param" rejection a manual run's bad payload gets.

Two worked examples:

- **GitHub `push`** — `{"repo": "$.repository.full_name", "branch": "$.ref"}`
  against a standard push payload.
- **Stripe `payment_intent.succeeded`** — `{"intent_id": "$.data.object.id"}`
  pulls the PaymentIntent id out of the event envelope.

A mapped value that lands in a string param is refused with `400` at fire
time if it can't survive the `cmd /c start` / `.bat` hop — see "cmd.exe-unsafe
values" under Parameters above, including the `%name%` shape a payload field
could otherwise use to pull an environment variable out of the child.

### Secrets — the shared `secrets` block

`config/webapp_config.json` carries a `secrets: {key: value}` dict (gitignored,
alongside the existing `pushover_*` secrets). `$secret:<key>` in a job's
`webhook.secret` — and in any `Job.env` value, see "Per-job secrets & env"
below — resolves against it at fire time (`src.jobs.registry.secrets`). A literal string
works too — `jobs.json` is already gitignored — but `$secret:` keeps the
secret in one place instead of duplicated across every job that shares it, and
lets it rotate without touching `jobs.json`. This block shipped under the legacy key `webhook_secrets`, which still
loads; it was generalised and is renamed to `secrets` on save.

### Run record

A verified webhook fire dispatches through the same admission path (cooldown
+ mutex-group check) as a manual run, then writes the run exactly like any
other: `trigger: "webhook"`, `trigger_source: "webhook:<provider>"`, and the
mapped `params`. The raw payload is additionally persisted to
`_webhook.json` in the run's own directory — provider, the `X-GitHub-Event` /
`content-type` headers (never the signature or secret), and the parsed JSON
body — so the run is fully reproducible. `GET /api/jobs/<id>/runs/<run_id>`
surfaces it as `webhook_payload`; the Jobs-tab UI renders it in a collapsed
"🪝 Webhook payload" `<details>` under the output pane for the selected run.

### UI

A job with `webhook` configured shows a `🪝 <provider>` chip next to its
schedule chip. The job editor's **Webhook** section has a provider picker
(none/GitHub/Stripe/generic), a secret field, a GitHub-only event-allowlist
field, and a mapping editor (param-name / JSONPath row pairs, `+ Add mapping`)
— structurally identical to the Parameters editor just above it. Switching
the provider back to "None" and saving clears the job's webhook.

## Task Scheduler — `\AppLauncher\` namespace

All Jobs-tab schtasks entries live under the `\AppLauncher\` Task Scheduler folder. The naming rule:

- Single-task schedules → `\AppLauncher\<job_id>`
- `daily_times` → `\AppLauncher\<job_id>-1`, `-2`, … (one per HH:MM)

Sync is idempotent: on every create/edit, the launcher deletes the job's own entries first, then re-creates from the current schedule. Edits never leave stale entries behind. Delete-via-API removes both the registry row and every one of the job's entries.

A job's own entries are `\AppLauncher\<job_id>` and `<job_id>-<number>`, never everything sharing the prefix: `<job_id>-retry` is a different job, and so is `<job_id>-2` when a job carries that id (a duplicate name is suffixed that way).

No two jobs may claim one entry name, because `schtasks /Create /F` would overwrite the other job's entry without a word. A job claims its id (with or without an entry, since saving or deleting it removes that name) and every slot of its live or paused schedule. A new job's generated id skips past a clash; an explicit `id`, or an edit, that would clash is refused with a message naming the other job.

Each entry created, replaced or removed is logged to `webapp/jobs-scheduler.log` ([run troubleshooting](run-troubleshooting.md)).

The `/TR` (task run) command stored in Task Scheduler is quoted so paths containing spaces survive Task Scheduler's own tokenisation:

```
"<root>\app-launcher\.venv\Scripts\pythonw.exe" "<root>\app-launcher\scripts\launcher.py" run-job <job_id>
```

An `elevated: true` job (see "Elevated (admin) jobs") is never *created/recreated* by the launcher — its Task Scheduler entry (created by hand with `/RL HIGHEST`) is externally-managed. A stale non-elevated entry from a prior schedule is still deleted, though.

A `session_less: true` job (see "Logged-out (session-less) jobs") is not touched at all — neither created nor deleted, because the delete would succeed against an entry only an elevated shell can put back.

Every entry the launcher creates itself carries Windows' default `LogonType=InteractiveToken` principal, so it does not fire while the machine sits logged out. That is the default, not an oversight — see "Logged-out (session-less) jobs" for the opt-out and why it cannot be applied from this process.

Scheduled runs use `pythonw.exe` (silent — no console window appears on schedule fire). The repo's own `.venv` is preferred; a missing `.venv` falls back to `pythonw.exe` on PATH. A job with `"visible": true` (see "Visible console") instead runs under `python.exe` so a window appears on fire.

To inspect what's actually scheduled:

```powershell
schtasks /Query /TN "\AppLauncher\reporting-daily" /FO LIST /V
schtasks /Query /FO CSV /NH | findstr "AppLauncher"
```

## Run history — `webapp/jobs/<job_id>/<run_id>/`

Every run produces a directory with two canonical files, an artifact directory,
and one extra file for a webhook-triggered run:

| File | Content |
| --- | --- |
| `run.json` | One run's full metadata (schema below) |
| `output.log` | Combined stdout+stderr, raw bytes |
| `artifacts/` | Files the child deliberately preserves through `JOB_ARTIFACT_DIR` |
| `outbox/` | Files the child sent to the owner through the job outbox (see "Sending files to the owner" below) |
| `_webhook.json` | The triggering webhook's payload + a safe header subset (webhook-triggered runs only — see "Webhook-target jobs" below) |

`run_id` is a sortable timestamp (`YYYYmmddTHHMMSS`); collisions within the same second append `-2`, `-3`, … The executor exports the absolute artifact-directory path as `JOB_ARTIFACT_DIR`; a script copies or writes any CSV, JSON report, image, or other result it wants preserved there. The run detail API lists immediate files as `{name, size, mtime}`, and the guarded download route resolves the requested filename before serving it. Parent traversal and nested paths return HTTP 400.

History is pruned to the most recent **20 runs per job** by the executor at the end of each run; artifacts follow the run directory, so there is no separate artifact-retention policy. A `run.json` carrying `pinned: true` is excluded from that quota and its run is kept. Nothing sets the flag: it is honoured only on records that already hold it.

### Sending files to the owner — the job outbox

A Job has no hosted session, so it cannot use a session's outbox. Instead the executor gives the child its own run's identity: `APP_LAUNCHER_JOB_ID` and `APP_LAUNCHER_JOB_RUN_ID`, next to `JOB_ARTIFACT_DIR`. It also removes `APP_LAUNCHER_SESSION_ID` and `APP_LAUNCHER_AGENT` from the inherited environment, even when the job's env overlay sets them. Those name a launcher-hosted session, and a Job that inherited them from the webapp would drop its files into an unrelated session's chat.

```bash
curl -k -X POST "https://127.0.0.1:8445/api/jobs/$APP_LAUNCHER_JOB_ID/runs/$APP_LAUNCHER_JOB_RUN_ID/outbox"   -H 'Content-Type: application/json' -d '{"path": "shot.png", "caption": "Mac screen"}'
```

The file goes through the session outbox's own guards, caps and refusals (*Files an agent sends to Chat* in [interactive-terminal.md](../sessions/interactive-terminal.md)), and is copied into the run's `outbox/` folder, so it is pruned with the run. It may come from the run's `JOB_ARTIFACT_DIR` (a relative path is taken against it) or an `outbox_scratch_roots` folder (default `%TEMP%\claude`). The POST is loopback-only, and only a run whose status is still `running` takes a file. Each refusal has its own reason: `loopback_only` 403, `bad_request` 400, `job_not_found` 404, `run_not_found` 404, `run_not_running` 409, then the shared `out_of_root` 403, `not_found` 404, `not_a_file` 422, `too_large` 413, `type_not_allowed` / `content_mismatch` 415.

The owner sees the files on the Jobs tab, with no push: the selected run's panel shows *N sent files* under its output. **Show** loads them as the Chat's file cards (inline image, PDF, text, sandboxed HTML, archive download). The run detail carries only the count (`sent_files`). The list and the bytes are Tailscale + passkey, like a session's sent files, so they load on that tap and never from the panel's poll.

`status` transitions: `pending` (webapp pre-create) → `running` (executor takes over) → `success` | `failed`; the full set and its rules are in [job-run-state.md](job-run-state.md). The runs list remains on the Jobs tab's lightweight 4 s refresh. Selecting a live run opens `/api/jobs/<id>/runs/<rid>/stream`: the server sends one current-tail snapshot, incremental output chunks, then a final status frame and closes. Finalized output is fetched once over JSON and never streamed.

### `run.json` schema

| Field | Type | Written by | Purpose |
| --- | --- | --- | --- |
| `run_id` | str | webapp + executor | Sortable timestamp; matches the dir name |
| `job_id` | str | both | FK to `config/jobs.json` |
| `name` | str | both | Job name at the time of the run (denormalised on purpose — survives renames) |
| `trigger` | `"manual"` \| `"scheduled"` \| `"webhook"` \| `"chain:<upstream_id>"` | both | Where the run was fired from |
| `trigger_source` | `"api"` \| `"schtasks"` \| `"webhook:<provider>"` | webapp / executor | Provenance: `"api"` on every `POST /run` fire, `"schtasks"` on a Task Scheduler fire, `"webhook:github"`-style on a webhook fire. Absent on records written before the field existed and on direct CLI fires |
| `trigger_ip` | str | webapp | API fires only — `request.client.host` of the caller |
| `trigger_ua` | str | webapp | API fires only — the caller's `User-Agent` |
| `trigger_token_id` / `trigger_token_label` | str | webapp | API fires authenticated by a minted scoped token (see "Scoped API tokens") — the token's id + label, never the secret. Absent for the legacy `auth_token` and loopback callers |
| `script_path` | str | both | Resolved at spawn time |
| `args` | str | both | Whitespace-split into argv |
| `params` | object | webapp + executor | Typed-parameter payload; only written when non-empty |
| `started_at` | ISO 8601 | both | `pending` write or `running` re-write |
| `status` | one of the states in [job-run-state.md](job-run-state.md) | both | Final value lands at executor exit |
| `finished_at` | ISO 8601 | executor | Only on final write |
| `exit_code` | int | executor | `-9` is reserved for `/kill` (`SIGKILL` analogue). Also the input to the derived `outcome` below — see "Terminal outcomes" |
| `pid` | int | executor | The child PID, persisted at spawn so the kill endpoint works even if the executor itself crashes between spawn and `wait()` |
| `pid_create_time` | float (epoch) | executor | Captured immediately after spawn — lets the reap check (below) tell "still this process" apart from a since-recycled pid; absent on records written before the field existed |
| `duration_seconds` | float | executor | Wall-clock seconds the child ran for; rounded to 3 d.p. |
| `peak_rss_bytes` | int | executor | Peak resident-set size summed across the process tree (parent + recursive children) — sampled at ~1 Hz |
| `cpu_seconds` | float | executor | Accumulated user + system CPU across the tree — sum of per-PID maxima |
| `killed` | bool | kill endpoint | `True` only when finalised via `/kill` |
| `reaped` | bool | reap check | `True` only when finalised automatically because the recorded pid was provably dead and the executor never finalised it — distinct from `killed`, which means a human tapped Kill |
| `end_time_unknown` | bool | reap check | `True` only on a `reaped` record whose real end time couldn't be established (no `output.log` evidence, or it predates `started_at`) — `finished_at`/`duration_seconds` are omitted entirely rather than guessed, which is also what keeps the run out of the P50/P95 pool |
| `watchdog` | bool | executor | `True` only when the executor's last-resort watchdog tore the run down — distinct again from `killed` (a human) and `reaped` (nobody; the executor had already died) |
| `watchdog_reason` | `"no_output"` \| `"max_runtime"` | executor | Which signal breached. Only written alongside `watchdog: true` |
| `note` | str | executor | Human one-liner for a non-obvious finalisation — `"cooldown"` on a skipped fire, an invocation error, or `"watchdog: no output for 68min"` |
| `pinned` | bool | — | Keep-forever flag on older records; nothing writes it, retention honours it |

Plain files remain the canonical store — same pattern as session transcripts and audit logs. A future LLM/human can `cat` a run record without any tooling. `webapp/jobs/_index.sqlite` is only a derived mirror: `runs` stores queryable metadata and `output_fts` maps FTS5 rowids to run rowids for cross-run grep. `src/jobs/history/index.py` rebuilds it from every `run.json` / `output.log` pair when the file is missing, corrupt, or carries an older `PRAGMA user_version`; deleting it and reloading the Jobs tab is the supported repair path. Canonical writes update the mirror after the atomic JSON swap, and finalization captures the completed output plus artifact presence.

## Authoring safety — pre-flight on save

Adding a job used to be a leap of faith: the first scheduled fire was when you found out the path was wrong or the venv didn't walk up. `src/jobs/registry/preflight.py::preflight(job)` front-loads those checks at save time so the dialog can surface problems *before* the schedule starts ticking. It is a **pure function** (no subprocess, no globals) — both so it is trivially unit-testable and so a request handler never shells out to `schtasks.exe`.

Two severities:

- **error** — the job cannot run as configured; the save is **blocked** with HTTP 400.
- **warning** — the job will run, but probably not the way the author expects; it **saves once acknowledged**.

Checks performed:

1. **`script_path` exists** → *error* if the file is missing (the single most common authoring mistake).
2. **`.py` venv walk-up** → *warning* when no ancestor `.venv\Scripts\python.exe` is found; the executor will fall back to `sys.executable`. Mirrors the executor's own `resolve_venv_python` (now living in `src/jobs/__init__.py`) so the check matches runtime behaviour exactly.
3. **`.bat` embedded `.venv` reference** → *warning* when the wrapper names a `.venv` interpreter / `activate` path that doesn't resolve (best-effort text scan).

**Not a check** — `args` splitting: the executor uses plain `str.split()` (whitespace only, no shell quoting), so any non-empty string splits cleanly under that contract; there is nothing to validate at save time. Jobs that need arguments containing spaces should embed them in the `.bat` / `.py` wrapper instead — see the `build_invocation` docstring in `app/cli/commands/run_job_cmd.py`.

### Two-phase flow (errors block, warnings confirm)

`POST /api/jobs` and `PUT /api/jobs/<id>` both run pre-flight on the effective job:

- **Error present** → `400 {"detail": {"reason": "preflight", "problems": [...]}}`. Nothing is persisted.
- **Warnings only, not acknowledged** → `200 {"saved": false, "warnings": [...]}`. Nothing is persisted; the dialog stays open showing the warnings with a **Save anyway** button.
- **Warnings acknowledged** (`"acknowledge_warnings": true` in the body) **or no problems** → the row is saved and the response is `{"job": ..., "saved": true, "warnings": [...]}` (the warnings are echoed back so the UI can still note them).

Each `Problem` is `{level, field, message}` — `field` (currently always `script_path`) lets the dialog place the message next to the offending input.

**Deferred** (not implemented): the schtasks `/TR` round-trip check and the schtasks id-collision query. Both would require shelling out to `schtasks.exe` from the request path; the `/TR` string carries only launcher-internal paths (never user input), so the value is low and the cost — forcing schtasks mocking into every create test — is high.

## Dry-run

Once a job is saved, dry-run lets you verify it without committing to a full-effect fire. `POST /api/jobs/<id>/run` accepts an optional `dry_run` field with two modes:

- **`"check"`** (mode 2 — the kebab's **Dry-run check**): resolves the full invocation (`script_path` exists, venv walk-up, param composition) **without spawning the child**. Writes a synthetic record with `status: dry_run_success` (or `dry_run_failed` carrying the resolution error in `note`) and no `exit_code`. This is the "would this even start?" check; it deliberately bypasses the executor funnel because nothing is ever spawned.
- **`"execute"`** (mode 1 — the **Dry run** toggle in the run-now dialog): spawns the child through the real executor but with `JOB_DRY_RUN=1` in its environment. Scripts that opt in (`if os.environ.get("JOB_DRY_RUN"): …`) suppress their side effects. The run record is stamped `dry_run: true` so history shows the distinction.

Both modes **bypass cooldown and the mutex queue** — a dry run is an explicit verification action, so pressing 🧪 should never be answered with "cooled down" or "queued". Dry-run records (`dry_run_success` / `dry_run_failed`, and any record stamped `dry_run`) are **excluded from the cooldown anchor** so a verification never resets a job's cooldown window. The history list marks dry runs with a `🧪 dry` chip.

## Confirm-on-fire

A job can carry an optional `confirm: true` flag (the **⚠️ Require confirmation before running** checkbox in the editor). When set, a manual fire must be explicit:

- `POST /api/jobs/<id>/run` returns `403 {"detail": "confirmation required"}` unless the request carries `?confirmed=1`. This keeps the gate honest against a direct curl or a stray Stream Deck press — a Stream Deck button targeting a `confirm` job has to bake `?confirmed=1` in deliberately.
- The UI's run-now path (Run now in the kebab or the job sheet, and the run-now dialog's Run button) asks through the vendored confirm sheet and then sends `?confirmed=1`.
- A dry-run **`"check"`** is **exempt** (it has no side effects); a dry-run **`"execute"`** is **not** (it spawns the child), so it is gated like any other real fire.

The flag round-trips through `POST` / `PUT` and is omitted from the stored row when false (like the other optional fields).

## Rerun-safe jobs

A job can carry `rerun_safe: true`, the owner's statement that the fleet chief may re-run it once, unattended, after it files and lands a fix for a failed run. It defaults to `false`, which is the safe state: the chief's `heal rerun` refuses every job that does not carry a literal `true`.

- **Owner-set, agent-read.** No agent-facing endpoint sets it. The owner sets it through `PUT /api/jobs/<id>` or in `config/jobs.json`; the code only reads it. The committed `config/jobs.sample.json` shows it on one idempotent job (`grokbot-ensure`) and leaves it off everywhere else.
- **Strict boolean.** Only a real JSON `true`/`false` is accepted. `"true"`, `1` or any other type is a validation error (`400` on `POST`/`PUT`, a load error in the file), never coerced.
- **Never with `confirm` or `elevated`.** A job that needs a confirm tap, or that cannot be run manually at all, is not safe to re-run unattended, so the combination is refused at load and on save. A `PUT` is checked against the job's effective post-edit state, so turning `confirm` on for a `rerun_safe` job is refused too.
- **Always on the wire.** `GET /api/jobs` carries `rerun_safe` on every row, `false` included; the stored row omits it when false, like the other optional flags.

## API surface

| Route | Auth | Purpose |
| --- | --- | --- |
| `GET /api/jobs` | bearer-token | List jobs, decorated with `schedule_chip`, `target_kind`, `next_run`, `next_run_epoch` / `next_run_iso` (computed), `last_run`, `running`, `run_count` |
| `GET /api/jobs/agenda?days=7` | bearer-token | Upcoming fires over the next `days` (1..14), grouped client-side: `{occurrences, frequent, days, generated_epoch}` |
| `GET /api/jobs/running` | bearer-token | Running Jobs' root processes, for local-llm-hub to attribute CPU by process tree: `{jobs: [{job_id, run_id, pid, pid_create_time}], unconfirmed}`. A finished run or a reused pid is left out; `unconfirmed` counts running runs whose process could not be checked |
| `POST /api/jobs` | bearer-token | Create — body `{name, script_path, args?, schedule?}` |
| `PUT /api/jobs/<id>` | bearer-token | Edit (re-syncs schtasks) |
| `DELETE /api/jobs/<id>` | bearer-token | Remove + delete schtasks entries |
| `POST /api/jobs/<id>/run` | bearer-token | Trigger now (returns `run_id`, spawns executor detached) |
| `POST /api/jobs/<id>/hook` | **provider signature only — never the bearer** | Trigger from an external service; see "Webhook-target jobs" below |
| `GET /api/jobs/<id>/runs` | bearer-token | Newest-first run history |
| `GET /api/jobs/runs/search?q=<text>&job=<id?>&status=<s?>&since=<iso?>` | bearer-token | FTS5 cross-run output search, newest first, with a concise snippet |
| `GET /api/jobs/<id>/runs/<run_id>` | bearer-token | One run's metadata + output tail (last 64 KB) + artifact list + `webhook_payload` + `sent_files` count |
| `GET /api/jobs/<id>/runs/<run_id>/artifacts/<filename>` | bearer-token | Download one strictly path-jailed artifact |
| `POST /api/jobs/<id>/runs/<run_id>/outbox` | **loopback only** | A running Job sends `{path, caption?}` to the owner; see "Sending files to the owner" |
| `GET /api/jobs/<id>/runs/<run_id>/outbox[/<entry_id>]` | Tailscale + passkey | A run's sent files, and one file's bytes |
| `WS /api/jobs/<id>/runs/<run_id>/stream` | bearer-token | Live-only snapshot → delta chunks → final status; the WS URL carries a single-use ticket from `POST /api/auth/ticket`, never the token |
| `POST /api/jobs/<id>/runs/<run_id>/kill` | bearer-token | Terminate a stuck run's process tree, finalise `run.json` (`status: failed`, `exit_code: -9`, `killed: true`) |

## Operational signal

The row is the shared action-row: a job avatar wearing the green alive badge while it runs (its glyph names the job's `target_kind`; an unknown kind keeps the generic pulse), the name, one meta line ("in 5m · Every 15 min", "running now · Daily 03:00", "Was daily 07:00" when paused), **chips for exceptions only**, the seven-dot sparkline as the trailing value (a healthy run's dot is muted and a run with no outcome is a short dash, so a failure is the only colour in the strip; each dot's tooltip still names its outcome), and one kebab (Run now, Pause/Resume, Dry-run check, Edit, Remove). Tapping the row opens the **job sheet** (on the wide desktop layout, the detail pane beside the list), which holds the details, the runs and the output. The signals, recomputed on every `/api/jobs` poll:

- **Sparkline** — seven dots over the last 7 runs, oldest-left. Green = success, red = failed, amber = not confirmed, a hollow ring = deferred, grey = unknown. A run in progress is the accent, never amber: the avatar's alive badge says the job runs.
- **Chips** — **failed** (danger) for a failed last run, **script missing** (danger) for a non-paused job whose script path no longer exists, **stuck** and **not confirmed** and **not firing** (attention), **paused** (neutral). A healthy job has none. The page header shows "N failing" (a failed last run, or stuck) and "N not firing" in their tones, else "N jobs"; a tap opens the lone job's sheet, or narrows the list to them until **Show all** or none is left.
- **Duration** — `p50 4.2s · p95 11s` over completed runs of this job, in the sheet's details. Hidden when there are no completed runs yet.
- **Success rate / 30 d** — in the sheet's details when there has been at least one completed run in the last 30 days (`72% over 30 days`).
- **Stuck** — the latest run is in `running` status and has been running for more than `max(p95 × 3, 300 s)`. The chip is *surface only* — auto-kill is intentionally out of scope; a human still chooses to act, with the sheet's **Kill stuck run**.
- **Not firing** — the schedule isn't producing runs at all: a missing/disabled Task Scheduler entry, or an elapsed slot with no run record. See [Missed-fire coverage](#missed-fire-coverage); the chip renders only for a confirmed `problem`, never for `unknown`.
- **Alerts** — a job flagged `alert_on_failure` shows an **Alerts** line in its sheet (the row has no bell).
- **CPU / peak RSS** — surfaced on the selected run's output label inside the job sheet (`Output · <rid> · success · 47 s CPU · peak 1.3 GB`).
- **Tap-to-copy log** — tapping the selected run's output pane copies the whole log to the clipboard (toast `📋 Copied log`), so an error trace is one tap away from pasting into a report / chat. A manual text selection inside the pane is left alone (auto-copy is suppressed while a selection exists), and the empty placeholder is a no-op.

## List order + countdown

As the registry grows, the question that matters at a glance is *"what fires next?"* — which name order can't answer (it interleaves cadences). So:

- **Computed next-fire timestamp.** `src.jobs.schedule.next_fire(schedule, *, now)` derives the next wall-clock fire purely from the bounded schedule shape — `daily_times` picks the earliest upcoming slot, `weekly` rolls to the next matching weekday, `monthly` to the next month's first matching weekday, `once` returns its instant only if still future, and `none` (which includes a *paused* job, whose active schedule is parked as `none`) returns `None`. It is exposed as `next_run_epoch` (int seconds) + `next_run_iso` on `/api/jobs`. This is deliberately **separate from** the schtasks `next_run` string, which is a locale-formatted, lexically-sorted best-effort value — fine to display, useless to sort by.
- **Default Next-run order.** The client (`app/webapp/static/jobs/jobs.js` `sortedJobs`) sorts ascending by `next_run_epoch`; jobs with no next fire (manual-only / paused) sink to the bottom, tie-broken by name. The sliders button at the search field's trailing edge (`#jobsFilters`) opens the same Sort and filter sheet as Conversations (`#jobsSortSheet`: Next run / A–Z range tabs, Clear and Done) and switches to classic A–Z; the choice persists in `localStorage` (`launcher.jobsSort`, default `next`).
- **Countdown.** Each scheduled row's meta line starts with a relative `in 3h` (`due` once the slot has passed), before its cadence, recomputed on every poll. A job with no next fire shows its cadence alone, or "Manual only".

## Schedule agenda

The **Next up** card is the tab's first card: the next three distinct jobs as rows, without a tap. On the wide desktop layout the same week fills the detail pane while no job is open, headed **This week**. Its header opens the whole week in a **Schedule** sheet. Together they answer *"what's planned over the next few days?"* without a desktop-style 2D calendar grid — the deliberate mobile-native substitute is a **day-grouped agenda list**.

- **Occurrence expansion.** `src.jobs.upcoming_fires(schedule, *, start, end, cap=200)` enumerates every fire in a window by walking `next_fire` forward (each call returns a fire strictly after the cursor), so it reuses `next_fire`'s cadence logic rather than re-deriving cadence math. Dense `minutes` / `hourly` cadences (`FREQUENT_SCHEDULE_TYPES`) are **not** enumerated — they'd flood the window — and return `[]` here.
- **Endpoint.** `GET /api/jobs/agenda?days=7` (clamp 1..14) expands each non-paused job into `{occurrences, frequent, days, generated_epoch}`: `occurrences` is a flat, time-sorted list of `{job_id, name, fire_epoch, fire_iso, cadence}`; `frequent` summarises the minutes/hourly jobs as one `{job_id, name, cadence}` row each. No schtasks, no per-job decoration.
- **Card and sheet.** `app/webapp/static/jobs/jobs-agenda.js` fetches the agenda once per visit to the Jobs tab and again when the app returns to the foreground on it (the 4s jobs poll never does). Next up shows the first fire of each of the next three distinct jobs in `occurrences`, each row the time as its leading value, the name, and one line "tomorrow · Daily 03:00" that ellipsizes rather than wrapping (so the card is as tall as its placeholder rows were). Those three dash rows are static markup in `views/jobs-pane.html`, not script: the Jobs view is imported on the tab's first open, after the card is on screen, so the card holds its full height from the first paint and only ever shrinks (fewer than three jobs, or none); the cadence names every later fire, so a job's repeats the same day are not a row or a phrase of their own. The sheet and the payload are unchanged by it. The sheet groups every occurrence by calendar day under `Today` / `Tomorrow` / `Wed 18 Jun` overline headers, each row `HH:MM · name · cadence`. Frequent jobs render as a muted footer; an empty window shows "No scheduled runs in the next 7 days." as the canonical empty state, with an **Add job** button that opens the same Add job dialog as the Jobs card's +. Tapping a fire opens that job's sheet (the agenda is a read-only lens, not a second control surface).

### `run_stats` shape

`src/jobs/__init__.py::run_stats(job_id)` is the single helper feeding all of the above:

```python
{
  "p50": 4.2,                            # seconds, completed runs only
  "p95": 11.7,
  "success_rate_30d": 0.72,              # None when zero *known* outcomes in 30 d
  "unconfirmed_30d": 2,                  # excluded from the ratio above
  "completed_count": 18,
  "last7": [{"status": "success", "outcome": "success", "run_id": "20260524T080000"}, ...]
}
```

Process-local 30 s TTL cache per job id; invalidated explicitly when a run finalises (`invalidate_stats_cache(job_id)`).

## Terminal outcomes — `outcome` vs `status`

`status` on disk is binary: `success` for exit 0, `failed` for everything else. That was right while a job's child was an ordinary script, where a non-zero exit means "this broke". It stopped being right once most jobs became scheduled Claude runs driven by fleet-config's `skills/_lib/scheduled_runner.py`, which spends a block of exit codes distinguishing *why* a run did not report success — and four of those codes do not mean failure at all. They mean **the adapter could not establish whether the run delivered**, which is a different fact, and folding it into `failed` produced exactly the failure this repo has been fixing all week in its other direction: an unknown rendered as a definite state. Four healthy weekly jobs showed red for it (each had committed, pushed and posted to Telegram), and the genuinely failed ones beside them stopped being distinguishable from the noise.

So `src/jobs/run/outcome.py` classifies the exit code into a third state, and `jobs_history.read_run()` decorates **every** run record it reads with two derived keys:

| Key | Meaning |
| --- | --- |
| `outcome` | `status` widened with `"unconfirmed"` and `"deferred"`. Equal to `status` for every record except a `failed` one whose exit code says delivery was never established, or one whose job declares its code (see "Job-declared exit codes" below) |
| `outcome_reason` | The exit code's own one-line meaning, or `null` for a code the adapter does not define (a child's own bare `1`) |

Derived on read, never persisted: the records already on disk re-render correctly with no migration, and `status` keeps meaning exactly what it always meant for any consumer that has not been taught the new word.

| Code | Outcome | Meaning |
| --- | --- | --- |
| `0` | success | Completed |
| `114` | **unconfirmed** | Cancellation not confirmed — owned descendants could not be verified |
| `115` / `116` / `117` | failed | Required tools / model / auth unavailable |
| `118` | **unconfirmed** | Work still unfinished when the provider exited — open tools/children or owned descendants still running; the log's verdict line names which |
| `119` | failed | Transient upstream API error (5xx) — an API-side fault, not the job's |
| `120` | failed | The run invoked no tools at all — the skill never started |
| `121` | **unconfirmed** | The delivery check could not confirm the run delivered anything |
| `122` | **unconfirmed** | The completion stream was truncated — the run was cut off mid-flight |
| `123` | failed | The run reported it delivered no work — its final report names the failed delivery assertion |
| `124` | failed | Stalled — no stream activity before the watchdog killed it |
| `125` | failed | Background tasks killed after timeout |
| `127` | failed | The agent failed to start |
| `130` | failed | Cancelled — the owned process tree was stopped |

**The table applies only to Jobs that run the adapter.** `src/jobs/run/adapter_job.py` decides that from the Job's command, args or inline body naming `claude_progress.py` or `scheduled_runner.py`, or a line of its script doing so, so a `run-*.bat` wrapper counts. A whole-line comment in the script (`REM` or `::` in batch, `#` elsewhere) does not count, so a wrapper may say it does not use the adapter; the log records which line matched. Any other Job's non-zero exit reads `failed` with no reason, because a plain script's exit `2` is its own (the log has the cause). A wrapper that cannot be read is treated as not the adapter.

A run **this launcher** killed, reaped or watchdogged (`killed` / `reaped` / `watchdog` on the record) is always `failed`, whatever code the torn-down tree reported on its way out: we know what happened to it, and it is not "unconfirmed".

**Where it shows.** The job row's sparkline dot uses the `--attention` accent rather than `--danger`, the row carries a **not confirmed** chip in attention rather than **failed** in danger, and the sheet's last run reads `not confirmed`; the run-history list uses a `?` glyph (`circle-help`) against `✓` and `✗`; the Board's Other column renders an `unconfirmed` card instead of a `failed` one; `success_rate_30d` excludes unconfirmed runs from the ratio entirely rather than counting them either way, reporting them as `unconfirmed_30d`; and `consecutive_failed_runs` breaks on one, so an unverified run cannot extend a failure streak. The `outcome_reason` rides as the dot's tooltip, so `124` reads "stalled" on the card instead of costing a log dive.

### Job-declared exit codes — `deferred`

The table above is global, and it belongs to the adapter. A job's own child can also have a non-zero code that is not a failure. Life OS's nightly email sweep exits `3` when it has mail to sweep but runs in session 0, because starting Outlook there would strand a hidden `OUTLOOK.EXE`. That deferral is by design, and it drew a red dot and an alert every night. A job declares what its own codes mean in its `config/jobs.json` entry:

```json
"exit_outcomes": { "3": "deferred" }
```

The only declarable outcome is `deferred`. Exit `0` cannot be declared, and a malformed declaration makes the row fail to load like any other invalid field. The declaration is **per job**, never global, because reading "3 = deferred" into every job would soften other jobs' plain failures. It is resolved at read time by `jobs_config.exit_outcomes_for()`, which re-parses the registry only when the file's stat changes. So runs already on disk re-render once the declaration lands, and `status` on disk stays `failed`. It overrides the adapter table for that job's declared codes only. A run the launcher killed, reaped or watchdogged is still `failed`.

A `deferred` run is neither success nor failure:

- **Card:** a muted hollow ring on the sparkline, so it cannot be mistaken for the muted dot of a healthy run or the short dash of a run with no outcome. It raises no chip. The run history shows a muted clock glyph, and the sheet's last run reads `deferred`.
- **Alerts:** none on either channel. Other codes from the same job (`1`, `2`) still alert as `failed`.
- **Stats:** left out of `success_rate_30d`, of the durations behind p50/p95 (a seconds-long deferral would drag down the stuck and watchdog thresholds), and of `completed_count`. It breaks a failure streak rather than extending it.
- **Board:** no attention card, because a designed deferral needs nobody.
- **Chaining:** unaffected. `on_success` / `on_failure` still key on the persisted `status`.

**The exit-code table is a reader's copy.** Those constants are *authored* in another repo, and app-launcher must not depend on fleet-config being installed, so there is no importable single source across the two. Instead `tests/unit/jobs/test_jobs_outcome.py::test_exit_code_table_matches_scheduled_runner` parses `scheduled_runner.py` whenever the sibling checkout is present and fails if it defines a code this repo cannot name — without it, a seventh detector added upstream would land here as a silent generic `failed` and nobody would notice until a card lied again. A second test, `test_exit_code_outcomes_match_scheduled_runner_verdicts`, pins each row's *outcome* too: it reads the `❓`/`❌` glyph `ProgressFormatter.finish` prints for every code-keyed verdict rung, so a row whose class drifts from the adapter's own verdict fails (as when 118 sat here as `failed` under 123's wording while the adapter printed `❓ not confirmed`). Rungs keyed on a formatter flag rather than the code are classified by constant name in the test. Both skip where the checkout is absent (CI, a fresh clone).

### Stuck-run kill

```
POST /api/jobs/<id>/runs/<rid>/kill
```

- 404 when job or run is unknown.
- 409 when the run's status is not `running` or `pending`.
- Loads the persisted `pid` from `run.json` and uses `psutil` to:
  1. `terminate()` the parent + every recursive child,
  2. `wait_procs` with a 5 s grace,
  3. `kill()` whatever survived.
- Finalises `run.json` to `status: failed`, `exit_code: -9`, `killed: true`, `finished_at: now`, with `duration_seconds` derived from `started_at`.

If the executor has already exited (orphan pid), the route still finalises the record — the UI is the authoritative "is this run done?" surface, and a stale `running` row that nothing is actually executing is the bug the kill button fixes.

### Executor watchdog — the running-forever backstop

The kill button above is manual, and the reap below only fires on a *provably dead* pid. Neither covers a job wedged on the visible-job tee's console-backpressure deadlock (see "The console half is best-effort and lossy" above): that run sits `running` in the Jobs UI indefinitely until someone notices and taps Kill, and an inner safety net several layers downstream inside the orchestrator a job spawns (e.g. a stall watchdog that logs "killing the stalled run" before calling the kill) can itself deadlock if that log emit blocks on the same jammed pipe chain.

The lesson generalises: **every inner safety layer shares fate with the thing it guards.** The executor is the one layer whose health depends on nothing the child does — it needs only to keep a thread ticking and be able to call `kill_process_tree` — so that is where the backstop belongs, and it assumes nothing about *why* a run is stuck.

`app/cli/commands/run_job_supervision.py::RunWatchdog` is a daemon thread started alongside the resource sampler in `_spawn_and_wait`, watching two signals:

- **No output growth** — `output.log` hasn't gained a byte for longer than `no_output_seconds`. Size, not mtime: Windows doesn't refresh a file's directory-entry timestamp while a handle is open, so mtime reads as frozen for a perfectly healthy run. A `stat` that fails is treated as *unknown* and skips the tick — never as "no growth".
- **Total runtime** — wall-clock since spawn exceeds `max_runtime_seconds`.

Either breach calls `src.diagnostics.kill_process_tree` on the child's whole tree. That also unwedges the main thread for free: the child's pipe closes, the tee loop hits EOF, `proc.wait()` returns, and the executor's ordinary finalisation runs — so the watchdog never finalises a run itself, it only records *why* it fired.

**Per-job configuration.** Both `max_runtime_seconds` and `no_output_seconds` are optional `Job` fields (`config/jobs.json`, settable through `POST`/`PUT /api/jobs`), and both are **tri-state**: absent means "use the default", a positive int is that many seconds, and an explicit `0` **disables that signal** for the job. Zero is deliberately *not* folded into "unset" the way `cooldown_seconds` folds it — for a watchdog, "off" and "use the default" are opposite instructions.

**Defaults.**

- `no_output_seconds` → 1 hour (`_WATCHDOG_DEFAULT_NO_OUTPUT_SECONDS`). Generous on purpose: a job that prints nothing until it finishes is common and must not be killed for being quiet.
- `max_runtime_seconds` → `src.jobs.history.stats.derived_runtime_ceiling_seconds(job_id)`, the same `max(p95 × 3, 300 s)` heuristic behind the ⚠️ stuck badge (`stuck_threshold_seconds`, now the single definition both read). **But only once the job has at least `WATCHDOG_MIN_COMPLETED_RUNS` (5) completed runs on record** — below that it returns `None` and the run gets *no* runtime ceiling. A false ⚠️ costs a glance; a false auto-kill of a healthy first-ever run is not recoverable, so thin history is reported as unknown rather than collapsed onto the 300 s floor. Give such a job a ceiling by setting `max_runtime_seconds` explicitly.

**Discipline inside the thread.** Both ceilings are resolved on the *main* thread before it starts (`run_job_supervision.resolve_watchdog_limits`), so the loop itself touches nothing but `Path.stat`, `Popen.poll`, and a bounded `Event.wait` — no config load, no run-history read, no notifier. It does not log inline either: the root logger writes to `stderr`, which for a `visible` job is the same console a wedge may already have jammed, so the kill happens **first** and the breadcrumb goes out afterwards on a throwaway daemon thread (`_log_off_thread`). That ordering applies the lesson of that deadlock directly. A child that exited on its own a moment before a breach is caught by a `poll()` check and is never reported as watchdog-killed.

**Early warning.** A run still alive after more than half of its `no_output_seconds` without output raises one `job-silent` chief event (see [Chief mailbox event](#chief-mailbox-event)) before the kill. The warning is handed to its own daemon thread, because it reads the live config and asks the session-host for a chief, which the loop never does; output resuming afterwards does not raise a second one, a run that resumes or ends first raises none, and a job with `no_output_seconds: 0` has no bound and so no warning. The kill and its `job-failed` event are unchanged.

**Finalisation.** `status: "failed"`, plus `watchdog: true`, `watchdog_reason`, and a human `note` — its own state, not folded into a normal failure or a manual kill. The Jobs UI run row renders one "who ended this" chip: ⏳ `watchdog <reason>`, 🛑 `killed` for the manual path, or `reaped` (plus `(end time unknown)` when applicable — see [Stranded-run reap](#stranded-run-reap) below) for the launcher-discovered-it-dead path (`endedChip` in `app/webapp/static/jobs/run-row.js`); a run that ended by itself gets no chip. A watchdog kill is otherwise an ordinary failed run — it feeds the `on_failure` chain, the failure-streak gate, and the notification config exactly like any other failure. There is no auto-retry.

### Stranded-run reap

If the **executor itself** dies before it reaches its own finalise (interrupt, reboot, OOM, a parent shell killing its process tree) — not just the child it's tracking — nothing ever writes a terminal status, and the record stays `running` forever even after the recorded pid is long gone. `src/jobs/run/reap.py` automates the same reconciliation the kill route already does by hand for that exact case:

- **Where it runs.** Opportunistically on read, not a background sweep — every `GET /api/jobs` poll (`app/webapp/routers/jobs/jobs.py::_decorate_job`) and every `Board` "stuck" sweep (`src.board.jobs_attention`) call `reap_stranded_runs(job)` before deciding what to show. `src.jobs.run.queue.mutex_collision` calls the drain-less `finalize_dead_runs(job)` for the same reason mid-admission-check (draining there could spawn a queued sibling before the rest of that same collision sweep re-checks it).
- **What counts as "provably dead".** Only a recorded `pid` that `psutil` confirms is gone (or has been recycled by Windows — a `pid_create_time` persisted alongside `pid` at spawn, and compared against the live process's actual `create_time()` within 1 s, rules out reuse). No `pid` yet, or a pid that's alive and unverifiable against a create-time hint, is left alone — a genuinely long-running job is never reconciled out from under itself.
- **A dead child is not a dead run.** A short job's child exits before the executor has written its exit code, so a dead `pid` alone can describe a run that is about to finalise. The executor stamps `executor_pid` and `executor_create_time` (its own OS create time, same reuse guard as `pid_create_time`) when it flips the run to `running`; while that executor is alive the reap is deferred, with an info log line `reap deferred`, and the executor finalises the run. A reap needs the child **and** the executor dead. Records without `executor_pid` (written before it existed) keep the child-only rule. The write also re-checks the record under the run lock, so an exit code that lands after the check still wins.
- **What gets swept.** Every non-terminal record in the job's history, not just the latest — an older `running` record superseded by a newer run is invisible to every behavioural consumer (mutex/streak/run-button all read only the latest), but still a lie if a user opens that specific historical run's detail view.
- **What a reap does.** Writes `status: "failed"` plus `reaped: true` — distinct from `killed: true`, since this was never killed, just lost track of — invalidates the stats cache, drains the job's mutex group once if anything was reaped, fires the `on_failure` chain if the run never started, and fires the same failure alert (Pushover / per-job Telegram) a live-detected failure would (a reap can be discovered hours after the fact, so without the alert nobody would be told about it at all).
- **`finished_at`/`duration_seconds` — real evidence, never the discovery moment.** A dead executor's death is discovered lazily — the launcher only polls `/api/jobs` when someone has the tab open, so a stranded run can sit `running` for hours before anything notices. Stamping `finished_at` as "now" at that point folded the entire discovery gap into `duration_seconds`, poisoning the job's P50/P95 with a phantom multi-hour run. Instead the reap prefers `output.log`'s last-write mtime as real end-time evidence (rejected if it predates `started_at` — a stale leftover log proves nothing); when no usable evidence exists, `finished_at`/`duration_seconds` are omitted entirely and `end_time_unknown: true` is written instead — its own explicit state, never a guess. `src/jobs/history/stats.py::_duration_for` already treats a record with neither `duration_seconds` nor a `finished_at` pair as unmeasured, so an unknown-end reap is excluded from the percentile pool with no separate filter needed.
- **What it doesn't replace.** The ⚠️ stuck marker (a live-but-slow run) is untouched — reap only fires on a confirmed-dead pid. Nor does it replace the [executor watchdog](#executor-watchdog--the-running-forever-backstop) above: reap handles "the executor is gone and the record lied", the watchdog handles "the executor is still here, still waiting, and the child will never finish".

### `next_run` cache

The original v1 issued one `schtasks /Query` per job per `/api/jobs` poll — N+1 fork+exec on Windows. The decoration layer now reads `next_run` out of a single process-local snapshot:

- One bulk `schtasks /Query /FO LIST /V` populates `{task_name: {next_run, enabled}}` for every entry under `\AppLauncher\` — `next_run` backs the countdown, `enabled` backs the [missed-fire coverage](#missed-fire-coverage) structural check, so both read one query.
- The snapshot is cached for **30 s** (`_NEXT_RUN_TTL_SECONDS` in `src/jobs/schedule/schtasks.py`).
- A *failed* query caches as `None`, distinct from `{}` ("the query worked and there are no `\AppLauncher\` tasks") — without that distinction one failed query would flag every scheduled job as missing its entry.
- `sync_schtasks` and `delete_schtasks` call `invalidate_next_run_cache()` at the end so user edits show up on the next poll without waiting out the TTL. That also drops the derived coverage scan, which reads this same snapshot.

Net effect: `GET /api/jobs` performs at most one `schtasks` invocation per cache window regardless of job count.

## Failure notifications

Set the Pushover keys in `config/webapp_config.json` and flip `notify_on_failure: true` — the executor will fire a single push per failed run (master switch defaults off, so the feature ships dormant).

```json
{
  "pushover_api_token": "<your app token>",
  "pushover_user_key":  "<your user key>",
  "notify_on_failure":     true,
  "notify_failure_streak": 3,
  "notify_failure_summary": false
}
```

| Key | Default | Effect |
| --- | --- | --- |
| `pushover_api_token` / `pushover_user_key` | `""` | Both must be set for any push to fire; otherwise the notifier short-circuits as a no-op |
| `notify_on_failure` | `false` | Master switch — even with creds present, nothing is sent until this flips on |
| `notify_failure_streak` | `0` | When > 0, also fires a separate "🔁 N consecutive failures" push when the streak ticks to exactly this count. Useful when individual-failure pushes are muted via Pushover quiet hours |
| `notify_failure_summary` | `false` | When `true`, pipe the last ~500 chars of `output.log` through the local LLM hub (the address `src/hub_endpoint.py` resolves, `claude-haiku-4-5`) and prepend the model's one-line root-cause summary to the push body. Hub down → silently falls back to raw tail |

**Not every `failed` run is announced as a failure**. Both channels classify the exit code through `src/jobs/run/outcome.py` first: a code meaning "delivery was never established" pushes as `❓ <job> — not confirmed` at `warning` severity (Pushover priority 0, so it does not bypass quiet hours) instead of `❌ <job> — failed` at `error`, and the footer carries the code's own meaning so `124` says "stalled" without a log dive. It still pushes — nobody established that the run delivered — but calling it a failure is what made these alerts stop being read. A `killed` / `reaped` / `watchdog` run is a failure regardless. The streak gate follows the same rule: an unconfirmed run **breaks** a failure streak rather than extending it.

The push body always includes: optional LLM summary, the raw output tail (last 500 chars), then a footer `— job=<id> run=<rid> exit=<code>`, with `(reaped — end time not confirmed)` and/or `(watchdog: <note>)` appended when applicable — see the Telegram body below, which shares the same qualifier logic. Pushover caps individual messages at ~1024 chars; longer bodies are truncated server-side, so the tail is what the executor budgets toward.

**A run that fails before it starts** (`src/jobs/run/pre_start.py`) alerts on the same channels. Its record carries `pre_start_failure`, one of `script-missing`, `env-missing` (an unresolvable `$secret:`), `bad-command` (an argv, env value or `--params` payload that cannot be used) or `spawn-error` (the process could not be created, or nothing ever picked the run up), and the footer reads `exit=- — did not start: <class>`. A broken Job fails at every fire, so it alerts **once per streak**: the runs since one last got as far as a child process. The separate `notify_failure_streak` push still fires at its count.

The notifier path is wrapped in a single `try`/`except` — credentials misconfigured, Pushover 5xx, hub unreachable: none of those can block the executor's normal exit. Errors land in the launcher log at `WARNING`.

### Chief mailbox event

A third channel in the same hook, independent of both pushes: a failed run (exit code, watchdog kill or reap) also leaves one `job-failed` event in the fleet chief's mailbox, which the doorbell then rings for. It is gated by `chief_job_failures` (default on, Settings > Chief > Job failures), the canonical instance and a live chief; a `not confirmed` run is published as `outcome: "not-confirmed"` and a designed deferral is not published. A run that failed before it started is published with a null `exit_code` and its class as the `outcome`, once per streak; a chief that was not running at the first failure hears of it at the next one. Each publish, and each skip with its reason, is one line in `webapp/chief-doorbell.log` ([run troubleshooting](run-troubleshooting.md)). Fields and the file contract: [`docs/setup/config.md`](../setup/config.md) and fleet-config `docs/chief-mailbox.md`. The same switch and gates also cover the early `job-silent` warning for a run that is still going (see "Early warning" under the executor watchdog).

### Per-job Telegram alerts

`notify_on_failure` above is global — every job, one shared Pushover channel. A job can additionally carry an `alert_on_failure: true` flag (the **🔔 Alert to Telegram if failed** toggle in the editor, sitting just above **Require confirmation before running**) that fires a Telegram message on *that job's* failed runs only, independent of the global switch — opt-in per job so a shared Telegram chat isn't spammed by every job's failures.

The channel is the fleet's vendored `src/notify/` Telegram primitive (byte-identical to `whatsapp-radar` and `home-automation`'s copies, sourced from `project-scaffolding`) — one Bot API `sendMessage` HTTPS POST via stdlib `urllib`. Set both credentials in `config/webapp_config.json`: <!-- term-app-exempt: the sister app this launcher works with -->

```json
{
  "telegram_bot_token": "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
  "telegram_chat_id":   "987654321"
}
```

| Key | Default | Effect |
| --- | --- | --- |
| `telegram_bot_token` / `telegram_chat_id` | `""` | Both must be set for any alert to fire; otherwise the notifier short-circuits as a no-op |
| `telegram_chat_log` | `""` | Optional log chat for routine summaries such as the zombie cleanup; unset falls back to `telegram_chat_id`. Failure alerts never use it |
| `Job.alert_on_failure` | `false` | Per-job opt-in — set from the editor's toggle, or `"alert_on_failure": true` in `config/jobs.json` |

The message is short and job-scoped: `❌ <job name> failed` as the title, `<timestamp> — run=<rid> exit=<code>` as the body — no LLM summary, no streak logic (those are Pushover-specific enrichments on the global channel). A watchdog-killed run appends `(watchdog: <note>)` — e.g. `exit=15 (watchdog: max runtime 33min exceeded)` — instead of leaving a bare, otherwise-unproducible exit code; a reaped run appends `(reaped — end time not confirmed)`, and the two compose if a future caller ever has both. A run neither the watchdog nor the reaper touched renders exactly as before. Same swallow-on-error contract as Pushover: a misconfigured token or a Telegram-side failure is logged at `WARNING` and never blocks the executor's normal exit. A job with the toggle on shows a 🔔 bell icon next to its name in the Jobs tab list.

## Missed-fire coverage

Failure alerting covers a run that **failed**; the ⚠️ stuck marker covers one that never **ended**. `src/jobs/schedule/coverage.py` covers the third case — a run that never **started**. A job whose Task Scheduler entry is missing, disabled, or was never created simply doesn't fire, and the absence is otherwise invisible: the row keeps showing its old stats and nothing alerts. This is not hypothetical — `config-map` and `sota-watch` shipped launchers plus "runs weekly unattended" docs with *no registered task at all* for weeks, found only by a manual coherence review.

Three checks, all answered from data the tab already reads or one cached query:

- **Structural** — every non-paused, scheduled job must have a matching, **enabled** `\AppLauncher\<id>` entry (every fan-out slot for `daily_times`). This is what catches a deleted entry immediately, without waiting for the missed slot itself. It reads the *same* 30 s cached bulk `schtasks /Query` the `next_run` column already pays for (see [`next_run` cache](#next_run-cache)) — one batched query per cycle, never an N+1 shell-out storm.
- **Target** — each entry's registered action must run what the app would register today (`src/jobs/schedule/task_targets.py`), compared file by file so another spelling of the same path (case, junction, mapped drive) matches. An action naming a file that does not exist is `target_missing`; any other difference is `target_stale`; both name the entry and what it runs. This is what catches a launcher or checkout move, `session_less` and `elevated` entries included, since the app never re-registers those. An action that cannot be read is `unknown`, never `ok`. Only the installed checkout may call a command stale: a worktree's own paths differ from every real entry, so there a difference is `unknown`. The check reports and never re-registers.
- **Behavioural** — the schedule is expanded across the last `COVERAGE_WINDOW_DAYS` (3) via `upcoming_fires`, and each elapsed slot is matched against the on-disk run records by their creation time (the `run_id` stamp, written at the fire), falling back to `started_at` for an id that is not a stamp. `started_at` alone is not the fire: a run that waits in its Exclusive group is restamped when it starts. `GET /api/jobs/<id>/runs` adds `wait_seconds` to a run whose start came more than the 15 min grace after its fire, and the job sheet's Recent runs row reads *waited 40m behind <job>*. A scheduled executor runs under `pythonw`, so the durable record of why a run was held is `mutex_group` and `mutex_blocked_by` in its `run.json`. A `minutes` / `hourly` job is instead `missed_fire` once no run was recorded for two intervals plus the 15 min grace and none is still in progress.

The never-flag rules are the load-bearing half — a coverage check that cries wolf gets muted, and then it protects nothing:

| Rule | Why |
| --- | --- |
| Paused jobs and `schedule: none` jobs report `exempt` | There is no schedule to miss |
| `minutes` / `hourly` are judged on silence, not slot by slot | Too dense to enumerate (same `FREQUENT_SCHEDULE_TYPES` the agenda summarises). One lost interval is routine after a reboot or a wake, so two must pass; with no run record at all the answer is `unknown` |
| A slot counts as missed only once it is 15 min past (`MISSED_FIRE_GRACE_SECONDS`) | Task Scheduler starts late; a machine waking from sleep starts very late |
| **Any** run record near the slot counts as a fire | Including `skipped` — a cooldown no-op *did* fire, it just declined to do work — and a manual run that happened to cover the slot |
| The window never reaches past `added_at`, nor past the oldest retained run when history is at its 20-run cap | A pruned record is not evidence of a missed fire |
| A failed `schtasks` query reports `unknown`, never "missing" | One bad query must not flag every job. An unestablished fact gets its own state and is never folded into the passing *or* the failing one |

**Surfaces.** `GET /api/jobs` decorates each row with a `coverage` object — `{state, detail, problems, missing_tasks, disabled_tasks, interactive_tasks, offset_pinned_tasks, missing_target_tasks, stale_target_tasks, missed_count, missed_fires}`, where `state` is `ok` / `problem` / `unknown` / `exempt`. Only `problem` renders: a red **⚠ not firing** pill on the row's chip line, titled with the detail.

**Alerting** reuses the exact channels the failure path uses — global Pushover gated by `notify_on_failure`, per-job Telegram gated by `Job.alert_on_failure` — because a coverage problem is a job problem, not a new notification surface. A background tick in the webapp's lifespan re-scans on an interval (the whole point being that it does *not* depend on the Jobs tab being open); it is skipped entirely on a disposable instance (the e2e / verify-before-ship autoboot webapp, identified by `LAUNCHER_SESSION_HOST_PORT`) so a throwaway instance never pushes a real alert. Pings are de-duplicated through `webapp/jobs/coverage-alerts.json`: a job re-alerts only when its problem *signature* changes or its class's repeat interval has passed, and a job whose coverage recovers is dropped from the state so its next break alerts immediately.

**Script missing.** Save-time pre-flight proves a script existed when the job was saved; a later move leaves the job pointing at nothing until its next run fails. `GET /api/jobs` therefore adds `script_missing` to each row (a `stat` of `script_path`, `true` only when the path is established absent; paused jobs, kinds with no script on disk and a path the filesystem cannot answer for read `false`), and the row shows a **script missing** chip, a state of its own and not a failed run. The same coverage tick also leaves one `job-failed` event with `outcome: "script-missing"` (`trigger: "check"`, `exit_code: null`, a `run_id` of `script-missing-<day>`) per job per calendar day in the chief's mailbox, under the same `chief_job_failures`, canonical-instance and live-chief gates; the day is recorded in `webapp/jobs/script-missing-seen.json` only once the event was written, so a chief that starts later in the day still hears of it. Nothing edits `jobs.json`.

**Each problem class is announced in its own words.** All four used to share one hardcoded title — "scheduled run never fired" — which reads as an observed failure and is only true of `missed_fire`; the other three are structural risks about whether the entry *could* fire. A `session_less` backup that had run on time for six straight days was announced daily as never having fired, which is exactly how a reader learns to dismiss the channel — and then the next *real* missed fire lands unread. The table lives in `src/jobs/schedule/coverage.py::PROBLEM_ANNOUNCEMENTS`, ordered most root-causal first:

| Class | Title | Severity | Re-ping |
| --- | --- | --- | --- |
| `task_missing` | 🕳️ *name* — Task Scheduler entry missing | `error` | 24 h |
| `task_disabled` | 🚫 *name* — Task Scheduler entry disabled | `error` | 24 h |
| `target_missing` | 🕳️ *name* — Task Scheduler target file missing | `error` | 24 h |
| `target_stale` | 🧭 *name* — Task Scheduler entry runs an outdated command | `warning` | 24 h |
| `offset_pinned_trigger` | 🕐 *name* — trigger pinned to a UTC offset (drifts at DST) | `warning` | 24 h |
| `missed_fire` | 🕳️ *name* — scheduled run never fired | `error` | 24 h |
| `principal_interactive` | 🔒 *name* — will not fire while logged out | `warning` | 7 d |

`offset_pinned_trigger` names a trigger whose `StartBoundary` carries a UTC offset (`…+01:00` or `…Z`, read from one `schtasks /Query /XML` of the `\AppLauncher\` folder, cached like the bulk query). Task Scheduler honours that instant, so the job keeps running but an hour off the wall clock after every daylight-saving change. While a job has a pinned entry its missed slots are not reported separately, because the drift explains all of them. An unreadable XML query yields `unknown` for a session-less job.

`principal_interactive` is the one conditional risk: the job *does* fire whenever the box is logged in, so it is a warning about a future logged-out box rather than an outage. It drops to `warning` (Pushover priority 0 — no quiet-hours bypass) and re-pings weekly rather than daily, because the remediation needs a human at an elevated shell. It is **never** silenced — quieter, not muted.

When several classes fire at once the title and severity come from the highest-precedence one present and the body (which already lists every class) carries the rest; the repeat interval is the **shortest** of those present, so a job holding both a conditional risk and a hard failure keeps the hard failure's daily cadence. A `problem` verdict carrying a class with no table entry falls back to a deliberately vague "schedule coverage problem" — a vague title beats borrowing another class's wording.

| Key | Default | Effect |
| --- | --- | --- |
| `jobs_coverage_interval_minutes` | `60` | Minutes between background coverage scans. `0` disables the tick entirely — the `/api/jobs` badge still computes lazily on poll. On by default because it pushes nothing on its own: alerts still route through the two opt-in gates above |

## Per-job secrets & env

A job can declare an `env: {NAME: value}` overlay in `config/jobs.json` (or via the create/edit API — the field round-trips through both routes). The executor merges it into the child's environment at fire time, after `os.environ` and before the typed-param env (so a per-run param can override a static value). Values are either literals or `$secret:<key>` references resolved against `webapp_config.json`'s `secrets` block — the same mechanism `webhook.secret` uses:

```json
{
  "id": "linkedin-sync",
  "name": "LinkedIn sync",
  "script_path": "<root>\\social\\sync.py",
  "env": {"LINKEDIN_API_KEY": "$secret:linkedin_api"}
}
```

`jobs.json` and every API response carry only the opaque reference — the real value lives in the gitignored `secrets` block and appears nowhere else. An unresolvable reference finalises the run as `failed` with `note: "secret '<key>' not found"` (and the 🧪 dry-run "check" mode catches it without firing anything). Env names are UPPER_SNAKE_CASE, same shape as a `Param`'s `env` mapping.

## Scoped API tokens

The Settings page's **API tokens** panel mints bearer tokens whose scope is a specific job (or `"*"` via the API). A job-scoped token can call exactly one thing — `POST /api/jobs/<id>/run` for its allowed jobs — and is rejected with a precise 403 everywhere else, so the URL baked into a Stream Deck button no longer unlocks the whole SPA if the deck config leaks. Records live in `webapp_config.json`'s `api_tokens` list as `{id, label, salt, hash, scope, created_at, last_used_at}`: only a salted SHA-256 hash is stored, the raw token is shown exactly once at mint time (with a copy button and, when the tunnel URL is known, a ready-to-paste run URL). Revoking a token deletes its record; the legacy `auth_token` keeps working unchanged with implicit `"*"` scope, and rotating a deck token never touches the phone's login. Endpoints: `GET /api/tokens`, `POST /api/tokens {label, jobs: [ids]}`, `DELETE /api/tokens/<id>` — all reachable only with full-scope auth. Minting and revoking also step up like the other credential-grade settings: this PC itself, or a tailnet device that has unlocked its passkey, never the public tunnel; the list stays on the bearer. The delegate token's regenerate and turn-off take the same step-up.

## Security boundary

Jobs sit on the **Apps tab side** of the launcher's security model — not the interactive-terminal side:

- `POST /api/jobs/<id>/run` is bearer-token gated and reachable over the Cloudflare tunnel. That is the whole point — a Stream Deck button hits the same HTTPS endpoint the phone uses. Both the legacy `auth_token` and a minted job-scoped token (see "Scoped API tokens" above) pass the gate; the scoped kind passes *only* here.
- `POST /api/jobs/<id>/hook` is the one exception — it is exempt from the bearer gate entirely and authenticates itself via the job's own provider signature instead. See "Webhook-target jobs" above.
- The per-run WebSocket is an output-only tail, not an interactive terminal. It carries the same bearer-token boundary as the Jobs HTTP APIs and remains Cloudflare-reachable; the Tailscale-only + passkey terminal gate does not apply.
- The `id` is checked against the registry on every call — the launcher cannot be coerced into running an arbitrary script path. Mutating `config/jobs.json` is the only way to register a new target.

## Stream Deck recipe

A Stream Deck action that sends an HTTP request with a custom header (an HTTP-request plugin; the stock "Website" action cannot set one) calls the run endpoint directly:

```
URL:    https://launcher.<your-domain>/api/jobs/reporting-daily/run
Method: POST
Header: Authorization: Bearer <job-scoped-token>
```

The token goes in the header, never the URL: the server reads no credential from a query string. Mint the token in **Settings → API tokens**, scoped to exactly this job — the mint result shows the ready-to-paste request when the tunnel is up. Stream Deck stores button settings in plaintext, so a scoped token caps what a leaked deck export can do: fire this one job, nothing else. Revoke + re-mint to rotate it without touching the SPA's own `auth_token`. Use a tunnel URL (Cloudflare named tunnel or `<host>.<tailnet>.ts.net:8445`) — not loopback. The Stream Deck shows ✓ / ✗ based on the HTTP status; the SPA shows the run in history on the next poll, with a 🎛 chip carrying the token's label.

## Why not …

- **A DB as the canonical run store.** Files stay simpler and cold-reader friendly. SQLite is used only as a rebuildable metadata/FTS mirror so cross-run search and aggregate reads do not repeatedly walk the filesystem.
- **A custom scheduler daemon / APScheduler.** Windows already has a scheduler; running a second one inside the launcher process couples job firing to the launcher's lifecycle. With Task Scheduler the schedules survive a tray restart, a reboot, and a launcher uninstall (until the user cleans up `\AppLauncher\` themselves).
- **A live PTY per job.** One-shot scripts do not need input or terminal emulation. The lightweight output-only WebSocket tails `output.log`; interactive-terminal infrastructure remains reserved for Coding.
- **Raw cron expressions.** The five presets cover real use without inviting the standard "did I get the day-of-week field right?" pitfall.

## Verification

The pre-ship gate (`C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -File scripts/verify-before-ship.ps1`) runs the unit suite (`tests/unit/jobs/`, `tests/api/jobs/`) plus the e2e Jobs-tab smoke check in `tests/e2e/shell/test_smoke.py::test_tabs_switch`. The unit suite never invokes real Task Scheduler: `tests/conftest.py` replaces the one spawn under `_run_schtasks` (`src.jobs.schedule.schtasks._popen`), so a query a test does not mock reads as a host with no `schtasks`.

Live verification after restart of `:8445`:

```powershell
# Confirm \AppLauncher\ tasks materialised correctly
schtasks /Query /FO CSV /NH | findstr "AppLauncher"

# Trigger a run from the CLI (same path the webapp uses)
curl -k -X POST "https://127.0.0.1:8445/api/jobs/reporting-daily/run"

# Inspect the run record
type webapp\jobs\reporting-daily\<latest>\run.json
type webapp\jobs\reporting-daily\<latest>\output.log
```
