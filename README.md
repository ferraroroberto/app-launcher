# 🚀 Launcher

Phone-first launcher hub. One tap on your phone → the home PC either:

- runs a coding agent — **Claude Code**, **Codex CLI**, **Antigravity CLI**, **GitHub Copilot CLI**, **Pi**, or **Grok Build** — in a project folder (**Coding** tab),
- spawns any registered Streamlit / FastAPI launcher (**Apps** tab),
- fires a one-shot Python script or scheduled job (**Jobs** tab — same trigger surface the Stream Deck and Task Scheduler use), or
- invokes a [`life-os`](https://github.com/ferraroroberto/life-os) productivity skill and browses what it knows about you (**Life OS** tab). <!-- term-app-exempt: the sister app this launcher works with -->

Sister project to [`photo-ocr`](https://github.com/ferraroroberto/photo-ocr) and [`voice-transcriber`](https://github.com/ferraroroberto/voice-transcriber) — same FastAPI + SPA + PWA + Cloudflare-tunnel stack, but for kicking off other processes instead of doing work itself. <!-- term-app-exempt: the sister app this launcher works with -->

> Three ways to reach it from your phone:
> - **Local** (same Wi-Fi): `https://<pc-hostname>:8445`
> - **Tailscale** (anywhere): `https://<pc>.<tailnet>.ts.net:8445`
> - **Cloudflare named tunnel**: `https://launcher.<your-domain>` (no tailnet required)

---

## What it does, in one screen

Five tabs, plus **Settings** behind the **⚙ gear** in every page header:

- **Coding** — launch a coding agent (Claude Code, Codex CLI, Antigravity CLI, GitHub Copilot CLI, Pi or Grok Build) in a project folder, as a live terminal or detached. The tab also carries the Sessions list (each working session with [the CPU its lane uses](docs/sessions/lane-cpu.md)), the Gates card (what is gating on this PC), the Usage card, per-project git state (dirty, ahead/behind, Pull and Sync all), package versions with [one-tap Update](docs/jobs/package-sync.md), favorites and the project menu; the Usage card's ⋮ menu opens **History**, a progress dashboard of what the fleet shipped (lines, PRs, issues) and the tokens spent, and the [**Coding page**](docs/coding-flow.md), how work flows from filed to merged; a running session opens in the **Terminal ⇄ Chat** session view.
- **Apps** — the registered Streamlit / FastAPI / tunnel / tray launchers, plus a Port-listeners panel with one-tap smart-kill.
- **Jobs** — one-shot Python scripts and scheduled jobs, fired from the phone, the Stream Deck or Task Scheduler through one shared trigger surface.
- **Life OS** — one row per [`life-os`](https://github.com/ferraroroberto/life-os) skill, its conversations, the weekly recap, Telegram channels and what skills may do on Google Calendar. <!-- term-app-exempt: the sister app this launcher works with -->
- **Board** — a read-only kanban of what needs you now across the fleet, owner checks (work to validate, steps owed before a start) included, a **Leftover worktrees** card (finished lane worktrees are removed when a lane closes, the rest wait for Keep or Remove), plus the **Ideas** card, where the daily inspiration scan's ideas are filed or dropped through the chief, and **Playbooks**, lane briefs kept under a name to pre-fill the next similar start; issues the chief has not planned can be sent to its queue, front or back.

Every behaviour, per tab, is in [docs/setup/features.md](docs/setup/features.md); the deep references are [Session view](docs/sessions/session-view.md), [Jobs tab](docs/jobs/jobs-tab.md) and [Board](docs/jobs/board.md).

---

## Install

Clone the repository and run `setup.bat` (Python 3.11 or newer); [docs/start-here.md](docs/start-here.md) takes a fresh clone to a running launcher in numbered steps, each with a success check. Update, migration and uninstall: the [install playbook](docs/install.md). Each coding agent has its own CLI to install: [docs/setup/installing-agent-clis.md](docs/setup/installing-agent-clis.md).

---

## Run

```powershell
.\tray.bat           # tray icon + webapp (normal use, no console window)
.\scripts\webapp.bat # webapp standalone, no tray (dev / headless)
```

Both listen on `config/config.json`'s `webapp.port` (8445 by default), as the fleet's one remote-access rule (`src/remote_bind.py`) decides. **Remote access is on by default** (`webapp.remote_access`, set `false` to keep the app on this PC): with a password set, the server listens on every interface over HTTPS, so a phone opens it by this PC's IP and signs in with the password; this PC stays free of sign-in. With no password set it stays on `127.0.0.1` over HTTP and **Settings › Security › Remote access** says so ("Set a password to open this from your phone"); the first password takes effect at the next start, which the Set password sheet offers. The certificate is the one in `webapp/certificates/` when there is one (a real Let's Encrypt cert for the tailnet name, written by `scripts/gen_tailscale_cert.py`, zero per-device trust), else a self-signed one the app makes there once and renews near expiry: the phone's browser warns once, tap **Proceed**. See [HTTPS certificate](#https-certificate-tailscale).

The server is Hypercorn, which speaks HTTP/2 to browsers over that TLS. A cold phone launch fetches about 185 static files, and over HTTP/1.1 they queue for the browser's six connections per origin; HTTP/2 sends them all over one connection, which roughly halves the cold launch on a throttled phone. Clients that offer only HTTP/1.1 (cloudflared, the tray's health probes) still get HTTP/1.1, and uvicorn stays as an HTTP/1.1-only fallback (`server` in [docs/setup/config.md](docs/setup/config.md)).

The tray icon menu has:

- **🚀 Open launcher** — open the local URL in the default browser
- **📋 Copy local URL** — clipboard the loopback URL with `?token=…` baked in
- **📋 Copy Tailscale URL** — clipboard `https://<host>.<tailnet>.ts.net:8445?token=…`
- **📋 Copy Cloudflare URL** — clipboard the public tunnel URL with `?token=…`
- **🔄 Restart webapp** — pick up code changes without losing the tunnel
- **ℹ️ Status** — quick popup with running state + base URL

### Restart matrix

| You changed | Restart | Notes |
|---|---|---|
| webapp code, static assets, `config/config.json` | `tray.bat --restart` | Reclaims `:8445`, keeps the `:8446` sessions; confirm `/api/version`'s `git_sha` ([procedure](docs/sessions/restart-and-liveness.md)) |
| a session-host path (`CLAUDE.md`'s `## session-host`) | `.venv\Scripts\python.exe -m src.launching.ps_script scripts\restart-session-host.ps1 -Confirm` | Operator only: it ends every live terminal. The build line's restart sheet runs the same script and shows the live session count first ([run-troubleshooting](docs/jobs/run-troubleshooting.md)) |
| the voice connector's code | `tray.bat --restart` | The connector is a child of the tray and restarts with it. Its switches (Settings › Security › Voice connector, or the `voice_connector` config block) need no restart: the tray follows them within seconds ([voice connector](docs/interaction/voice-connector.md)) |
| HTTP/2 misbehaving (fallback) | set `"server": "uvicorn"` in `config/config.json`'s `webapp`, then `tray.bat --restart` | The HTTP/1.1 server the webapp ran on before; same TLS, proxy trust and auth. Delete the key and restart to go back to HTTP/2 |


The build line, `/api/version`, the health watchdog and the request logs are in [docs/jobs/run-troubleshooting.md](docs/jobs/run-troubleshooting.md).

---

## Phone install (PWA)

The launcher is a PWA — installs to the iPhone home screen, full-screen, no Safari chrome. With the [Tailscale cert](#https-certificate-tailscale) there is no trust setup at all:

1. Open `https://<host>.<tailnet>.ts.net:8445?token=…` in Safari (tray menu → **📋 Copy Tailscale URL**). Lock icon should be solid, no "Not Secure".
2. **Share → Add to Home Screen**. The launcher rocket icon lands on your home screen.

On Android, Chrome shows an "Install app" prompt the second visit; the icon goes on the home screen the same way.

After that the launcher behaves like a native app — full-screen, no Safari chrome.

The installed app can also show Board events as notifications with the app closed: Settings › Notifications ([docs/interaction/web-push.md](docs/interaction/web-push.md)).

Every app's Cloudflare tunnel is off by default and is switched on and off, with an auto-off timer and a local log, from Settings › Security › Tunnels; the launcher's own tunnel stays always on ([docs/machine/tunnels.md](docs/machine/tunnels.md)).

> **Debugging the phone:** when the [pre-ship gate](docs/interaction/verification.md#verifying-changes-before-ship) is green but the iPhone still misbehaves, [`docs/machine/iphone-debugging.md`](docs/machine/iphone-debugging.md) walks through attaching PC DevTools to the live phone via `ios-webkit-debug-proxy`.

---

## HTTPS certificate (Tailscale)

Fleet standard (set in the `ferraroroberto/project-scaffolding` repo). Provision a **real Let's Encrypt cert** via `tailscale cert` — no self-signed CA, no per-device trust dance (the legacy self-signed generator and its `/install-ca` iOS-profile detour no longer exist):

```powershell
.\.venv\Scripts\python.exe scripts\gen_tailscale_cert.py
# then: tray.bat --restart
```

One-time prereq: enable **DNS → HTTPS Certificates** in the [Tailscale admin console](https://login.tailscale.com/admin/dns). The script auto-detects the MagicDNS name and writes `webapp/certificates/cert.pem` + `key.pem`. Every device on the tailnet then trusts `https://<host>.<tailnet>.ts.net:8445` natively — no CA install, no profile, no Certificate Trust toggle.

**Renewal is automatic.** The LE leaf lives ~90 days, so every webapp-boot path (`tray.bat` via the webapp manager, `scripts/webapp.bat`, `run_named_tunnel.py`) runs `gen_tailscale_cert.py --check` first, which renews only a `.ts.net` cert expiring within 30 days and no-ops on any other cert. No calendar entry needed.

> **Loopback and LAN URLs:** the Tailscale cert is issued *only* for the ts.net name, so `https://127.0.0.1:8445` and LAN-IP URLs show a hostname-mismatch warning by design — open the launcher via the ts.net URL on the PC too. The **PC mirror windows adapt automatically**: with a Tailscale cert active they open the ts.net URL carrying their own credentials (`?token=` bearer bootstrap + a server-minted `?tt=` terminal token when the passkey gate is configured); with no Tailscale cert they keep the loopback URL and its auth bypass. The Cloudflare tunnel (`noTLSVerify`) and the e2e suite are unaffected either way. A self-signed certificate blocks installing the PWA and the service worker on the phone, and iOS Safari needs a trusted HTTPS page for the mic, so provision the Tailscale cert for daily phone use; the self-signed one is for reaching the app by IP until then.

---

## Interactive terminal from the phone

A full-control Coding-tab launch opens a **live terminal** streamed to the phone: real output, scrollback, typing, `Ctrl+C` and image paste, for any coding agent. The terminal is gated harder than the rest of the app (Tailscale-only). The socket, key bar, composer and security model are in [docs/sessions/interactive-terminal.md](docs/sessions/interactive-terminal.md); the full-screen overlay around it is the [session view](docs/sessions/session-view.md).

---

## Screen view from the phone

A live view of the PC's screen that you can also click, drag, scroll and type into: tap the CPU reading in any page header, then the **Screen** row of the PC load sheet. Displays, Control and the rest: [docs/machine/screen-view.md](docs/machine/screen-view.md).

---

## Auth

Two layers. With no token configured, remote access is off: every caller but the PC itself gets a 403 saying no access token is set, because the webapp listens on every interface.

### Bearer token (`auth_token`)

```powershell
.\.venv\Scripts\python.exe scripts\gen_token.py            # first time
.\.venv\Scripts\python.exe scripts\gen_token.py --force    # rotate
.\.venv\Scripts\python.exe scripts\gen_token.py --clear    # remove (turns remote access off)
.\.venv\Scripts\python.exe scripts\gen_token.py --show     # also echo the value
```

- The generated value is written to `config/webapp_config.json` and is **not** printed unless you pass `--show`. The tray bakes it into the URL it copies (`Tray → Copy Cloudflare URL`), so the normal flow never needs to read it off the console — and a run inside a launcher PTY session has its whole stdout captured to a transcript kept for `session_retention_days`.

- Loopback callers still bypass — *unless* a proxy forwarded the request: Cloudflare's edge headers, or the headers a proxy on this PC adds (`X-Forwarded-For`, `Forwarded`, `X-Real-IP`, `X-Forwarded-Host`, Tailscale serve's `Tailscale-User-Login` and Funnel's `Tailscale-Funnel-Request`). A proxy on this PC dials the webapp over loopback, so its headers are the signal that survives however the client address resolves (`::1`, or no address rewrite at all).
- Loopback trust never extends to another site's page: a write (any method but `GET`/`HEAD`/`OPTIONS`) or a WebSocket handshake that a browser marks `Sec-Fetch-Site: cross-site`, or whose `Origin` is not the host it reached, is refused (403, or close 4403). A browser on the PC sends those to loopback without asking first, so without this any open page could run a job or open the screen view.
- Remote (tailnet, Cloudflare) callers must present `Authorization: Bearer <token>`. No route reads a credential from a query string, because a URL is kept in history, logs and `Referer` headers. A URL that cannot carry a header (a WebSocket, the dictation stream, an artifact download) carries a single-use ticket instead: the page asks `POST /api/auth/ticket` with its header for a ticket bound to that one path, which works once, within 30 seconds, and also stands in for the passkey token it was asked with. The WebSockets re-apply this gate by hand (Starlette middleware never sees a WS handshake), and a job-scoped token cannot mint a ticket for anything but its own run endpoint.
- The tray menu's **Copy …** items bake the token into the copied URL automatically. Paste once on the phone, the page stashes it in `localStorage`, strips it from the visible URL, you're in. Only the page reads it there: the page itself needs no credential, and the server reads none from that URL.
- **Settings → API tokens** mints additional *job-scoped* bearer tokens: each can only fire its chosen Jobs-tab job (`POST /api/jobs/<id>/run`) and is rejected everywhere else, so the token configured on a Stream Deck button no longer carries full-SPA access. The raw token is shown once at mint; revoke + re-mint to rotate without touching `auth_token`. See `docs/jobs/jobs-tab.md` → "Scoped API tokens".
- **Settings → API tokens → Delegate token** (off by default) is a credential for an outside agent: it can read the Board and the chief's plan and file issues for the chief to triage, and is refused everywhere else. See [docs/setup/config.md](docs/setup/config.md#the-delegate-token).

### Login password

Set it from **Settings → Security → Password**: type it twice and save. Every sign-in from then on uses it, with no restart. The sheet needs a signed-in device (or this PC); a minted API token cannot set it. The terminal setter is the fallback, and both write the same hash:

```powershell
.\.venv\Scripts\python.exe -m src.password set
```

Prompts twice and stores only a salted hash in `config/app_password.json` (git-ignored), through the vendored `src/password.py` every fleet app shares; any non-empty password works. Until it has run, the older plaintext `auth_password` in `webapp_config.json` still signs in; after, it is ignored and can be deleted.

Companion to the token. When set, a fresh device with no token in `localStorage` (e.g. an iOS PWA whose storage is partitioned from Safari) shows the sign-in sheet. Type the password → server hands back the bearer token → page stashes it → equivalent to opening the tokenised URL once.

Failed attempts log to `webapp/auth.log` with client IP.

---

## Persistent URL via named Cloudflare tunnel

Use a named tunnel so the URL never changes:

```powershell
cloudflared tunnel login
cloudflared tunnel create launcher
cloudflared tunnel route dns launcher launcher.<your-domain>

copy webapp\cloudflared.sample.yml webapp\cloudflared.yml
REM ...then edit webapp\cloudflared.yml: tunnel UUID + hostname

.\scripts\webapp_tunnel_named.bat
```

Or do nothing — `tray.bat` reads the same `webapp/cloudflared.yml` and spawns cloudflared alongside the webapp automatically. The tunnel URL is written to `webapp/last_tunnel_url.txt` (with `?token=…` appended when `auth_token` is set).

> **Combine with Cloudflare Access.** Add an Access policy on the hostname so only your email/IdP gets past Cloudflare's edge, then the bearer token is a *second* factor on the API itself.

---


## Layout

The annotated repo tree (entry point, `app/`, `src/`, `scripts/`, `config/`, `tests/`, `docs/`): [docs/layout.md](docs/layout.md). The structural diagram is [docs/architecture.mmd](docs/architecture.mmd).

---

## Config

Two committed JSON templates; real files are gitignored. `config/config.json`, `config/webapp_config.json`, the model catalogs, `config/apps.json` and the registered trays are documented in [docs/setup/config.md](docs/setup/config.md). Set `mini_apps_root` in `config/webapp_config.json` to a folder of small helper `.bat` files and a scan lists them in the Apps tab's **Mini apps** group (empty, the default, hides it).

---

## Auto-start at log on

Toggle **Start app-launcher at log on** in **Settings** (any page header's ⚙ gear) — it writes a
tiny wrapper bat (`AppLauncher.bat`, calling `tray.bat`) into your Windows
Startup folder (`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup`).
No admin rights needed: it's a plain file write under your own profile, the
same mechanism most other auto-starting desktop apps use. Untoggling removes
the file. `tray.bat` is idempotent, so a Startup-folder run racing an
already-running tray is a safe no-op.

(Not a Task Scheduler "At log on" trigger: `schtasks /Create /SC ONLOGON`
returns Access Denied from the launcher's own unelevated process, the same
reason `elevated` Jobs already require a manual elevated-shell registration.
The Startup folder needs no such privilege.)

### Manual fallback (Task Scheduler)

If you'd rather use Task Scheduler directly (e.g. to add a startup delay or
restart-on-failure policy the Startup-folder mechanism can't express):

1. Open **Task Scheduler** → **Create Task…** (not Basic).
2. **General**: name `Launcher`, **Run only when user is logged on** ✅ (required for visible CMD windows), Configure for Windows 10/11.
3. **Triggers** → New: At log on, delay 30 s.
4. **Actions** → New: Start a program → `<root>\app-launcher\tray.bat`, Start in `<root>\app-launcher`.
5. **Conditions**: uncheck "Start only if on AC power".
6. **Settings**: Allow on-demand ✅, restart on failure every 1 min × 3, "If already running: do not start a new instance".

To test without a reboot: select the task → **Run** in the right-hand pane.

Note: creating this task requires an elevated (Run as administrator) Task
Scheduler / PowerShell session — the same constraint that keeps the
Settings-tab toggle from using this mechanism itself.

## Hide shut down over Remote Desktop

The **Hide shut down remotely** switch in **Settings** removes Shut
down, Restart and Sleep from the Start menu while you are connected over Remote
Desktop; at the PC they stay. Changing it needs an elevated terminal, so the
switch shows the one command to run. How it works, the deliberate-shutdown
command and the undo: [docs/machine/remote-power-guard.md](docs/machine/remote-power-guard.md).

## Awake with the lid closed

The **Awake with lid closed** switch in **Settings** sets the active Windows
power plan's lid close action to Do nothing on AC and on battery, and turning it
off puts the prior values back. It never changes the plan until you flip it, and
a PC with no lid does not show it. Details and the undo by hand:
[docs/machine/lid-keep-awake.md](docs/machine/lid-keep-awake.md).

## Prevent lock

The **Prevent lock** switch in **Settings** (off by default) keeps the PC from locking for being idle: while it is on, the launcher moves the pointer 1 px every 15 s, up and then down, and holds a keep-awake request; it never clicks, skips a beat after real input, and changes no power setting. Details: [docs/machine/prevent-lock.md](docs/machine/prevent-lock.md).

## Email through folder-explorer

The **Email through folder-explorer** switch in **Settings** (off by default) says whether the Chief may read email through folder-explorer's read-only service API. The launcher only asks folder-explorer's search status and shows it live: Available, Folder Explorer not answering, or Email not set up there. `GET /api/email/status` answers `{enabled, state, reason, base_url}` for the chief, and answers `enabled: false` without asking when the switch is off. It holds no Outlook code and never fetches, stores or logs a mail; with folder-explorer absent the launcher works as before. Setting: [docs/setup/config.md](docs/setup/config.md) (`email_enabled`).

---

## Security notes

- Tailscale already gates network access; the bearer token + password add a second factor in case a tailnet device is compromised.
- **The interactive terminal is gated harder than the rest of the app.** It is Tailscale-only (refused over the Cloudflare tunnel) and, when WebAuthn is configured, requires a platform passkey on an enrolled device. The enrolled-device whitelist (`config/webauthn_devices.json`) is yours to maintain; every terminal action is audited. See [Interactive terminal](#interactive-terminal-from-the-phone).
- The session-host binds `127.0.0.1` only — the PTYs are never directly reachable; the webapp is the sole way in.
- App tunnels are off by default and switch themselves off when their time runs out; switching one on takes the passkey and sends a notification ([docs/machine/tunnels.md](docs/machine/tunnels.md)).
- The voice connector, off by default, binds `127.0.0.1` too; its public hostname sits behind Cloudflare Access, and it checks Access's signed token on every request itself ([docs/interaction/voice-connector.md](docs/interaction/voice-connector.md)).
- The launcher only ever runs bats from the registered list (id is checked against `config/apps.json`) or `claude` in a registered project_dir — it can't be coerced into running an arbitrary path.
- The smart-kill endpoint accepts any port in range but only acts on PIDs LISTENing on that port — a port no one is using is a no-op.
- Local TLS is the Tailscale LE cert, issued for the ts.net name only. Cloudflare terminates public TLS at the edge; the tunnel handshake to the webapp uses `noTLSVerify: true` because the origin cert doesn't cover the public hostname.

## Usage log

The app records which tabs and main controls you open, and on which device class, so a design review reads real frequency instead of asking. It is the vendored `usage-log` component (`src/usage_log.py` plus `app/webapp/static/_vendored/data/usage-log/`, both declared in `.fleet.toml`). Events land in `usage.sqlite3` under the app's runtime-data directory (`<runtime root>/app-launcher/`, `APP_LAUNCHER_DATA_DIR` overrides it), outside git, on this machine only; nothing is sent to any other origin.

What is stored, and nothing else: event kind (`session_start`, `view`, `tap`, `session_end`), a view id (a tab name, or `settings`), a control id, a random per-visit session id, device class (phone / tablet / desktop), OS class, and a timestamp. Never message text, names, queries, form values, URLs with query strings, IP addresses or the raw user-agent; the server drops anything outside the bounded id pattern. Control ids are constants written as `data-track="…"` in `index.html`; no script builds one from element text. `GET /api/usage/summary?days=30` reads the counts back. The route sits behind the bearer token like every other `/api` route; `static/shell/usage.js` hands the vendored client the bearer header through its `headers` option, a function so a rotated token is read on every send (without it a phone's events would 401 silently and only the PC would ever be logged); nothing wraps `window.fetch` or `navigator.sendBeacon`. Rows older than 365 days are pruned. The file needs the same backup treatment as other runtime SQLite state; losing it loses history, not function.

## Real-device timings

Every page load and every `/api/` request slower than 800 ms on the real device writes one timing row, so a slow moment can be traced to the connection, the server or the page; `/api` responses carry `Server-Timing` (`queue`, `worker`, `app`) to split server from network and thread-pool queueing from work. Rows hold route templates and milliseconds only, in `perf.sqlite3` beside the usage log, pruned at 90 days. Read them with `scripts/launcher.py perf-summary [--days N] [--json]` or `GET /api/perf/summary?days=N`: [docs/performance/perf-timings.md](docs/performance/perf-timings.md). The server's own side (queue vs worker time per request class, budgets that log `over budget` / `budget breach`, `GET /api/request-stats`, `scripts/bench_requests.py`, `scripts/launcher.py health`): [docs/performance/request-timing.md](docs/performance/request-timing.md).

## First load

The session list and the Board draw what this device last saw before any request goes out, then the live reads replace them; a slow or failing server never leaves them blank. No boot read waits on another, and no first-load response may reach 100 KB gzipped except the ES-module bundle, which the server builds at start with a pinned esbuild (Node needed; without it the modules load separately): [docs/performance/first-load.md](docs/performance/first-load.md).

## Phone-speed results

The Apps tab's Performance card shows each measured app's latest `/perf-review` result against its budget, with a cold-ready sparkline and, when a budget is broken, a link to its open issues. The apps without a result are listed under why (never measured, a run that measured nothing, a tunnel), and an unreadable ledger says "Unknown": neither is drawn as a pass. Read-only, from the local ledger via `GET /api/apps/perf`: [docs/performance/perf-ledger.md](docs/performance/perf-ledger.md).

## Screen time to task-os

The Screen time numbers go to task-os's Time tracker as **one duration-only entry per local day**, all devices merged and rows from the chief, lanes, Jobs and tests [left out](docs/sessions/usage-origins.md) (a minute on the phone and the PC at once counts once), with the device split in the entry's note (`Launcher screen time: PC 2 h 50 m, Phone 1 h 10 m`). Each day is keyed `usage:app-launcher:<YYYY-MM-DD>` through task-os's idempotent `PUT /api/time/entries/by-source/{source_id}`, so a resend replaces the day instead of duplicating it; a day that now rounds to 0 minutes is a `DELETE` of its key. Today goes as a running total under its own key, replaced on every send and finalised by the next run. `screen-time-export.json` keeps each day's last-sent minutes and device split (integers, no usage rows) per task-os target, so a day that has not changed is skipped with no request and every send can say what it changed. The code is `src/usage/export.py`; nothing new is recorded. **Voice connector time rides the same entry** rather than a key of its own, so nothing is counted twice: the day's voice minutes (`src/usage/voice_time.py`, from the connector's call log, calls less than 5 minutes apart joined into one stretch) are added to it less any minute that was also screen time, and the note names them (`..., Voice 15 m`). Only minutes leave the call log, never its text. A day the call log no longer fully holds (older than its `log_retention_days`) keeps the voice it was sent with instead of being lowered.

- **Command:** `scripts/launcher.py usage-export [--since YYYY-MM-DD] [--dry-run]`. Bare, it covers the last 7 completed days and today, which absorbs late events and rule changes; `--since` covers every day from that date through today (the backfill); `--dry-run` prints the per-day minutes and sends nothing, needing no config. Exit codes name the failure: `2` not set up, `3` category missing, `4` task-os unreachable, `5` task-os refused the data, `6` no usage log yet, `7` the voice connector's call log exists and cannot be read.
- **On demand:** the Screen time sheet's **Send to task-os** (`POST /api/screen-time/export`, the same code; its answer's `result.summary` is the toast). `GET /api/screen-time/export` reads the last success and the last failure, kept in `screen-time-export.json` in the runtime-data folder (dates, counts and the error message only).
- **Nightly:** a Job running `scripts/launcher.py usage-export`; the sample is `screen-time-export` in `config/jobs.sample.json` (daily 03:30, alert on failure).
- **Config** (`config/webapp_config.json`): `task_os_url` (default `https://127.0.0.1:8448`), `task_os_person` (a task-os person id, from its `time.people`; empty keeps the export off), and the category as `task_os_area` / `task_os_category` slugs (default `work` / `launcher`), resolved through task-os's `GET /api/time/meta` on every send. The category must exist first: create **Work › Launcher** in task-os's Time tab (Settings › Tools › Time categories). A missing or archived one is its own error, never created from here.
- **First run:** `usage-export --since <first day> --dry-run`, check the table against the sheet, then the same command without `--dry-run`.

The pre-ship gate's disposable webapp gets an empty `task_os_url`, so no test can reach the live task-os.

## Life OS zombie cleanup

A nightly Job finds Life OS skill sessions opened by mistake and removes them, so the history stops filling up with empty conversations: [docs/skill-repo/skill-repo-zombie-cleanup.md](docs/skill-repo/skill-repo-zombie-cleanup.md).

---

## Verify

```powershell
& .\.venv\Scripts\python.exe -m py_compile scripts/launcher.py
& .\.venv\Scripts\python.exe -m app.webapp.serve --host 127.0.0.1 --port 8445 --loop app.webapp.event_loop:selector_loop_factory
# then in another terminal:
curl http://127.0.0.1:8445/healthz
```


Before declaring a webapp, launcher or session-host change done, run the pre-ship gate:

```powershell
C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -File scripts\verify-before-ship.ps1 > gate.log 2>&1; echo "exit=$?"
```

The gate also runs a static ratchet (new duplicate blocks and unused imports fail against a committed baseline; it needs Node for `npx` and the `ruff` from `requirements.txt`). A structure ratchet keeps files, functions and directories from growing and the root folders on the declared shape ([docs/layout.md](docs/layout.md#structure-ratchet)), and an instruction ratchet does the same for lint hits in `CLAUDE.md`, `AGENTS.md` and the skills, and a doc-refs ratchet keeps `README.md`, `CLAUDE.md` and `docs/` from naming a path, module, link or port that does not exist, and a dead-code ratchet keeps a function, class or method that nothing refers to from appearing. Read `gate.log`; it ends in `GATE-RESULT: PASS` or `GATE-RESULT: FAIL`, and a missing line is not a pass. Never pipe the gate: a pipeline reports its last command's exit code. The pytest API tests, the Playwright suite, the design review and what the gate does step by step: [docs/interaction/verification.md](docs/interaction/verification.md).

---

## Documentation

| Page | What it covers |
|---|---|
| [docs/setup/features.md](docs/setup/features.md) | Tab-by-tab feature reference |
| [docs/sessions/session-view.md](docs/sessions/session-view.md) | The Terminal ⇄ Chat session overlay |
| [docs/ux-surfaces.yaml](docs/ux-surfaces.yaml) | Every screen, sheet, menu and gesture; `python -m fleet_ratchets.ux_surface_map` writes a readable page from it (not committed) |
| [docs/sessions/interactive-terminal.md](docs/sessions/interactive-terminal.md) | The live terminal, key bar, composer and its security model |
| [docs/machine/screen-view.md](docs/machine/screen-view.md) | Viewing and controlling the PC screen |
| [docs/jobs/jobs-tab.md](docs/jobs/jobs-tab.md) | Jobs: schedules, run history, health |
| [docs/jobs/board.md](docs/jobs/board.md) | The Board kanban |
| [docs/interaction/web-push.md](docs/interaction/web-push.md) | Settings › Notifications: Board events as phone notifications, one switch per kind, quiet hours |
| [docs/setup/fleet-scope.md](docs/setup/fleet-scope.md) | Settings › Fleet scope: which repos fleet-wide runs include |
| [docs/setup/inspiration-sources.md](docs/setup/inspiration-sources.md) | Settings › Inspiration: the daily scan's source list, digest status and X login |
| [docs/setup/documents.md](docs/setup/documents.md) | Settings › Documents: the fleet's repo documents, grouped in sections, rendered live, Mermaid included |
| [docs/machine/remote-power-guard.md](docs/machine/remote-power-guard.md) | Settings › Hide shut down remotely: no power options over Remote Desktop |
| [docs/machine/lid-keep-awake.md](docs/machine/lid-keep-awake.md) | Settings › Awake with lid closed: the power plan's lid close action |
| [docs/interaction/voice-connector.md](docs/interaction/voice-connector.md) | The voice connector: an MCP server a vendor's voice mode calls to list, read and, while armed, steer sessions and Life OS conversations, answer what waits on the owner, run sibling apps' published actions, report this PC's health and recover it through local-llm-hub and, opt-in per kind, tell the owner what finished or waits before being asked, and carry the owner's standing notes into every conversation, behind Cloudflare Access, off by default |
| [docs/machine/prevent-lock.md](docs/machine/prevent-lock.md) | Settings › Prevent lock: a 1 px pointer nudge and a keep-awake request |
| [docs/install.md](docs/install.md) | Install, update, migrate, uninstall |
| [docs/start-here.md](docs/start-here.md) | Install and first run as numbered steps, with an agent block |
| [docs/quick-reference.md](docs/quick-reference.md) | How the launcher works behind the screens: processes, state, restart matrix |
| [docs/setup/installing-agent-clis.md](docs/setup/installing-agent-clis.md) | Installing each coding agent's CLI |
| [docs/jobs/run-troubleshooting.md](docs/jobs/run-troubleshooting.md) | Build identity, the watchdog and its forced restart, Settings › Diagnostics and its lane wake trail, request logs |
| [docs/sessions/restart-and-liveness.md](docs/sessions/restart-and-liveness.md) | Restarting and proving the new build is live |
| [docs/setup/config.md](docs/setup/config.md) | Config files and registries |
| [docs/layout.md](docs/layout.md) | Annotated repo tree |
| [docs/architecture.mmd](docs/architecture.mmd) | Internal architecture diagram |
| [docs/interaction/verification.md](docs/interaction/verification.md) | Pytest, Playwright, design review and the pre-ship gate |
| [docs/interaction/e2e-conventions.md](docs/interaction/e2e-conventions.md) | Rules for writing browser tests, and the flaky legs |
| [docs/performance/cache-hygiene-asset-hashing.md](docs/performance/cache-hygiene-asset-hashing.md) | Content-hash asset stamping |
| [docs/machine/iphone-debugging.md](docs/machine/iphone-debugging.md) | Debugging real-iPhone Safari from the PC |
| [docs/sessions/launcher-owned-pty.md](docs/sessions/launcher-owned-pty.md) | The launcher-owned PTY terminal |
| [docs/sessions/detached-stop-decision.md](docs/sessions/detached-stop-decision.md) | Why detached sessions get a single Stop |
| [docs/sessions/pi-coding-agent.md](docs/sessions/pi-coding-agent.md) | Pi as a Coding-tab agent |
| [docs/skill-repo/skill-repo-zombie-cleanup.md](docs/skill-repo/skill-repo-zombie-cleanup.md) | Removing mistaken Life OS sessions |
| [docs/skill-repo/skill-repo-title-sync.md](docs/skill-repo/skill-repo-title-sync.md) | Mirroring a rename between a conversation and its sessions |
| [docs/skill-repo/skill-repo-relay-state.md](docs/skill-repo/skill-repo-relay-state.md) | The states a Life OS relay reply names |
| [docs/jobs/skill-repo.md](docs/jobs/skill-repo.md) | The skill-repo library shared byte for byte with the other launchers: what it holds, history as a source, changing it |

