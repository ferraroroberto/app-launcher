# CPU per session

The Sessions card shows how much of the machine each working session is using, so a heavy lane is visible before the whole PC slows down.

## What the figure is

A session's **lane** is its agent process and everything under it. The figure is the lane's share of the machine's total CPU: 16 cores with 4 fully busy reads 25, and 100 is the whole machine. local-llm-hub does the attribution (`GET /admin/api/diagnostics/lanes`); the launcher only joins it to sessions, in `src/monitoring/lane_load.py`.

The join is the agent process: every session's environment carries `APP_LAUNCHER_SESSION_ID`, and the hub names a lane by its agent pid or by `repo#issue`. Two sessions working one issue are one lane to the hub, and both rows show its total.

The launcher averages the samples of the last 10 seconds. The ring turns "hot" above 25 and cools only below 20, so a lane at the line does not flicker.

## Where it shows

- **A working row** has a ring in place of its spinner, with the number inside. A hot ring's arc is orange and thicker. Hovering says the share, the cores and the memory; a tap or click opens the lane's processes.
- **The session view** adds the reading to the context ring's toast (tap on a phone; hover or click on a desktop). A phone also shows a grey CPU ring beside the context ring.

## Unknown

A missing reading is never drawn as 0: the row keeps its ordinary mark and the toast says it is unknown. A detached session has no ring either. A reading is also missing when the hub is off, unreachable or itself unsure, and when the hub address in Settings is not loopback, since a hub elsewhere measures another machine.

## Processes

The sheet reads `GET /api/claude-code/sessions/{sid}/load`, which filters the hub's process list to the session's lane: name, entry point, CPU share, private memory and pid. No path or command line leaves the hub.
