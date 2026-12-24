# The Coding page

`/?page=coding`, or **Coding page** in the Usage card's ⋮ menu, shows how work moves from a filed issue to a merged pull request. It is a full page that is no tab: the nav stays with nothing selected, and any tab leaves it.

| View | Answers |
| --- | --- |
| **Flow** | Issues filed, lanes started and PRs merged; the median wait (filed to lane start) and work (lane start to closed); whether lanes take the oldest or the newest issue; gate runs and how many were red |
| **Rhythm** | The busy days and hours for merges, lane starts and filing; quiet gaps of three hours or more; how many repos have a running lane at once; how much of the work the busiest repos take |
| **Output** | Every figure of the History sheet, from the same `GET /api/progress` and the same renderer (`static/progress/progress-figures.js`) |
| **Issues** | Each issue opened, started or closed in the range, with the time between its steps |

## Where the data comes from

`src/progress/flow/` keeps one row per issue, merged PR, lane and gate run in `coding-flow.sqlite3` in the app's runtime-data folder. `GET /api/coding-flow` reads only that file.

| Source | Gives | Limits |
| --- | --- | --- |
| GitHub, one incremental read per fleet repo (`src/clients/github_flow.py`) | Opened, closed, the close reason and the merged PR that closed it | A reopened issue keeps only its last close |
| `lane-log.jsonl` | Finished lanes; the start is the end less the minutes | Starts on 2026-12-12 |
| `chief-managed.json` | Recent dispatches, for lanes not finished yet | The chief prunes it, so the store keeps what it has seen |
| `lane-events.jsonl` | Gate runs | Keeps 30 days; the store keeps them longer |

The three lane files belong to fleet-config and are only ever read. They sit beside `chief_managed_file`.

The canonical webapp refreshes the store once an hour (`app/webapp/coding_flow_tick.py`), and the page's **Refresh** does it at once, together with the History totals.

## How the figures are defined

- **A lane belongs to an issue by `repo#number`.** Nothing records which lane produced which PR. An issue with no lane reads "No lane recorded", or "Lane start unknown" when it closed before lanes were recorded.
- **Queue order** ranks each started issue by age among the issues of its repo that were open at that moment: 0% is the oldest, 100% the newest. An issue that was alone in its repo is not ranked.
- **Repos at once** is weighted by time and counts only the time at least one lane runs. A dispatched lane with no logged end runs until its issue closes, or until now while the chief still lists it.
- **Gate runs** counts the runs labelled `gate`, the same ones the lane log counts.
- **Hours and days** are this PC's local time.
- A source that was never read is `unknown`, one whose last read failed is `stale`, and a figure without data is unknown, never zero.
