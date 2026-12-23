# Usage origins

The launcher's usage log counts page visits, views, taps and opened sessions. The owner, the chief, lanes, scheduled Jobs and test runs all reach the same app, so every row carries an **origin** and every figure is counted for one group of origins at a time. Without it, a scripted sweep that opens every sheet reads as the owner using every sheet.

## The origins

`owner`, `chief`, `lane`, `job`, `test` and `unknown`. A caller that fits no rule is `unknown`, which is never counted as the owner's. Rows written before origins existed read as `unknown`. Nothing is dropped.

Figures are grouped by scope, and scopes are never added together:

| Scope | Tab | Origins |
| --- | --- | --- |
| `you` (default) | You | `owner` |
| `lanes` | Chief + lanes | `chief`, `lane` |
| `scripted` | Jobs + tests | `job`, `test` |
| `unknown` | none; counted in the Usage sheet's note | `unknown` |

## How the server decides

The rules live in `src/usage/origin.py` and apply in this order:

1. The request carries `X-Launcher-Origin`: its value, if it is `chief`, `lane`, `job`, `test` or `voice` (the voice connector), else `unknown`. `owner` cannot be declared, so the header can only take a request out of the owner's figures.
2. A headless browser is `test`.
3. A request that is not from a page (no browser user-agent, or no same-origin mark) is `unknown`.
4. A page on the PC itself is `owner`.
5. A page anywhere else is `owner` only with the owner's own login token. A minted API token or the delegate token is a script's credential, so `unknown`.

The page adds `X-Launcher-Origin: test` to every request when the browser says it is automated (`navigator.webdriver`), which covers the end-to-end suite and scripted browser sweeps.

A session open has two more rules: a session the app opened by itself (an autostart or a heal) is `job`, and one the chief dispatched (loopback, a chief alive, no page behind it) is `lane`.

## What a scripted caller sends

A script, a Job or an agent that calls the API sends `X-Launcher-Origin` with `chief`, `lane`, `job`, `test` or `voice`. A session's `input` audit line records the declared origin, so a message the voice connector sent reads `origin=voice` there. Without it a non-browser call is `unknown`. An automated browser that hides `navigator.webdriver` must set the header itself, or its use on the PC counts as the owner's.

## Storage and routes

`src/usage_log.py` is vendored from project-scaffolding and has no origin column, so `src/usage/origin_log.py` keeps two tables beside it in `usage.sqlite3`: `event_origins` (one origin per event id, dropped with its event) and `session_opens` (time, origin, device class). Neither holds anything but constants and timestamps; the log's privacy contract is unchanged.

- `POST /api/usage/events` stores the batch with the request's origin.
- `GET /api/usage/summary`, `GET /api/usage/time` and `GET /api/usage/features` take `scope=you|lanes|scripted|unknown`, default `you`.
- `GET /api/usage/origins?days=30` is the Usage sheet's report.

The Screen time export to task-os (`src/usage/export.py`) leaves out `chief`, `lane`, `job` and `test` rows and sends `owner` and `unknown` ones, so days recorded before origins existed keep their totals. This is wider than the `you` scope on purpose: only use known to be scripted is dropped. Voice connector time (`src/usage/voice_time.py`) carries no origin: every call reached the connector through the owner's sign-in, so it is shown on You only and always sent.
