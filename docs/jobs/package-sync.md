# Package sync

Package sync moves every repo that pins a versioned fleet package to a new release from one place, the **Packages** card on the Code tab. Each repo's own gate decides. A run restarts nothing without your tap; a merged runtime bump then goes live on its own (below). The table in `src/package_sync/pins.py` lists the packages:

| Package | Read by | Settings table | Running app |
|---|---|---|---|
| `fleet-ratchets` | the repo's gate only | `[ratchets_update]` | never looked at: no restart needed |
| `fleet-helpers` | the running app | `[helpers_update]` | a merged move offers a restart |

## The card

The **Packages** card, after Projects and closed by default, reads when it opens and on **Refresh** (check for new versions), which reads the release sources again. Each package has one line with its latest release, or why it could not be read. A package that no project on this computer pins keeps its line and says so: the rows come from this computer's own checkouts, so a computer with older checkouts can show fewer of them. The package lines sit under **Package sources**, marked with an icon. The repo rows are split into **In this update** and **Not in this update**, each heading counting its rows. Each row is one project folder and one package it uses: the version it is on, one chip (**up to date**, **behind: 1.0.1 to 1.1.0**, **local checkout behind origin** or version unknown), and the update bot's open pull request with a link. After a run the row also says how it ended while that still describes it: **updated**, **gate failed** (with the failing checks and the fix hand-off below), **skipped:** and why, or not merged, failed or unknown and why. A row whose last merged move ended at the version it is on offers **Revert to** the version it came from.

While a checkout's base is behind its `origin` (as last fetched; the card does not fetch), the row shows origin's pin and the one the checkout still has. If origin is already on the latest release the row reads **local checkout behind origin** and is not part of an update; **Sync all** on the Projects card pulls it.

The pull requests come from the Board's GitHub cache. One to a version the repo already pins, or is past, is superseded and not shown. "No bump PR" is said only when that cache is fresh, complete and covers the repo's owner; otherwise the row says why it is unknown.

A row that is behind also has an update button (the up arrow). It asks once, then moves only that package in only that repo, through the same run, gate, merge, journal and sheet as a full update; a repo that pins both packages keeps the other pin. While a run is going the tap is refused with a message, never queued. In the API, `POST /api/package-sync/run` takes `{"pairs": [{"id", "package"}]}` for this, and refuses a pair it does not list.

**Update** (with the number of package moves it would make) opens the plan. The sheet has the same three sections as the card. A **move** is one package in one repo, so a repo pinning both counts twice. **In this update** holds the moves, in run order. **Not in this update** holds every other pin with its reason: already on the release, skipped, version unknown, or not part of this run (a revert or a retry). A move that the run skips drops out of the first section, and the progress count drops with it. The plan, the run and the report name each move the same way: repo, package, versions. A passing move of a release with a changelog entry merges, majors included; any other stays on its branch and changes nothing on the base.

One confirm starts the run on the server. The sheet shows each finished repo with its result and reason and the repo in progress, with the step it is on (cutting the branch, installing, running its gate, merging, closing superseded pull requests, putting its `.venv` back) and how long that step has run; it can be closed, and the run goes on. The report's **In this update** section opens with totals for the moves and puts what needs you first: failed, unknown, not merged, then updated, whose totals are folded. Skipped and up-to-date pins are under **Not in this update** with their reasons. An unknown result also has a **Next:** line with the one thing to do about it. While a run is out the card's heading counts it (**Updating 2 of 5 moves**) and its button reopens the sheet. When it ends with the sheet closed, a toast gives the totals with **Report** to reopen it. Starting a run is passkey-gated: a run commits, installs, runs gates and pushes with this computer's git sign-in. A disposable test instance sets `LAUNCHER_PACKAGE_SYNC_READ_ONLY=1`, which answers 403 to every package sync write, because the folders it lists can be real checkouts.

## Which repos

Every git checkout under the projects folder (linked worktrees are left out) whose requirements file holds a release pin line such as:

```
fleet-ratchets @ https://github.com/ferraroroberto/project-scaffolding/releases/download/ratchets-v1.0.0/fleet_ratchets-1.0.0-py3-none-any.whl
```

The release list is the source repo's `<tag prefix><X.Y.Z>` tags, read with `git ls-remote`. Each repo's settings for a package come from that package's table in its `.fleet.toml`, the table project-scaffolding's update bot reads:

