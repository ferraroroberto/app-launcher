# Package sync

Package sync moves every repo that pins a versioned fleet package to a new release from one place, the **Packages** card on the Code tab. Each repo's own gate decides, and nothing restarts without your tap. The table in `src/package_sync/pins.py` lists the packages:

| Package | Read by | Settings table | Running app |
|---|---|---|---|
| `fleet-ratchets` | the repo's gate only | `[ratchets_update]` | never looked at: no restart needed |
| `fleet-helpers` | the running app | `[helpers_update]` | a merged move offers a restart |

## The card

The **Packages** card, after Projects and closed by default, reads when it opens and on **Refresh**, which reads the release sources again. Each source has one line with its latest release, or why it could not be read. Each row is one project folder and one package it pins: the pinned and latest version, a chip (patch, minor or major behind, up to date, or version unknown), and the update bot's open pull request with a link. A row that is behind also says who merges its move: **merges itself** (auto-merge is on and it is a patch or a minor, with an **auto-merge** chip) or **needs your OK** (or auto-merge unknown). An up-to-date row shows only its versions and its chip. A row whose last merged move ended at the version it pins now offers **Revert to** the version it came from.

The pull requests come from the Board's GitHub cache. One to a version the repo already pins, or is past, is superseded and not shown. "No bump PR" is said only when that cache is fresh, complete and covers the repo's owner; otherwise the row says why it is unknown.

Two buttons open the plan, every row with what a run will do:

- **Sync packages** merges a passing patch or minor where auto-merge is on; every other pass waits for you.
- **Update all** merges every passing move, majors included, whatever the repo's auto-merge says: its confirm is your OK for all of them. It is off when nothing is behind.

One confirm starts the run on the server. The sheet shows each finished repo with its result and reason; it can be closed, and the run goes on. While a run is out the card's heading counts it (**Syncing 2 of 5**) and its button reopens the sheet. When it ends with the sheet closed, a toast gives the totals with **Report** to reopen it. Starting a run is passkey-gated: a run commits, installs, runs gates and pushes with this computer's git sign-in.

## Which repos

Every git checkout under the projects folder (linked worktrees are left out) whose requirements file holds a release pin line such as:

```
fleet-ratchets @ https://github.com/ferraroroberto/project-scaffolding/releases/download/ratchets-v1.0.0/fleet_ratchets-1.0.0-py3-none-any.whl
```

The release list is the source repo's `<tag prefix><X.Y.Z>` tags, read with `git ls-remote`. Each repo's settings for a package come from that package's table in its `.fleet.toml`, the table project-scaffolding's update bot reads, so one reviewed switch decides both:

| Key | Default | Meaning |
|---|---|---|
| `auto_merge` | `false` | a passing patch or minor merges itself; a major only under **Update all** |
| `requirements` | `requirements.txt` | the file holding the pin line |
| `source` | the package's own repo | where the release tags are read (a URL or a local folder) |
| `base` | the repo's default branch | the branch the move starts from and merges into |
| `gate` | see below | the gate command; `{python}` is the repo's `.venv` interpreter |
| `gate_timeout` | `3600` | seconds before the gate is reported unknown |

With no `gate` set, a repo with `scripts/verify-before-ship.ps1` runs that. Any other runs `{python} -m fleet_ratchets.run_ratchets` for `fleet-ratchets`, and is skipped for `fleet-helpers`, which the ratchets do not exercise. A table that cannot be read leaves the row listed with auto-merge unknown and the reason, and nothing merges itself.

## What a run does to one repo

The repos run one at a time, in the repo's own checkout:

