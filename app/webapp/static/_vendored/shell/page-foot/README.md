# `page-foot` — the build-identity footer

The fleet's canonical **page-foot**: a centered, quiet footer line — `Build: <sha> · YYYY-MM-DD HH:MM` — showing which build the PWA is running. This is the difference between "the tray restarted" and "the *new* build is live" (see project-scaffolding's `CLAUDE.md` "Build-identity footer" convention): a `/healthz` 200 passes on a stale process, a matching `git_sha` does not. Normalized from a shipped footer; one adopter's first feedback item was precisely a footer-format divergence from a private re-implementation of the same text — this component is that one shared function, written once.

## Files

| File | Role |
| --- | --- |
| `page-foot.css` | Visual contract — centered layout, muted text, and its own pinned type: the design.md `caption` style (system-ui, 12px, 600, line-height 1.1) with tabular numerals. Inherits nothing from the app's body or container font, and doesn't depend on external `.muted`/`.small` utility classes. |
| `page-foot.js` | ESM — `fmtBuildTime(iso)` + `buildReadoutText(sha, builtAtIso)`, the one shared text formatter so the footer string can't drift between apps. |
| `page-foot.html` | Markup skeleton to copy and adapt. |
| `restart-sheet.js` / `restart-sheet.css` | Optional restart on a tap of the readout; see "Restart from the readout". |
| `startup-update.js` | Optional startup toast, "Update available · Pull and restart"; see "Check for updates at startup". |

## How to vendor

1. Copy this `page-foot/` folder **verbatim** into your app's static dir (`app/webapp/static/_vendored/shell/page-foot/`). Do **not** edit `page-foot.css` / `page-foot.js` per-app.
2. Link the CSS and paste the skeleton as the last child of the content wrapper `<main class="app">`, outside the tab panels:
   ```html
   <link rel="stylesheet" href="/static/_vendored/shell/page-foot/page-foot.css">
   ...
   <footer class="page-foot">
     <p id="buildReadout"></p>
   </footer>
   ```
3. Wire your own version fetch (still your app's job — the endpoint is auth-gated per project-scaffolding's `/api/version` convention):
   ```js
   import { buildReadoutText } from '/static/_vendored/shell/page-foot/page-foot.js';

   async function fetchVersion() {
     try {
       const body = await jsonApi('/api/version');
       els.buildReadout.textContent = buildReadoutText(body.git_sha || 'unknown', body.built_at || '');
     } catch (_) {
       els.buildReadout.textContent = '';
     }
   }
   ```

## First-time adopter checklist

An app that has never shown a build line, or has its own, does these in order:

1. Vendor the folder verbatim (How to vendor, step 1) and add it to the app's `[vendored]` table in `.fleet.toml`.
2. Serve `GET /api/version` → `{git_sha, built_at}` (`docs/webapp/webapp-pwa-conventions.md` "Webapp PWA required surfaces"), auth-gated with loopback bypass.
3. Link `page-foot.css`; paste the skeleton as the last child of `.app`, once, outside the tab panels.
4. Fetch `/api/version` and set the `<p>` with `buildReadoutText()`; on failure leave it empty.
5. Delete the app's own build line, footer markup and CSS. A Settings "Build" row may stay.
6. Define the tokens in the table below, and keep the nav's `--nav-bottom-reserve` on `.app`; add no bottom padding for the footer.
7. Open the app on a phone-size viewport, scroll each tab to the end and confirm the footer sits fully above the bottom fade.

## Markup contract

```html
<footer class="page-foot">
  <p id="buildReadout"></p>
</footer>
```

