# `security-settings` — the Security group and its Set password sheet

The fleet's one place to change an app's password: a **Security** group in Settings, in the same place in every app, whose **Password** row shows whether a password is stored (Set, or Not set in the attention tone) and opens a **Set password** sheet. The owner types the new password twice and saves; the sheet then says when the new password applies and, when the app needs a restart for it, offers **Restart now** through the app's own declared restart. Built on [`settings-group`](https://github.com/ferraroroberto/project-scaffolding/tree/main/app/webapp/static/_vendored/surfaces/settings-group), [`modal`](https://github.com/ferraroroberto/project-scaffolding/tree/main/app/webapp/static/_vendored/surfaces/modal), [`button`](https://github.com/ferraroroberto/project-scaffolding/tree/main/app/webapp/static/_vendored/controls/button) and [`select-native`](https://github.com/ferraroroberto/project-scaffolding/tree/main/app/webapp/static/_vendored/controls/select-native), with its default fetchers from [`page-foot`](https://github.com/ferraroroberto/project-scaffolding/tree/main/app/webapp/static/_vendored/shell/page-foot)'s `restart-sheet.js`, which must sit beside it. The group is also where the app's other security rows go (remote access, tokens).

It replaces running `python -m src.password set` in a terminal for everyday use. The script stays as the fallback: both write the same hash file through `src/password.py`, so each accepts what the other set.

The conventions ratchet's `password-input-vendored` rule ([docs/ratchets/code/conventions-ratchet.md](https://github.com/ferraroroberto/project-scaffolding/blob/main/docs/ratchets/code/conventions-ratchet.md)) allows a password input only in this folder and in `_vendored/access/sign-in/`.

## Files

| File | Role |
| --- | --- |
| `security-settings.js` | `bindSecuritySettings(row, opts)`: reads the route into the row's value, builds the sheet once (a direct `<body>` child), checks the length and that the two entries match before any request, posts `{password}`, maps each refusal to its fixed message, shows the busy state and the outcome. Also exports the pure `refusalText(answer)` and `savedText(restartNeeded, tokenCreated)`. |
| `security-settings.css` | What the sheet adds to the settings-group detail sheet: the hint line, one label column shared by both field rows, the minimum-length line, the error line and the stacked footer. Tokens only. |
| `security-settings.html` | The group skeleton to paste into the Settings page: the label, the card and the Password row. |
| `src/security_routes.py` | The server half (manifest key `security_routes`, which requires `password` and `safe_body`): `GET`/`POST /api/security/password`. |

## How to vendor

1. Copy this `security-settings/` folder **verbatim** into the app's static dir, and `src/security_routes.py` into its `src/` beside `src/password.py` and `src/safe_files/safe_body.py`. Declare both in the app's `[vendored]` table (manifest keys `security-settings` and `security_routes`).
2. Mount the route behind the dependency the app's other write routes use. `restart_needed` is the app's answer to "does a new password need a restart here"; for an app on `src/remote_bind.py` it is whether the app started on loopback for want of a password:
   ```python
   from src import remote_bind
   from src.security_routes import security_router

   app.include_router(security_router(
       guard=require_auth,
       restart_needed=lambda: bind.state == remote_bind.STATE_NO_PASSWORD,
       legacy=lambda: cfg.auth_password,   # omit when the app has no old plaintext password
       # Only when sign-in from another device also needs an access token:
       read_access_token=lambda: cfg.auth_token,
       store_access_token=save_token,      # persists it and updates the running app's config
   ))
   ```
3. Link the CSS with its companions, and keep `i-lock`, `i-chevron-right` and `i-x` in the app's icons sprite:
   ```html
   <link rel="stylesheet" href="/static/_vendored/controls/select-native/select-native.css">
   <link rel="stylesheet" href="/static/_vendored/controls/button/button.css">
   <link rel="stylesheet" href="/static/_vendored/surfaces/modal/modal.css">
   <link rel="stylesheet" href="/static/_vendored/surfaces/settings-group/settings-group.css">
   <link rel="stylesheet" href="/static/_vendored/access/security-settings/security-settings.css">
   ```
4. Paste `security-settings.html` into the Settings page as its own group, move the app's existing security rows (remote access, tokens) into it, and bind the row with the app's authorized fetchers and its restart:
   ```js
   import { bindSecuritySettings } from '/static/_vendored/access/security-settings/security-settings.js';
   import { openRestartSheet } from '/static/_vendored/shell/page-foot/restart-sheet.js';

   bindSecuritySettings(document.getElementById('securityPasswordRow'), {
     fetchJson: jsonApi,          // the app's GET that sends its token; throws on failure
     postJson: postApi,           // the app's POST, resolving {status, body}
     restart: openRestartSheet,   // page-foot's restart sheet; omit if the app has none
   });
   ```
