# Start here: install and first run

Install the launcher on a Windows PC and start it for the first time, step by step. Each step has the exact command, what success looks like and what to do when it fails. This page is the one list of steps; the reasons and the rest of the lifecycle (update, migrate, uninstall) are in [install, update and migrate](install.md), and how the pieces fit together is in the [quick reference](quick-reference.md).

## For an agent

Asked to "install the launcher", read this page and follow it in order.

- Run the steps in a plain terminal in the folder that will hold the clone, one at a time, and stop at the first step whose success check does not hold. Read that step's failure line before retrying; never repeat a failing command unchanged.
- Run `setup.bat -WhatIf` before `setup.bat`: it lists every change and makes none.
- Never delete, overwrite or reformat an existing `config/*.json`, the `.venv` or a `webapp/certificates/` folder. Setup never does, and neither should you. A PC that already has an install is not a first install: use the update or migrate section of [install, update and migrate](install.md).
- Steps marked **You** need the person at the keyboard: a sign-in, a password they choose, a certificate switch in an admin console, a passkey. Say what is needed and wait; do not work around it and never invent a password.
- Report each step with the proof its success check names, and list the **You** steps that are still open at the end.

## Steps

### 1. Check the prerequisites

```powershell
git --version
py -3 --version
```

Success: `git` prints a version, and Python prints 3.11 or newer (`python --version` works when there is no `py` launcher).

If it fails: install Git for Windows or Python 3.11+ first. Tailscale, Node.js, the GitHub CLI (`gh`) and each coding agent's CLI are optional; later steps say what each unlocks.

### 2. Clone the repository

```powershell
git clone https://github.com/ferraroroberto/app-launcher.git
cd app-launcher
```

Success: the current folder holds `setup.bat` and `tray.bat`.

If it fails: a clone that stops on authentication is a network or account problem, not a step to skip. The repository is public, so no sign-in is needed.

### 3. Preview setup

```powershell
.\setup.bat -WhatIf
```

Success: it lists the changes it would make (create `.venv`, install `requirements.txt`, create each config from its sample) and exits 0, with nothing created.

If it fails: the message names the cause. A Python older than 3.11 is the usual one; go back to step 1.

### 4. Run setup

```powershell
.\setup.bat
```

Success: the output ends with `Setup complete` and the exit code is 0. It then lists the required items, each `ok`, and the optional features, each `available`, `off` or `unknown`. An optional feature that is `off` is not a failure.

If it fails: a required item reads `missing` or `unknown`, and the line says what to install or fix. Fix it and run `.\setup.bat` again; running it twice is safe and the second run reports `unchanged`. A settings file that does not parse is left alone and reported, and the run exits 1: repair that file by hand.

### 5. Set the sign-in password (**You**)

```powershell
.\.venv\Scripts\python.exe -m src.password set
```

It prompts twice for a password the person chooses. Success: it reports the password stored. Until then a phone cannot sign in remotely, but the PC itself can still open the launcher.

If it fails: re-run it; nothing is half-written.

### 6. Review the registries (**You**)

`config/apps.json` and `config/jobs.json` start as sample rows that point at placeholder paths. Ask the person which rows to keep, then replace or delete the rest; the Apps and Jobs tabs also edit them. The projects folder in `config/webapp_config.json` can stay empty, which means the folder beside this checkout ([config](config.md)).

Success: no row names a path the person does not recognise.

### 7. Start the launcher

```powershell
.\tray.bat
.\.venv\Scripts\python.exe -m src.launching.restart_check owner
```

`tray.bat` starts the tray icon and the webapp; it does nothing when a tray from this checkout is already running. Success: `restart_check owner` exits 0, which means this checkout is the one answering on the webapp port (8445 by default).

If it fails: `owner` exits non-zero when nothing answers yet (wait a few seconds and run it again, up to a minute) or when another checkout of the launcher holds the port. In the second case stop and tell the person; do not kill the other process. Use `.\scripts\webapp.bat` instead of `tray.bat` to run the webapp alone in a console and read its output.

### 8. Open it

Use the tray icon's menu: **Open launcher** opens the local address in the default browser.

Success: the five tabs (Coding, Apps, Jobs, Life OS, Board) draw, and the Settings gear opens Settings.

### 9. Optional: reach it from a phone (**You**)

Each of these needs the person, an account or a device of theirs:

1. **HTTPS certificate.** Tailscale installed and signed in on the PC and the phone, **DNS → HTTPS Certificates** switched on in the Tailscale admin console, then `.\.venv\Scripts\python.exe scripts\gen_tailscale_cert.py`. Success: `webapp\certificates\cert.pem` and `key.pem` exist; restart with `.\tray.bat --restart` and the address becomes `https://<host>.<tailnet>.ts.net:8445`. The README's HTTPS section has the detail.
2. **Add to the home screen.** Open the address from the tray menu's **Copy Tailscale URL** in the phone's browser and use Share → Add to Home Screen.
3. **Passkeys.** The live terminal and the Documents text are passkey-gated. Enrol one from Settings on the device that will use it; only the person can complete the prompt.
4. **Start at log on.** `.\setup.bat -Startup`, or the switch in Settings.

### 10. Optional: install the coding agents (**You** for their sign-in)

The Coding tab greys out an agent whose CLI is missing. Install the ones the person uses with [installing the agent CLIs](installing-agent-clis.md); each one's first sign-in is theirs to do.

## After the first run

- Update later with `git pull --ff-only`, then `.\tray.bat --restart`: see [install, update and migrate](install.md#update).
- Moving to another PC or reinstalling in place: [migrate](install.md#migrate).
- Something misbehaves: [run troubleshooting](run-troubleshooting.md).
