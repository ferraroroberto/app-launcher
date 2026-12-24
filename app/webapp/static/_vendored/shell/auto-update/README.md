# `auto-update` — the "Update automatically" setting

A **Settings row with a switch** that lets an app pull a new version by itself when it starts. It is **off by default**, kept **by the server** (one setting per app, not per device), and it **never restarts the app**: the page-foot startup toast offers the restart and the owner taps it. The server half is the vendored `src/self_restart.py`; the toast is page-foot's `startup-update.js`.

## Files

| File | Role |
| --- | --- |
| `auto-update.js` | `bindAutoUpdate(row, opts?)` reads `GET /api/restart/auto-update`, shows the row and saves a tap with `POST`; resolves to whether the row is shown. Imports `setSwitch` from the sibling `switch/`. |
| `auto-update.css` | Keeps the row hidden while it is (a `.settings-row` sets its own `display`). |
| `auto-update.html` | The row: a `settings-group` row with the `refresh-cw` glyph, label, hint and a `switch`, plus the one-line binding. |

## How to vendor

1. Copy this `auto-update/` folder **verbatim** into your app's static dir (`app/webapp/static/_vendored/shell/auto-update/`). Do **not** edit `auto-update.css` or `auto-update.js` per-app. It needs the vendored [`switch`](https://github.com/ferraroroberto/project-scaffolding/tree/main/app/webapp/static/_vendored/controls/switch) beside it (the JS imports `../switch/switch.js`), [`settings-group`](https://github.com/ferraroroberto/project-scaffolding/tree/main/app/webapp/static/_vendored/surfaces/settings-group) for the row's look, [`icons`](https://github.com/ferraroroberto/project-scaffolding/tree/main/app/webapp/static/_vendored/shell/icons) for the `refresh-cw` glyph, and the server's `restart_router` mounted (see the page-foot README, "Check for updates at startup").
2. Link the CSS:
   ```html
   <link rel="stylesheet" href="/static/_vendored/shell/auto-update/auto-update.css">
   ```
3. Paste the row from `auto-update.html` into a `settings-group` card in your Settings and bind it:
   ```js
   import { bindAutoUpdate } from '/static/_vendored/shell/auto-update/auto-update.js';
   bindAutoUpdate(document.getElementById('autoUpdateRow'));   // or { fetchJson, postJson } for a bearer
   ```
   Keep the row's `hidden` attribute and the `data-auto-update-toggle` / `data-auto-update-hint` attributes; labels may be translated. The switch carries `data-track="settings.auto-update"` like any other control.

## Contract

- **Off by default.** The server answers `{"enabled": false}` until it is turned on. Its default store is `settings.json` under the restart `status_dir` (the app's runtime data); an app with its own settings store passes `auto_update=` (any object with `get() -> bool` and `set(bool)`) to `restart_router`. An unreadable setting reads off.
- **The switch shows what the server kept.** A tap posts `{"enabled": <next>}`; only a `200` with a boolean `enabled` moves the switch. A refused or failed save leaves it where it was and the hint says why ("sign in first" for `401`/`403`, otherwise "the app refused it"). The `POST` needs the app's auth and a same-origin `Origin`, like the restart.
- **A hint is one line.** `.settings-row-hint` ellipsizes, and the text column is about 232px wide at 390px (roughly 38 characters), so every text the row shows stays short: a translation must too.
- **Hidden without the route.** A failed read (no route, `401`, network) keeps the row hidden, so an app that has not mounted the server half shows nothing.
- **What it changes.** Only the startup check: with the setting on and the checkout `behind`, the server pulls once at startup and the toast says "Update downloaded · Restart". A dirty, ahead, diverged, other-branch or unknown checkout is never pulled; the toast says why.

## Required design tokens

None of its own: the row borrows `settings-group`'s tokens and `switch`'s (`--control-border`, `--toggle-knob`, `--accent-fill`), so light and dark follow the theme.

## Don't diverge

`auto-update.css` / `auto-update.js` are vendored verbatim: change the contract **here in `project-scaffolding`** and re-vendor downstream. Streamlit POC spikes are exempt.
