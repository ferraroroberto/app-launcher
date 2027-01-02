# First load

Opening the app, the session list and the Board must feel instant, on a slow PC and on a phone. Three rules keep them that way.

## Last-known lists draw first

`app/webapp/static/shared/boot-snapshot.js` keeps the last session list and the last Board (with the chief's plan) this device received, one `localStorage` entry each. `boot()` in `main.js` draws both from there before any request goes out, so the lists show as soon as the scripts have run, whatever the server is doing. The live reads then replace them.

- A snapshot older than 24 hours is ignored; the list then shows its usual loading line.
- If the live read fails, the list keeps the snapshot under the usual stale line, `Last updated 14:05 · live data unavailable`, with the snapshot's time.
- The snapshots stay on the device. Nothing is sent anywhere, and blocked storage or a full quota only means the next load waits for the network.
- A body over 300 000 characters is not saved, so a huge Board never costs a poll its main-thread time.

## No boot read waits on another

The session list is read beside `/api/config`, not after it, and so is the Board or the Jobs list when the page boots on that tab. The lists render safely before the config lands (Telegram sessions stay hidden until it says otherwise) and redraw once it has. Without the boot read, a reload on the Board or Jobs tab would wait for its first poll (5 s and 4 s). A `#resume/<conversation-id>` link waits only for the terminal's reachability and the passkey state: its one resolve call carries the session row, so the session view opens ahead of the lists.

## Tab views load on first open

The Board, Jobs and Coding page views are not in the boot module graph: `app/webapp/static/shared/lazy-views.js` imports each one (`board.js` with `board/`, `jobs.js` with `jobs/`, `coding-flow/page.js`) the first time its tab opens, wires it, paints the Board's last-known lanes and reads its data. Every static import is one more request queued on the browser's six HTTP/1.1 connections, and a launch shows one tab, so a view nobody opened costs nothing. Their polls run only once the view has loaded. Code is the default tab and stays static, and so do Life OS and Apps, whose modules serve every tab (the project list, the skills, the Telegram settings). A caller outside a lazy view goes through `loadView()` (the chief row's Start, Resume and Restart load the Board's chief lifecycle on the tap) or `ifViewLoaded()` (a Settings change repaints the Board only if it is loaded). The Board's tab badge never needs the view: `home-head.js` counts it from the sessions poll.

Tab data follows the same rule. Boot reads the Life OS skills and Telegram profiles only when the Life tab is on screen or a `?convo=` link needs them, and the fleet-wide git status only when the Coding tab is; otherwise the Life tab reads its skills on each open, Settings reads the Telegram profiles when it opens, and the Coding tab reads git status on its first open. `tests/e2e/life_os/test_life_os_on_demand.py` pins it.

On the server, boot reads that touch the disk (the agents' PATH check, the projects scan, the Life OS skills scan) run in a worker thread, so one slow disk read never queues every other request behind it on the event loop.

## Budgets and guards

| What | Budget |
|---|---|
| Board and session list usable, warm server, phone profile | ≤ 1 s |
| Cold start on a slow machine | ≤ 3 s |
| Any one first-load response, gzipped | < 100 KB |

- `tests/unit/shell/test_first_load_budget.py` fails when the served page, the stylesheet bundle or any module `main.js` imports statically reaches 100 KB gzipped, at the server's compression level. The stylesheet bundle is built without the sheets' comments (`src/stylesheet_bundle.py`), which are most of its gzipped size, so a comment in a source sheet costs nothing on the wire.
- The ES-module bundle is the one exception to the per-response budget. Its shared chunk holds most of the boot graph, about 190 KB gzipped, because the modules import each other too densely for esbuild to split them into pieces under 100 KB without dozens of requests. It carries about the same bytes as the separate modules did, in 2 boot requests instead of ~155. On the `/perf-review` phone profile (80 ms round trip, 10 Mbps, no CPU throttle) over HTTP/2 that cut cold ready from about 1015 ms to about 717 ms (median of 15 alternated loads).
- `tests/e2e/board/test_board_first_load.py` hangs every read the lists or boot could wait on and checks that both lists still draw from their snapshots, and that a reload on the Board sends its read at boot rather than on its poll.

The phone profile is a 390×844 mobile viewport, 80 ms round trip, 10/5 Mbps and a 4× CPU throttle; the slow-machine profile is a desktop viewport with a 4× CPU throttle. Over plain HTTP/1.1 the first, cold load of ~155 modules is bound by six connections per origin; the served app speaks HTTP/2 over TLS, where they share one connection.

## The module bundle

At start the server bundles `main.js`'s module graph with a pinned esbuild (`src/static_bundles/js_bundle.py`) into an entry, a shared chunk and one chunk per lazy view, served from `/static/js-bundle/` with source maps. Each module is still its own request round trip of discovery over HTTP/2, so bundling, not the protocol, removes the module graph's wait. The build is cached under `webapp/js-bundle/` per fleet hash, so any module edit rebuilds it on the next start and a restart with no edit reads the cache. A cached build counts only when it holds both its completion marker and `main.js`, and anything less is rebuilt. Each build writes into its own temporary folder, so the builds of several app instances never remove one another's output. The build runs on a background thread, so `create_app()` and `/healthz` never wait for a cold esbuild run (up to 120 s, against the tray's 15 s readiness deadline): until it lands, a page load gets `main.js` and its modules separately and a stray request for a bundle file answers a retryable 503, and the first load after it lands switches to the bundle. Without Node, or when the build fails, the server logs a warning and keeps serving `main.js` and its modules separately. A request carrying the cookie `launcher_js_bundle=off` gets the separate modules too: an e2e test that imports a live module by URL needs it, since under the bundle that URL would be a second copy with its own state.

The build before the current one is kept too, and served to requests that carry its `?v=` stamp, because a page left open across a restart still lazy-imports its chunks by their old names. A page further behind gets the build watch's reload prompt when such an import fails (`shell/stale-chunk.js`).