5. Add `shared.security` and `shared.set-password` to the app's UX surface map. Keep `scripts/set_password.py` or `python -m src.password set` in the README as the fallback.

## API

`bindSecuritySettings(row, opts)` → `Promise<boolean | null>`: whether a password is stored, `null` when the route could not be read (the row then reads Unknown and still opens the sheet).

| Option | Default | What |
| --- | --- | --- |
| `endpoint` | `/api/security/password` | The app's route. |
| `fetchJson(url)` | same-origin `fetch` | The app's authorized `GET`; throws on a non-2xx. |
| `postJson(url, body)` | same-origin `fetch` | The app's authorized `POST`; resolves `{status, body}`. |
| `restart()` | none | Opens the app's own restart. Without it, a needed restart is described and only Done is offered. |

Nothing else is configurable: the title, the labels, the messages and the markup are the contract.

## Behaviour

- **Opens** with `showModal()`, focused on the New password field, both fields empty. The × and Esc close it, except while a save is pending. Closing it, by any path, clears both fields.
- **Both fields share one width.** The labels sit in one fixed column, never wrapped, and each input fills the rest of its row, at phone and desktop widths.
- **The minimum is 8 characters.** A line under the New password field says so and the field carries `minlength`. A shorter entry is refused before any request, with that field selected; the server enforces the same floor.
- **Save** stays disabled until both fields have text. Entries that differ are refused before any request, with the Confirm field selected. While the request is pending Save reads "Saving…", is disabled with `aria-busy="true"`, and both fields are read-only.
- **Errors** are one line of `danger-text` under the fields (`role="alert"`). The server's own `detail` text is never shown:

| Server reply | Message |
| --- | --- |
| the new password is under 8 characters (no request) | The password must be at least 8 characters |
| the two entries differ (no request) | The two passwords differ |
| `401` or `403` | Sign in again to change the password |
| `422` | The app refused this password |
| no reply (the request failed) | Can't reach the app |
| any other status, or `200` without `restart_needed` | Not saved (HTTP *status*) |

- **After a save** the fields go away, the title reads "Password saved", the row reads Set, and the sheet says what is true for this app:
  - `restart_needed: false`: "Sign-ins use the new password from now on." and **Done**.
  - `restart_needed: true`: "The new password takes effect when the app restarts. Until then, nothing changes." with **Restart now** (opens the app's restart sheet, which asks before it runs) and **Later**; with no `restart` option, **Done** alone.
  - `access_token_created: true` adds "Sign-in from other devices is set up too." to either line.

## Server side — `src/security_routes.py`

| Route | Answer |
| --- | --- |
| `GET /api/security/password` | `{"configured": bool}`: a hash is stored, or the app still has its old plaintext password (`legacy`). |
| `POST /api/security/password` `{"password": "..."}` | `200 {"restart_needed": bool, "access_token_created": bool}` once the hash is stored; `422` when the body is not an object with a password string of 8 to 1,024 characters, storing nothing; `415` before the body is read when the request is not declared `application/json`. |

- **Who may call it** is the app's `guard`, required, the same dependency as its other write routes: a signed-in caller, or this PC.
- **The store** is `src/password.py`'s: the same file (`APP_PASSWORD_FILE` or `config/app_password.json`) and the same `pbkdf2_sha256` format as the script. The hash runs off the event loop.
- **The floor is on setting, not signing in.** The login check has no minimum, so a shorter password already stored keeps working until it is changed. The floor is `MIN_LENGTH` in `src/password.py`, so `python -m src.password set`, the terminal fallback, refuses the same entry.
- **A new password applies at once:** every login reads the stored hash. `restart_needed` covers state the app fixed when it started, chiefly the bind `src/remote_bind.py` chose.
- **The access token comes with the password.** An app whose sign-in from another device also needs an access token passes `read_access_token` and `store_access_token` (both or neither). A save that finds no token makes one with `secrets.token_urlsafe(32)`, as the token scripts do, and hands it to `store_access_token`, which persists it and updates the running app's config so sign-in works without a restart. An existing token is never replaced, and two saves at once make at most one.
- **Never logged or echoed.** Replies carry no part of the password or the access token, and `src/password.py` logs only that a hash was stored.
