# CPU per session

The Sessions card shows how much of the machine each session is using, and who else is using it, so a heavy lane is visible before the whole PC slows down.

## What the figure is

A session's **lane** is its agent process and everything under it. The figure is the lane's share of the machine's total CPU: 16 cores with 4 fully busy reads 25, and 100 is the whole machine. local-llm-hub does the attribution (`GET /admin/api/diagnostics/lanes`); the launcher only joins it to sessions, in `src/monitoring/lane_load.py`.

The join is the agent process: every session's environment carries `APP_LAUNCHER_SESSION_ID`, and the hub names a lane by its agent pid or by `repo#issue`. Two sessions working one issue are one lane to the hub, and both rows show its total.

The launcher averages the samples of the last 10 seconds. A reading is marked `hot` above 25 and cools only below 20; the launcher draws no hot state.

## Where it shows

- **A session row** has a plain percentage before its status mark. Hovering says the share, the cores and the memory; a tap or click opens the lane's processes.
- **The CPU fold**, under the rows and above Waiting to start, is folded until tapped. Its summary is the whole machine's figure; open, it has one bar split by owner and a row each for Lanes, Jobs, Apps, Other and Idle. These are the hub's `machine` and `owners` totals from its latest sample, sent as `cpu` on `GET /api/system/load`, the page header's own reading, so the header and the fold always show one sample. Shares are whole numbers that add up to the total shown. Other is the hub's `other`, `unknown` and `unseen` together.
- **The session view** adds the reading to the context ring's toast (tap on a phone; hover or click on a desktop) and shows the row's plain percentage beside the context ring, a dash when unknown, on every session. A tap or click opens the lane's processes.

## Unknown

A missing reading is never drawn as 0: the row shows a dash and the toast says it is unknown. The CPU fold says unknown when any of the hub's totals is missing, and when the header's read fails. A reading is also missing when the hub is off, unreachable or itself unsure, and when the hub address in Settings is not loopback, since a hub elsewhere measures another machine.

## Processes

The sheet reads `GET /api/claude-code/sessions/{sid}/load`, which filters the hub's process list to the session's lane: name, entry point, CPU share, private memory and pid. No path or command line leaves the hub.