| Key | Default | Meaning |
|---|---|---|
| `requirements` | `requirements.txt` | the file holding the pin line |
| `source` | the package's own repo | where the release tags are read (a URL or a local folder) |
| `base` | the repo's default branch | the branch the move starts from and merges into |
| `restart_confirm` | `false` | `true`: a merged runtime bump is never restarted on its own |
| `gate` | see below | the gate command; `{python}` is the repo's `.venv` interpreter |
| `gate_timeout` | `3600` | seconds before the gate is reported unknown |

With no `gate` set, a repo with `scripts/verify-before-ship.ps1` runs that. Any other runs `{python} -m fleet_ratchets.run_ratchets` for `fleet-ratchets`, and is skipped for `fleet-helpers`, which the ratchets do not exercise. A table that cannot be read leaves the row listed with the reason, and a run skips the repo: its gate and base branch would be guesses.

## What a run does to one repo

The repos run one at a time, in the repo's own checkout:

1. **Preflight.** The checkout is clean (untracked files count), on its base branch, and every live session in it (the session host's list) is idle: its turn ended with nothing running and no question, permission or plan waiting, as the Board reads it. A session mid-turn skips the repo as busy. A check that cannot be made (no session list, an unknown turn state, no process table for a runtime package) skips it too. A served app does not skip the repo.
2. **Settings, origin and earlier branches.** A repo whose settings table cannot be read is skipped. With an `origin`, the base is fetched. When the local base is behind it and origin already pins the target (or, on a move forward, a newer version), the repo is current and no branch is cut. Otherwise a base that is only behind is fast-forwarded (keeping any live file the incoming commits untrack); one with commits of its own, or an `origin` that cannot be fetched, skips the repo. A `package-sync/<package>-v<version>` branch from an earlier run is cut again when it holds only that run's pin commit; a branch with anything else on it is skipped, never overwritten. The update bot's own branch for the version does not hold the move back.
3. **Pin.** The branch is cut off the base and the one pin line moves and is committed. A commit that is refused (a hook, no git identity) leaves nothing behind.
4. **Install.** The pin is installed into the repo's own `.venv`.
5. **Gate.** Exit 0 passes; exit 3 or a timeout is unknown, never a pass, and runs once more (below); anything else fails, and the result names the first line of the gate's output that reports a failure and lists its failing checks (below). The full output is kept in the runtime data root under `package-sync-logs/`.
6. **Merge.** `merge_decision` from `fleet_ratchets`, the one rule the update bot also uses, decides: the gate passed and the release's changelog has its entry, majors included. The entry is read from the release's tag; one that cannot be read is unknown and nothing merges. The branch is pushed onto the base at `origin` (never forced) when the repo has one, then the local base is fast-forwarded. A checkout that someone moved while the gate ran is not merged, and a session mid-turn at merge time, or an `origin` that refuses the push, leaves the passing branch in place.
7. **Superseded pull requests.** Whatever the move's result, the update bot's open pull requests to a version at or below the pin on GitHub's base branch are closed with a "superseded by vX.Y.Z" comment, read back, and their branches deleted (never by force-push). Only the bot's own branch names, in the repo itself and aimed at its base, in repos of the configured GitHub owner. A close that could not be confirmed is reported unknown on the repo's result, never as closed. A revert closes none.

Whatever the result, the checkout ends on its base branch (unless someone switched it to a third branch, which is left alone), and a `.venv` left on the new version by a move that did not merge is put back to the base's pin.

### An unknown gate

A gate that exits 3 or times out runs once more on the same branch, and a pass then merges as normal. The second run waits up to 10 minutes for the computer's CPU level (the page header's) to be normal, and does not happen when that level stays high or cannot be read, when the checkout changed, or when a session in it is mid-turn. A failed gate is an answer and is never run again. The second run's output is kept beside the first, with `-retry` in its name.