- Lives **outside every card**, as the last child of `.app` — it's app-wide identity, not a section's content.
- **Mount contract.** One `<footer class="page-foot">` per page, holding one `<p>` that `buildReadoutText()` fills from your own `GET /api/version` fetch (`git_sha`, `built_at`). It is the last child of the content wrapper (`.app`), so it ends each tab's content. Mount it once, outside the tab panels, not per tab.
- **Position contract.** The component adds block margin only (`--space-md` above and below, `--space-xs` at the sides; a tappable readout takes more above, see "Space above a tappable readout"). It adds no bottom padding for the nav: the space that scrolls it clear of the bottom fade and the pill is the nav's `--nav-bottom-reserve` on `.app` (see `nav/README.md` "Bottom reserve and hit area"). Scrolled to the end, the footer ends a `--gap` above the fade, fully undimmed. Don't add your own bottom padding for it.
- **Type contract.** Family, weight, line-height, letter-spacing, style, case and numeral style are set by the component, so the line is the same under any app's body font. `tests/e2e/test_vendored_home_head.py` mounts it under two different body typefaces and asserts equal computed style and equal pixels. Don't set `font-*`, `letter-spacing` or `text-transform` on `.page-foot` or its `<p>`.
- The `<p>`'s text is set entirely by `buildReadoutText()`; no additional class is needed (the styling is self-contained in `page-foot.css`, not borrowed from generic `.muted`/`.small` utilities).
- Any reload-on-stale-asset logic (e.g. an asset-hash comparison that triggers one automatic reload after a deploy) is orthogonal to the footer text and stays app-specific — out of scope here.

## Restart from the readout

Optional. An app whose tray declares a restart recipe can let the owner tap the build readout and restart the app from any client that can already use it, the phone over the tailnet included. Two halves, both vendored verbatim:

| File | Role |
| --- | --- |
| `restart-sheet.js` | `initRestartSheet(opts?)`: reads `GET /api/restart`; with no targets, or no route, the readout stays plain text. Otherwise the readout becomes a button (`data-track="build.restart-open"`) opening a `modal` sheet (`data-track-view="build.restart"`, `data-surface="app.restart-sheet"`). Also exports the pure `outcome()` decision and the `POLL_INTERVAL_MS` / `RESTART_TIMEOUT_MS` cadence. |
| `restart-sheet.css` | The tappable readout (cursor, dotted underline, a 44px hit area and the room above it) and the sheet's status line and log. |
| `src/self_restart.py` | The server half (manifest key `self_restart`): `GET`/`POST /api/restart`, the detached runner and the run record. |
| `src/self_update.py` | The server's update half (manifest key `self_update`, required by `self_restart`): the check, the Pull, the package install before a restart and the terminal pull. |
| `src/safe_files/safe_body.py` | The size limit on the request bodies (manifest key `safe_body`, required by `self_restart`). |

### Server

```python
from src.runtime_data import runtime_data_dir
from src.self_restart import TRAY_RESTART, RestartTarget, restart_router

app.include_router(restart_router(
    targets=[RestartTarget("app", "Restart app", TRAY_RESTART)],
    status_dir=runtime_data_dir("my-app", create=True) / "restart",
    guard=require_auth,   # the dependency the app's other write routes use
))
```

