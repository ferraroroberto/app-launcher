# `google-connection` — the Google connection in Settings

Every app that holds a Google grant shows it the same way: a **Settings group "Google"** with one row per connection, each opening a detail sheet with the state, the masked account, the permissions, the last successful use and how to reconnect. The state comes from the vendored [`google_oauth`](https://github.com/ferraroroberto/project-scaffolding/blob/main/docs/shared-code/google-oauth.md) status function, so it means the same thing in every app.

## Files

| File | Role |
| --- | --- |
| `google-connection.js` | `initGoogleConnection(group, options?)` builds the rows and the sheet and returns `{refresh}`; `describeConnection(entry)` is what one state reads as. Imports `icons/icons.js` and `page-foot/page-foot.js` as siblings. |
| `google-connection.css` | The status chip and the sheet's reconnect lines. |
| `google-connection.html` | The group's markup and the binding. |
| `src/google_connection_routes.py` | The server half: `google_connection_router(connections, guard=...)` serves `GET /api/google/connection` (manifest key `google_connection_routes`). |

## How to vendor

1. Vendor `google_oauth` first and run its consent once ([`docs/shared-code/google-oauth.md`](https://github.com/ferraroroberto/project-scaffolding/blob/main/docs/shared-code/google-oauth.md)).
2. Copy `src/google_connection_routes.py` into your `src/` and this `google-connection/` folder **verbatim** into your static dir (`app/webapp/static/_vendored/access/google-connection/`). It needs the vendored `settings-group`, `card`, `modal`, `button`, `icon-button`, `page-foot` and `icons` folders beside it.
3. Declare the app's connections and mount the router behind the dependency your private routes use:
   ```python
   from src.google_connection_routes import GoogleConnection, google_connection_router
   from src.google_oauth import CALENDAR_EVENTS

   app.include_router(google_connection_router(
       [GoogleConnection(
           id="calendar",
           label="Google Calendar",
           token_path=CALENDAR_TOKEN_PATH,
           scopes=(CALENDAR_EVENTS,),
           consent_command=r".venv\Scripts\python.exe -m src.google_oauth --token data\calendar_token.json --scope calendar.events",
       )],
       guard=require_auth,
   ))
   ```
   `consent_command` is the command your README gives, with a path relative to the app's folder: it is shown on screen, so it holds no user name and no machine path.
4. Link the CSS after `settings-group.css`:
   ```html
   <link rel="stylesheet" href="/static/_vendored/access/google-connection/google-connection.css">
   ```
5. Paste the group from `google-connection.html` into your Settings page body and call `refresh()` when Settings opens. An app whose private routes need a bearer token passes its own `fetchJson`, which rejects on a non-2xx answer.
6. List `settings.google` and `settings.google-detail` in your UX surface map.

## Contract

| State | Row reads | In the sheet |
| --- | --- | --- |
| `connected` | `Connected`, a plain value | account, permissions, last used; no reconnect hint |
| `missing` | `Missing` chip, attention | the reason and the consent command |
| `expired` | `Expired` chip, danger | the reason and the consent command |
| `unknown` | `Unknown` chip, neutral | that it could not be checked, and the consent command when the app named one |

- **`unknown` is never connected.** The app unreachable, a refused or late answer, an empty list and a state this component does not know all read `Unknown`. While an answer is awaited the row reads `Checking…` and opens nothing; the previous answer is not repeated.
- **Healthy is not a chip**, as in the design system's one tone map: only an exception wears one.
- **No secret is sent or shown.** The reply carries the masked account, short scope names, the last-use time and the declared command: never a token, its path or an error's text.
- **No poll.** `refresh()` costs one live Google call per connection; call it when Settings opens.
- In the sheet the keys share one column sized to the longest, and each value starts beside its key.
- `Not known` stands for a value that could not be read, including an account the grant cannot name.
- Usage ids are constants: the rows `settings.google`, the sheet's view `settings.google`.

## Required design tokens

`--neutral-soft`, `--ink`, `--muted`, `--attention`, `--attention-text`, `--deficit`, `--danger-text`, `--radius-pill`, `--radius-md`, `--space-sm`, `--font-body-sm`, plus those of `settings-group` and `modal`.

## Don't diverge

The JS, CSS and Python are vendored verbatim; the per-app parts are the declared connections, the glyph per connection and the fetch. Change anything else **here in `project-scaffolding`** and re-vendor downstream. Streamlit POC spikes are exempt.
