# Quick reference

How the launcher works behind the screens, on one page. Each section ends in the document that goes deeper.

## Processes and ports

| Process | Port | What it is | Restart it with |
|---|---|---|---|
| Tray | none | The tray icon and menu; starts and watches the webapp | quit from its menu, then `tray.bat` |
| Webapp | `8445` (`webapp.port` in `config/config.json`) | FastAPI server and the static page; every interface over HTTPS once a password is set, this PC only until then (`src/remote_bind.py`) | `tray.bat --restart` |
| Session host | `8446` (`session_host_port` in `config/webapp_config.json`) | Owns every live terminal session, so a webapp restart does not end them | operator only: `scripts/restart-session-host.ps1 -Confirm` ends every live session |

The webapp talks to the session host over loopback. Phones reach the webapp over Tailscale or a Cloudflare tunnel; the tunnel and the token gate are in the [README](../README.md).

Confirm which build is live with `GET /api/version`: its `git_sha` must equal the checkout's `HEAD`, and `session_host.freshness` says whether the `8446` process is behind ([restart and liveness](sessions/restart-and-liveness.md)).

## What each tab reads

| Tab | Reads | Notes |
|---|---|---|
| Coding | the folders directly under the projects folder (`projects_dir`), each repo's git state, the session host's live sessions | the project list is the directory listing, never a registry |
| Apps | `config/apps.json` (rows of kind `streamlit`, `webapp`, `tunnel` or `tray`), listening ports | an app's start script and port come from its row |
| Jobs | `config/jobs.json`, run history under `webapp/jobs/`, Task Scheduler tasks under `\AppLauncher\` | [Jobs tab](jobs/jobs-tab.md) |
| Life OS | the skill files of the Life OS repo (`life_os_dir`), its conversations | the list is read live from disk |
| Board | GitHub through the `gh` CLI, the sessions state file and the active-issues file the fleet's hooks write, the chief's plan | [Board](jobs/board.md) |
| Settings | `config/webapp_config.json` for every value; Documents reads the files it lists | [Documents](setup/documents.md) |

A tab's behaviour in full: [features](setup/features.md).

## Where state lives

| What | Where | In git |
|---|---|---|
| Cross-surface settings (log level, tailnet host, webapp port, server) | `config/config.json` | no, created from `config/config.sample.json` |
| UI preferences, folders, tokens, the Documents list | `config/webapp_config.json` | no, created from its sample |
| Registries | `config/apps.json`, `config/jobs.json`, `config/channel_profiles.json` | no, created from the samples |
| Sign-in password hash, enrolled passkeys | `config/app_password.json`, `config/webauthn_devices.json` | no |
| HTTPS certificate and key | `webapp/certificates/` | no |
| Session transcripts, job runs, the chief's files, outbox | under `webapp/` | no |
| Usage, timing and job-index databases | a folder named for this app under the runtime data root: `APP_LAUNCHER_DATA_DIR` for this app only, else `FLEET_DATA_ROOT`, else a platform default | no |

Every file the app writes while it runs is ignored by git, so an update never conflicts. What a migration carries over: [install, update and migrate](install.md#migrate). The settings keys: [config](setup/config.md).

## Restart matrix

| You changed | Restart | Notes |
|---|---|---|
| webapp code, static assets, `config/config.json` | `tray.bat --restart` | keeps the `8446` sessions |
| a file the session host imports | the operator restart of `8446` | ends every live terminal, so never as a side effect |
| `requirements.txt` | `setup.bat`, then `tray.bat --restart` | |

The full matrix, with the reasoning, is in the [README](../README.md#restart-matrix).

## Checks

- Is it up: the tray menu's **Open launcher**, or `GET /api/version`.
- Is it the right build: compare `git_sha` to `git rev-parse HEAD`.
- Why a request was slow, or the page misbehaves: [run troubleshooting](jobs/run-troubleshooting.md) and [request timing](performance/request-timing.md).
- What the gate runs before a change ships: [verification](interaction/verification.md).

## Deeper reading

[Start here](start-here.md) for a first install · [architecture diagram](architecture.mmd) · [layout](layout.md) · [session view](sessions/session-view.md) · [interactive terminal](sessions/interactive-terminal.md) · [fleet scope](setup/fleet-scope.md).