- **Auth is the app's.** `guard` is required and has no default: the same dependency that protects the app's other write routes, so any signed-in client may restart and nobody else can. The `POST` also needs an `Origin` matching the request's host, so another site cannot post a restart from a signed-in browser.
- **Only declared targets run.** Targets are declared in code, each a fixed argv run from the checkout root; the client sends a target id, never a command. `TRAY_RESTART` is the repo's own `tray.bat --restart`, spelled `cmd.exe /c .\tray.bat --restart` because `cmd` does not search the working directory when `NoDefaultCurrentDirectoryInExePath=1`. A target with a `warning` makes the sheet ask twice and show it. The `warning` is a string or a zero-argument callable: a callable runs on every `GET /api/restart`, so a warning that depends on live state ("this ends 3 live sessions") is current. A callable that raises degrades to a generic non-empty warning, never to none. More than one target adds a picker (`data-track="build.restart-target"`).
- **The runner leaves the tray's tree.** `tray.bat --restart` kills the tray's whole tree, webapp included, so the runner starts through `cmd /c start` and is no one's child when the kill comes. It runs the recipe with the target's timeout (default 180 s) and writes `last.json` (the record) and `last.log` (the recipe's output) under `status_dir`.
- **The recipe runs from the launch spelling.** The checkout root comes from the process's own `sys.prefix`, which keeps the path spelling the tray was started from; `Path.resolve()` would replace a junctioned fleet root with its target.
- **Changed packages are installed first.** Before the recipe, the runner compares each line of the checkout's `requirements.txt` with what its `.venv` holds and hands pip only the missing or mismatched lines, while the old app still serves. The run record's `install` holds `{state, packages, reason}`: `installing` while pip runs, then `ok` (nothing to do), `installed`, `skipped` or `failed`. **A failed install (pip's error, or the 300 s limit) refuses the restart:** the recipe never runs, the run ends `failed` with no exit code, and the app that answered the tap goes on serving its old build. `install` then also names the `package` pip blames (empty when it names none) and the `recovery`, and `last.log` and `runner.log` keep pip's output. The checkout already holds the new code by then, so a restart by any other route (a `tray.bat --restart`, a reboot) starts it on the old packages: do the recovery first. A linked worktree borrows another checkout's `.venv`, so it is `skipped`. The record's timeout covers the install while it runs and starts again for the recipe. A file with a line that is not a plain requirement (`-r`, `-e`, an index option) cannot be compared, so pip gets the whole file and its answer is the check. On Windows pip renames a compiled package the old app has loaded, which can leave a `~name` folder in `site-packages`; nothing imports it. A `tray.bat --restart` typed by hand does not install: before one, run `pip install -r requirements.txt`, unless `python -m src.self_update pull` did the pull, which ends with the same install.
- **Each step is a line in the sheet while it happens.** `GET /api/restart` serves a running pull's steps as `pull_steps`, the run record carries the runner's as `steps`, a finished pull's answer keeps its own, and the page adds the restart. A step is `{id, state, text}`: `running`, `done`, `failed` (with `reason`, `recovery` and, for an install, `package`) or `unknown`, which is what a step reads when whoever ran it stopped before saying how it ended. The list shows, for example, "Pulled 2 commits, now at bbb2222.", "Installed fleet-helpers 1.3.0 → 1.4.0.", "Installing new or changed dependencies: hypercorn 0.17.3 → >=0.18…", "Restarting…", "Done, now on bbb2222.". The startup toast has room for one line, so it says the current step and, on a failure, the package, the reason and the recovery. A server without these fields leaves the sheet with its restart line and the outcomes below.
- **One run at a time.** A `POST` while a run is in flight answers `409`. A record still `running` 30 s past its timeout reads `unknown`, the runner having vanished, and frees the slot.

### Client

```html
<link rel="stylesheet" href="/static/_vendored/surfaces/modal/modal.css">
<link rel="stylesheet" href="/static/_vendored/shell/page-foot/restart-sheet.css">
```
```js
import { initRestartSheet } from '/static/_vendored/shell/page-foot/restart-sheet.js';
initRestartSheet();   // or initRestartSheet({ fetchJson: jsonApi }) when reads carry a bearer
```

`openRestartSheet()` opens the same sheet from another control, such as the `security-settings` "Restart now" after a password change. It resolves to `false`, opening nothing, when the page offers no restart.

Each time the sheet opens it re-reads `GET /api/restart` and takes the targets' labels and warnings from that answer, with the confirm button held until the read lands, so the warning shown is the one true at that moment and an adopter needs no re-read of its own. A failed re-read keeps the list the page loaded with. Targets that appear or disappear after page load are not picked up until the next load.

The sheet needs the `modal`, `button`, `icon-button` and (with a picker) `settings-group` and `row-control` stylesheets; without the last two its picker is an unstyled native select. Add `app.restart-sheet` to the app's UX surface map.

### Check for an update

The sheet also offers **Check for update** (`data-track="build.restart-check"`) when `GET /api/restart` answers `"update": true`, which `restart_router` does unless the app passes `update=False`. The sheet's check runs only when the button is tapped: no fetch at page load, on open or on a timer. The server's own once-per-start check is the next section.

- **Check** (`POST /api/restart/check`, same guard and same-origin rule as the restart; a `POST` so a prefetch can never trigger it) fetches the remote default branch (`origin/HEAD`, else `main`) and answers one state, each with its own wording:

  | State | When | Shown | Pull offered |
  | --- | --- | --- | --- |
  | `up-to-date` | nothing new on either side | "No new version, in sync." | no |
  | `behind` | the remote has new commits, the checkout none of its own | the count and up to 20 commit subjects | yes |
  | `ahead` | the checkout has commits the remote lacks | the count | no |
  | `diverged` | both have moved | both counts | no |
  | `dirty` | tracked files are changed (untracked files, such as a live config, do not count) | the waiting count | no |
  | `wrong-branch` | the checkout is on another branch, or detached | both branch names | no |
  | `unknown` | a git step failed or timed out | the reason | no |

  An unknown answer, or one the page does not recognise, is never shown as in sync.
- **Packages before the tap.** A `behind` answer also carries `packages`, the ones the remote's `requirements.txt` asks for and the `.venv` lacks, and the sheet adds "This update also installs 2 packages: fleet-helpers 1.0.0 → 1.0.1, …" (five names, then a count). When that cannot be told, `packages` is `null` with `packages_reason`, and the sheet says so rather than nothing. A linked worktree's answer has no `packages`.
- **Pull** (`POST /api/restart/pull`, `data-track="build.restart-pull"`) re-checks without fetching again and fast-forwards only a checkout that is `behind` (`git merge --ff-only`). It refuses, changing nothing, while a restart runs and while git's index lock is held (the lock is reported, never removed). A file that exists on disk and that the incoming range deletes or renames away while the remote's root `.gitignore` ignores it (a live config or a generated page the remote stops tracking) would otherwise be deleted by the merge, so the pull copies each one aside, fast-forwards and puts it back byte for byte, now untracked and ignored, and names it in `restored`; the sheet says "Kept <path> (no longer tracked)". A copy that cannot be made refuses, changing nothing; a file that cannot be put back answers `kept-aside` with the folder still holding its copy, never `pulled`. A pull answers the new short SHA; the sheet then says "Restart to run it". A pull that moves the `fleet-helpers` pin installs that one line itself and names it in `installed`, which the restart's outcome counts too. Every other answer carries `recovery`, the next step for its cause (commit or restore a local edit, switch back to the branch, wait for the lock), and the sheet and the toast add it after the reason as "To fix: …". Where the app could not finish the pull itself, the step is the same pull from a terminal, `python -m src.self_update pull` in the app's folder with its own Python, which keeps live files aside just the same. Stopping tracking of a file is a two-release change, enforced by the [untrack pull ratchet](https://github.com/ferraroroberto/project-scaffolding/blob/main/docs/ratchets/safety/untrack-pull-ratchet.md).
- Every git call runs with `GIT_OPTIONAL_LOCKS=0`, no credential prompt, no console window and a timeout (30 s for the fetch, 60 s for the merge, 10 s otherwise). One check or pull runs at a time; a second gets `409`.

### Check for updates at startup

With `update` on, `restart_router` also checks the remote **once per process start**, so an app that sat behind `main` says so without a tap. The check is the same one the sheet runs; it starts on a background thread from a startup handler the router registers (never at import, never blocking boot, never on a timer), and its answer is cached for the life of the process. A mounted sub-app or a disabled lifespan never runs router startup handlers, and with the default `start_on_read=False` the check then never runs: that is how a test or worktree copy switches it off. An app mounted that way on purpose passes `start_on_read=True` to `restart_router`, and the first startup-check read starts the check, once, and logs that it did.

- **`GET /api/restart/startup-check`** serves that answer: the check's state and counts (the table above), plus `auto_update`, `checked_at` and `target`, the declared restart target the toast runs (the first target, or `startup_target=` on `restart_router`). Until the thread records one it reads `checking`, the first read included when `start_on_read` made it start the check; `not-started` is the state before any start, and stays the answer in a copy whose startup handlers never ran without `start_on_read`. A check that crashed reads `unknown` with the reason. None of these is ever read as in sync.
- **"Update automatically"** (`GET`/`POST /api/restart/auto-update`, the vendored [`auto-update`](https://github.com/ferraroroberto/project-scaffolding/blob/main/app/webapp/static/_vendored/shell/auto-update/README.md) Settings row) is off by default. With it on and the startup check `behind`, the server runs the sheet's guarded pull at once and records its ending under `pull`: `pulled` (with the new SHA and any `restored` files, which the toast names), `refused` with the reason (a restart running, the index lock held, a live file that could not be copied aside), `kept-aside` (pulled, but a live file could not be put back) or `failed`. Any other state never pulls. **It never restarts**: only the owner's tap does.
- **The toast.** `page-foot/startup-update.js` reads the answer at boot, asking again every 3 s for up to 60 s while it says `checking`, and shows at most one toast in build-watch's shape (`div#startupUpdatePrompt.toast.build-prompt`, `role="status"`, `data-surface="app.startup-update"`):

  | Answer | Toast | Button |
  | --- | --- | --- |
  | `up-to-date`, `checking` past the wait, `not-started`, unreadable | nothing | |
  | `behind` (setting off) | "Update available" | **Pull and restart** |
  | `behind`, `pull.state` `pulled` | "Update downloaded" | **Restart** |
  | `behind` with `packages`, either case above | the same text with ", installs 2 packages" (a count; the sheet names them) | the same |
  | `behind`, `pull.state` `refused` or `failed` | "Not updated automatically. Pull refused: …" / "Pull failed: …" | none |
  | `ahead`, `diverged`, `dirty`, `wrong-branch`, `unknown`, setting **on** | "Not updated automatically." and the sheet's wording for that state | none |
  | the same states, setting off | nothing (the sheet's Check for update says it on a tap) | |

  The button (`data-track="build.startup-update"`) pulls if needed, then runs the declared target through the sheet's restart flow and its post-restart build check (`runRestart`, the outcomes below), reloading only on a confirmed restart. A target with a warning asks a second time ("Restart anyway"). A refused or failed pull is said as such and nothing restarts. The dismiss (`data-track="build.startup-dismiss"`) holds until the server checks again (a new process): the key is the answer's `checked_at` in `localStorage['fleet.startupUpdate.dismissed']`.
- **Only the declared target runs.** The toast restarts the target the server names, never one the page picks; an app with several targets (a webapp and a session host) names its webapp with `startup_target=`.

Client wiring, beside `initRestartSheet()`:

```html
<link rel="stylesheet" href="/static/_vendored/surfaces/toast/toast.css">
<link rel="stylesheet" href="/static/_vendored/shell/build-watch/build-watch.css">
```
```js
import { initStartupUpdate } from '/static/_vendored/shell/page-foot/startup-update.js';
initStartupUpdate();   // or initStartupUpdate({ fetchJson: jsonApi, postJson }) when calls carry a bearer
```

The toast is laid out by `build-watch.css` (and the `toast`, `button` and `icon-button` stylesheets), so link it even in an app that does not start the build watch. Add `app.startup-update` to the app's UX surface map, and the [`auto-update`](https://github.com/ferraroroberto/project-scaffolding/blob/main/app/webapp/static/_vendored/shell/auto-update/README.md) row to its Settings.

### Outcomes

After the `202`, the page polls `/api/version` and `/api/restart` every 1.5 s for up to 90 s. While the record says the runner is installing, the sheet shows "Installing 2 packages: …" (the startup toast only the count, "Installing 2 packages…") and the 90 s start only when that ends. `built_at` is captured at process start, so a new process shows even when the SHA did not change.

| Outcome | When | Shown |
| --- | --- | --- |
| restarted | a new `built_at`, the record says `ok`, and the served `git_sha` is the checkout's | "Restarted · Build: …", then one reload |
| restarted, packages installed | the same, and the record's `install` says `installed` | "Restarted · Build: …. Installed 2 packages.", held for 4 s, then the reload; any restart after a pull is held the same |
| refused, install failed | the run `failed` with no exit code and `install` says `failed` | "Not restarted: the app still runs its old build, <sha>.", with the failed step above it and the end of pip's output; no reload |
| restarted, install failed | only from a server older than fleet-helpers 1.5.0 | "Package install failed: <reason>; the app started on the old packages."; no reload |
| another build | restarted, but the served `git_sha` is not the checkout's | "the app serves …, not the checkout's …"; no reload |
| build not confirmed | restarted, but the checkout's commit could not be read | "the build is not confirmed"; no reload |
| failed | the record says `failed`, `timeout`, `error` or `unknown` | the reason, the exit code and the log tail; no reload |
| not confirmed | at 90 s: a new process without an `ok` record, or `ok` without a new process | "The app is back, but the restart result is not confirmed." |
| timed out | at 90 s: no new process and no `ok` | "The app did not come back in 90 s", with the PC command |

The checkout's commit is the record's `head`, which the runner reads as the recipe ends, so a checkout moved by any route (this sheet, a `git pull` on the PC, another tab) is compared as it stands. A server whose record has no `head` field leaves only the commit this sheet last pulled to compare with; an answered check or a restart on that commit drops it.
| refused | `401`/`403` or `409` on the `POST` | "Not allowed from here" / "A restart is already running" |

An unknown result is never shown as success. Pinned by `tests/unit/shell/test_restart_sheet.py` (the real module under Node), `tests/api/routers/test_self_restart.py` (the routes, every runner ending, and a runner that outlives a `taskkill /T` of its parent) and `tests/api/routers/test_self_restart_update.py` (every update state and pull refusal against a real checkout with a local bare remote).

### Adopter test notes

With the restart on, the readout is a control, and an adopter's tests see it:

- **The hit area grows upward only.** `restart-sheet.css` makes the 44px target with a `::after` that extends above the readout and never below it, so a footer flush at the window bottom (`margin-block-end: 0`) adds no page scroll and needs no `--hit-min` override. A tap-target helper that only reads a `::before` expansion does not see this `::after` one: read both (`tests/e2e/_geometry.py` `EFFECTIVE_RECT_JS` does).
- **Space above a tappable readout.** While the readout is tappable the footer's top margin is `--hit-min` + 2px − 1.1em + `--space-sm` (about 41px at the default text size, never under `--space-md`), which holds the whole upward growth, one pixel more and the downward growth of a control above (up to 8px for a 28px box), so neither target covers the other even flush, in a column with no gap. The extra pixel is for layout snapping the margin down to its 1/64px grid; an app that carries that pixel as a local rule drops it. A footer with no restart route keeps `--space-md`. The rule is `.page-foot:has(.page-foot-restart)`, so it outranks an app's plain `.page-foot` margin; an app that added a top-margin override to clear the target drops it.
- **The readout is focusable and a button.** It carries `tabindex="0"` and `role="button"`, and the closed restart sheet is a `<dialog>` in the page. A generic locator such as `dialog .detail-save-btn` or `.detail-dialog h2` also matches the closed restart dialog (a strict-mode collision), and a count of all `dialog` elements is no longer zero. Scope such locators to the dialog under test (an id or `[open]`).

## Required design tokens

| Token | Light value | Used for |
| --- | --- | --- |
| `--muted` | `#656d76` | readout text color |
| `--font-caption` | `0.75rem` | readout text size (falls back to `0.75rem`) |
| `--space-md` | `16px` | outer vertical margin, and the floor of a tappable footer's top margin (falls back to `16px`) |
| `--space-sm` | `8px` | part of a tappable footer's top margin, for the control above (falls back to `8px`) |
| `--space-xs` | `4px` | outer horizontal margin (falls back to `4px`) |
| `--ink` | `#1f2328` | restart sheet status text |
| `--danger-text` | `#a40e26` | restart sheet warning and failure text |
| `--hit-min` | `44px` | the tappable readout's touch target (falls back to `44px`) |
| `--space-sm` | `8px` | restart sheet status and log spacing (falls back to `8px`) |
| `--line` | `#d1d9e0` | the hairline between the update block and the restart |

The font family has no token: design.md names it per type style (`system-ui, -apple-system, "Segoe UI", sans-serif`), so the CSS carries it literally. An app's own `--font` is deliberately not read.

## Don't diverge

`page-foot.css` / `page-foot.js` are vendored verbatim — to change the contract (text format, styling), change it **here in `project-scaffolding`** and re-vendor downstream. In particular, don't re-implement `fmtBuildTime` per-app — that private-reimplementation drift is exactly what this component removes. If your own CSS declares the same selector this file touches (e.g. `.app`, `.card`), use longhand properties or a disjoint media condition — a shorthand property at equal specificity is decided by source order, and can silently override a rule you didn't intend to touch. Streamlit POC spikes are exempt.
