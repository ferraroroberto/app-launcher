# Start here: install and run the launcher

This page takes the launcher from a fresh clone to a running app on a Windows PC, one step at a time. Each step has a command, a check that it worked, and what to do if it did not. How the app works once it runs: [quick-reference.md](quick-reference.md). Updating, moving to another PC and uninstalling: [install.md](install.md).

## 1. Check the prerequisites

You need Windows 10 or 11, `git` and Python 3.11 or newer. Tailscale, Node.js, the GitHub CLI (`gh`) and each coding agent's CLI are optional; later steps say what each unlocks.

```powershell
git --version
py -3 --version
```

- **Check:** both print a version, and Python is 3.11 or newer (`python --version` works when there is no `py` launcher).
- **If it fails:** install Git for Windows or Python 3.11+, open a new terminal and run the check again.

## 2. Clone the repository

```powershell
git clone https://github.com/ferraroroberto/app-launcher.git
cd app-launcher
```

- **Check:** the current folder holds `setup.bat` and `tray.bat`.
- **If it fails:** a clone that stops on authentication is a network or account problem, not a step to skip. The repository is public, so no sign-in is needed.

## 3. Preview setup

```powershell
.\setup.bat -WhatIf
```

- **Check:** it lists the changes it would make (create `.venv`, install `requirements.txt`, create each config from its sample), exits 0 and creates nothing.
- **If it fails:** the message names the cause. A Python older than 3.11 is the usual one; go back to step 1.

## 4. Run setup

```powershell
.\setup.bat
```

- **Check:** the output ends with `Setup complete` and the exit code is 0. It then lists the required items, each `ok`, and the optional features, each `available`, `off` or `unknown`. An optional feature that is `off` is not a failure.
- **If it fails:** a required item reads `missing` or `unknown`, and the line says what to install or fix. Fix it and run `.\setup.bat` again; running it twice is safe and the second run reports `unchanged`. A settings file that does not parse is left alone and reported, and the run exits 1: repair that file by hand.

## 5. Set the sign-in password (human)

```powershell
.\.venv\Scripts\python.exe -m src.password set
```

It prompts twice for a password the person chooses; an agent never picks one. Until it is set a phone cannot sign in remotely, but the PC itself can still open the launcher.

- **Check:** the command reports the password stored.
- **If it fails:** run it again; nothing is half-written.

## 6. Review the registries (human)

`config/apps.json` and `config/jobs.json` start as sample rows that point at placeholder paths. Ask the person which rows to keep, then replace or delete the rest; the Apps and Jobs tabs also edit them. The projects folder in `config/webapp_config.json` can stay empty, which means the folder beside this checkout ([config](setup/config.md)).

- **Check:** no row names a path the person does not recognise.
- **If it fails:** a row the person cannot place is theirs to keep or delete; leave it and say so in the report rather than guessing.

## 7. Start the launcher

```powershell
.\tray.bat
.\.venv\Scripts\python.exe -m src.launching.restart_check owner
```

`tray.bat` starts the tray icon and the webapp; it does nothing when a tray from this checkout is already running.

- **Check:** `restart_check owner` exits 0, which means this checkout is the one answering on the webapp port (8445 by default).
- **If it fails:** `owner` exits non-zero when nothing answers yet (wait a few seconds and run it again, up to a minute) or when another checkout of the launcher holds the port. In the second case stop and tell the person; do not kill the other process. Use `.\scripts\webapp.bat` instead of `tray.bat` to run the webapp alone in a console and read its output.

## 8. Open it

Use the tray icon's menu: **Open launcher** opens the local address in the default browser.

- **Check:** the five tabs (Coding, Apps, Jobs, Life OS, Board) draw, and the Settings gear opens Settings.
- **If it fails:** the page stays blank or the tab does not open: read [run troubleshooting](jobs/run-troubleshooting.md), and confirm step 7's check still holds.

## 9. Optional: reach it from a phone (human)

Each of these needs the person, an account or a device of theirs:

1. **HTTPS certificate.** Tailscale installed and signed in on the PC and the phone, **DNS → HTTPS Certificates** switched on in the Tailscale admin console, then `.\.venv\Scripts\python.exe scripts\gen_tailscale_cert.py`. Restart with `.\tray.bat --restart` and the address becomes `https://<host>.<tailnet>.ts.net:8445`. The README's HTTPS section has the detail.
2. **Add to the home screen.** Open the address from the tray menu's **Copy Tailscale URL** in the phone's browser and use Share → Add to Home Screen.
3. **Passkeys.** The live terminal and the Documents text are passkey-gated. Enrol one from Settings on the device that will use it; only the person can complete the prompt.
4. **Start at log on.** `.\setup.bat -Startup`, or the switch in Settings.

- **Check:** `webapp\certificates\cert.pem` and `key.pem` exist, and the phone opens the tailnet address without a certificate warning.
- **If it fails:** no certificate files means the Tailscale HTTPS switch is off or the PC is not signed in to Tailscale; fix that in the admin console and run the script again.

## 10. Optional: install the coding agents (human for their sign-in)

The Coding tab greys out an agent whose CLI is missing. Install the ones the person uses with [installing the agent CLIs](setup/installing-agent-clis.md); each one's first sign-in is theirs to do.

- **Check:** the agent is no longer greyed out in the Coding tab.
- **If it fails:** the agent's CLI is not on `PATH` for the account that runs the launcher; the agent page names how to verify it.

## Next

- How the launcher works behind the screens: [quick-reference.md](quick-reference.md).
- Update later with `git pull --ff-only`, then `.\tray.bat --restart`: see [install, update and migrate](install.md#update).
- Moving to another PC or reinstalling in place: [migrate](install.md#migrate).
- Something misbehaves: [run troubleshooting](jobs/run-troubleshooting.md).

## For an agent

Asked to "install the launcher", read this page and work the steps in order, in a plain terminal in the folder that will hold the clone. Run each step's check before the next one, and stop at the first step whose check does not hold; read its failure line before retrying and never repeat a failing command unchanged.

- Run `setup.bat -WhatIf` before `setup.bat`: it lists every change and makes none.
- Never delete, overwrite or reformat an existing `config/*.json`, the `.venv` or a `webapp/certificates/` folder. Setup never does, and neither should you. A PC that already has an install is not a first install: use the update or migrate section of [install, update and migrate](install.md).
- Stop and ask the person at every step marked **human**: step 5 (sign-in password), step 6 (which registry rows to keep), step 9 (certificate switch, phone, passkeys) and the sign-in part of step 10. Never invent a password, never work around a prompt, and never delete a file to get past a failed step.
- Report each step with the proof its check names, and list the **human** steps still open at the end.