A result still unknown names its cause (the time limit and the stage it was in, or the gate's own last line that says what could not be established), whether the gate ran twice, and the next step.

### Retry skipped

When a run skipped anything, the report's button is **Retry skipped (N)**. It runs only those repo and package pairs and keeps the other results in the report. A repo whose session is mid-turn is taken once that turn ends; after 10 minutes with none becoming free, the rest are skipped again. It never moves a repo under a working session. It is passkey-gated.

## Going live

A merge moves the pin on the base and nothing else: the checkout, its `.venv` and the running app keep the old release. For a runtime package the card shows all three (the pin on the base, the release installed in the `.venv`, the commit the running app serves). A row is live only when each is read and agrees, and the app started after the install. Anything unread is **live unknown**, never up to date.

A repo with no port that answers is judged by its Python processes. One started before the install, and still running, may hold the old release, so the row is behind and the restart is yours. Ones started since (short helper scripts, or an app already restarted) import the new release, so they do not hold the row back.

With **Go live automatically** on (the default), the canonical webapp checks every 15 minutes, whoever merged the bump. A repo that is behind goes through the run's preflight (clean checkout on its base, no session mid-turn), a guarded fast-forward, `pip install -r` into its `.venv`, then its own `tray.bat --restart`, which passes only when a new process serves the checkout's commit (`src/restart_check.py`). This app restarts itself the same way, detached, and last.

| Case | What happens |
|---|---|
| dirty, off its base, diverged, or a session mid-turn | skipped with the reason, tried again at the next check |
| `restart_confirm = true` in the repo's `[helpers_update]` table | left to you |
| app not running | pulled and installed; nothing to restart |
| a running app with no `tray.bat`, no declared port, or not on Windows | installed; you restart it |
| install failed, or the restart did not serve the new commit | not tried again for that pin; a restart also sends a Telegram alert naming the bump |
| restarted and confirmed, yet still read as behind | not restarted again for that pin; the row keeps the reading |

The app's port and version path come from the repo's `.fleet.toml` (`[install.endpoint]`, else `port` and `/api/version`). Every attempt is journalled. A run started while a bump is going live is refused.

## Restart

With **Go live automatically** off, a merged move of a runtime package, where a Python process started from the checkout is running, says so on its result and offers **Restart…**:

- **This app** opens its own restart sheet: the app (default), the app and the session host, or neither.
- **Another repo with `tray.bat`** (Windows) asks once, installs its requirements into its `.venv`, then runs `tray.bat --restart`. A failed install refuses the restart. Cancel means not now.
- **Anything else** is named in the reason for you to restart yourself.

Restarting is passkey-gated. The offer lasts as long as the last run's report.

## A move to hand off

A failed row that kept its branch lists **Failing checks**, folded: the gate's own summary lines (check, rule, file and line, count, or a failing test's name), or the install's error. A finding's message is left out, since it can quote the file, and local paths are removed. A failure whose lines could not be read says **failure detail unknown**.

An unknown row that kept its branch offers the same two buttons; its prompt names the cause and the next step in place of the failing checks.

- **Copy fix prompt** puts a self-contained prompt on the clipboard: the repo, the kept branch, the version bump, the failing checks, and the ask to fix the code on that branch until the gate passes, never by growing a baseline, then merge.
- **Send to chief** files that prompt as a `bug` issue on the repo, one per bump (an open issue with the same title is used again), and publishes a `fix-filed` event to the chief mailbox so the chief queues it. It is passkey-gated, and only the canonical webapp writes the mailbox; otherwise the toast says the chief was not told.

Both last as long as the last run's report.

## Results

| Case | Result | Branch |
|---|---|---|
| already on the target | current | none |
| origin already has the target and the local base is behind | current | none |
| local base behind origin and it could not be fast-forwarded, or `origin` could not be fetched | skipped, with the reason | none |
| dirty checkout, another branch, a session mid-turn, settings that cannot be read, a branch holding other work, or a check that could not be made | skipped, with the reason | none |
| `fleet-helpers` with no gate to exercise it | skipped | none |
| target version not among the source's releases | failed | none |
| the pin could not be committed | failed, nothing changed | none |
| install failed, or gate failed | failed, naming the failing line | kept |
| gate exit 3 or timed out (twice, where a second run was safe), or the checkout changed while it ran | unknown, with the cause and the next step | kept |
| pin newer than every release | unknown, not moved | none |
| passed, but the release has no changelog entry | not merged, with the reason | kept |
| passed, but the release's changelog entry could not be read | unknown, with the next step | kept |
| passed, but a session went mid-turn or the push or local merge was refused | not merged, with the reason | kept |
| any other passing move whose release has its entry, majors included | updated (merged) | removed |
| a release source does not answer | unknown, not run, for every repo that reads that source; a run with nothing left to run reports it stopped early | none |

## Revert, journal and log

**Revert to** on a row runs the same steps for that repo alone, with the version its last merged move came from as the target. Every repo a run reaches adds one line to `package-sync-journal.jsonl` in the runtime data root, which is where that version is found, so a repo moved by hand has nothing to revert to. The webapp log carries one line per repo as well.