1. **Preflight.** The checkout is clean (untracked files count), on its base branch, and every live session in it (the session host's list) is idle: its turn ended with nothing running and no question, permission or plan waiting, as the Board reads it. A session mid-turn skips the repo as busy. A check that cannot be made (no session list, an unknown turn state, no process table for a runtime package) skips it too. A served app does not skip the repo.
2. **Waiting moves.** A repo is skipped when the update bot's branch for the target (`ratchets-bump/v<X.Y.Z>`, `helpers-bump/v<X.Y.Z>`) is already on its `origin`, when `origin` cannot be read, or when `package-sync/<package>-v<version>` is already there from an earlier run. Each is a move that waits for you. **Update all** moves the repo anyway: it does not look for the bot's branch, and it cuts an earlier run's branch again when that holds only the pin commit. A branch with anything else on it is skipped, never overwritten.
3. **Pin.** The branch is cut off the base and the one pin line moves and is committed. A commit that is refused (a hook, no git identity) leaves nothing behind.
4. **Install.** The pin is installed into the repo's own `.venv`.
5. **Gate.** Exit 0 passes; exit 3 or a timeout is unknown, never a pass; anything else fails, and the result names the first line of the gate's output that reports a failure and lists its failing checks (below). The full output is kept in the runtime data root under `package-sync-logs/`.
6. **Merge.** A pass merges only where `auto_merge` is on and the move is a patch or a minor, or under **Update all** for every move of a repo whose settings could be read. The branch is pushed onto the base at `origin` (never forced) when the repo has one, then the local base is fast-forwarded. A pass that may not merge waits for you on its local branch. A checkout that someone moved while the gate ran is not merged, and a session mid-turn at merge time leaves the passing branch for you.
7. **Superseded pull requests.** Whatever the move's result, the update bot's open pull requests to a version at or below the pin on GitHub's base branch are closed with a "superseded by vX.Y.Z" comment, read back, and their branches deleted (never by force-push). Only the bot's own branch names, in the repo itself and aimed at its base, in repos of the configured GitHub owner. A close that could not be confirmed is reported unknown on the repo's result, never as closed. A revert closes none.

Whatever the result, the checkout ends on its base branch (unless someone switched it to a third branch, which is left alone), and a `.venv` left on the new version by a move that did not merge is put back to the base's pin.

## Restart

A merged move of a runtime package, where a Python process started from the checkout is running, says so on its result and offers **Restart…**:

- **This app** opens its own restart sheet: the app (default), the app and the session host, or neither.
- **Another repo with `tray.bat`** (Windows) asks once, installs its requirements into its `.venv`, then runs `tray.bat --restart`. A failed install refuses the restart. Cancel means not now.
- **Anything else** is named in the reason for you to restart yourself.

Restarting is passkey-gated. The offer lasts as long as the last run's report.

## A failed move

A failed row that kept its branch lists **Failing checks**, folded: the gate's own summary lines (check, rule, file and line, count, or a failing test's name), or the install's error. A finding's message is left out, since it can quote the file, and local paths are removed. A failure whose lines could not be read says **failure detail unknown**.

- **Copy fix prompt** puts a self-contained prompt on the clipboard: the repo, the kept branch, the version bump, the failing checks, and the ask to fix the code on that branch until the gate passes, never by growing a baseline, then merge.
- **Send to chief** files that prompt as a `bug` issue on the repo, one per bump (an open issue with the same title is used again), and publishes a `fix-filed` event to the chief mailbox so the chief queues it. It is passkey-gated, and only the canonical webapp writes the mailbox; otherwise the toast says the chief was not told.

Both last as long as the last run's report.

## Results

| Case | Result | Branch |
|---|---|---|
| already on the target | current | none |
| dirty checkout, another branch, a session mid-turn, a move already waiting, or a check that could not be made | skipped, with the reason | none |
| `fleet-helpers` with no gate to exercise it | skipped | none |
| target version not among the source's releases | failed | none |
| the pin could not be committed | failed, nothing changed | none |
| install failed, or gate failed | failed, naming the failing line | kept |
| gate exit 3 or timed out, or the checkout changed while it ran | unknown | kept |
| pin newer than every release | unknown, not moved | none |
| passing major or auto-merge off, under Sync packages | open: needs your OK | kept |
| auto-merge unknown, or `origin` refused the push | open: needs your OK | kept |
| passing patch or minor, auto-merge on | merged | removed |
| passing move under Update all, majors included | merged | removed |
| a release source does not answer | unknown, not run, for every repo that reads that source; a run with nothing left to run reports it stopped early | none |

## Revert, journal and log

**Revert to** on a row runs the same steps for that repo alone, with the version its last merged move came from as the target. Every repo a run reaches adds one line to `package-sync-journal.jsonl` in the runtime data root, which is where that version is found, so a repo moved by hand has nothing to revert to. The webapp log carries one line per repo as well.
