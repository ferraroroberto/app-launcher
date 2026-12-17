# Tunnels

Settings › Security › Tunnels lists every Cloudflare tunnel on this PC and switches each one on and off. Every app tunnel is **off by default**: it opens only while switched on here, and switches itself off when its time runs out. The launcher's own tunnel carries the voice connector, so its tray opens it on every boot; it is listed as **Always on** and has no switch.

## What counts as a tunnel

A folder holding `webapp/cloudflared.yml`: each folder in the apps registry (`config/apps.json`, a row's `project_dir` or its bat's folder) and the launcher's own. Its id is the folder name. Paths are compared resolved and case-folded, so a folder reached through a junction under another drive letter is still one tunnel.

## The switch contract

The launcher never signals an app's cloudflared. It writes the app's switch file, and the app's tray does the rest:

- A switch file, `tunnel_switch.json` in the app's own `webapp` folder, gitignored there: `{"on": true, "until": "<ISO-8601 with a UTC offset>", "by": "...", "at": "..."}`. The launcher is its only writer.
- The tray reads it every 5 s and starts or stops its own cloudflared child to match. A missing or unreadable file, `on` not exactly `true`, or an `until` that has passed, cannot be read or has no UTC offset, all mean off.
- The tray honours `until` itself, so a tunnel closes on time even while the launcher is down.
- cloudflared writes its own log with `--logfile`: `webapp/cloudflared.log`, or `data/logs/cloudflared.log` for an app that keeps its logs there.

Each fleet app with a tunnel follows it; an app may add a condition of its own, such as a feature switch that must also be on. A new app adopts it with a small module of its own that reads the file the same way (`tunnel_switch.py`) and a reconcile loop in its tray.

## Live state

A tunnel's state comes from the process list, never from its switch file: **On** only while a cloudflared is running with that tunnel's `--config`, **Off** when none is, **Unknown** when a cloudflared process could not be read, so a tunnel not found is not claimed to be off. A row also says when a tunnel switched on is not running yet (its app may be down).

## Switching

Switching on asks when it switches itself off (30 min to 8 h, 2 h by default; the API takes 5 to 1440 minutes). `POST /api/security/tunnels/{id}` carries the passkey, like the other private routes, and is refused over the public tunnel. It writes the switch, records the event, sends a **Tunnel switched on** notification (Settings › Notifications) and waits up to 20 s for the process to follow; the reply's `confirmed` says whether it did.

## Auto-off

The canonical webapp checks every 30 s and switches off each tunnel whose `until` has passed, recording an `expired` event (`app/webapp/tunnel_expiry.py`). A gate or worktree webapp never runs it.

## The log

`webapp/tunnel_log.jsonl` (gitignored, local only) holds one line per switch on, switch off and auto-off, with the time, the tunnel id and who switched it (`this PC`, a device's address, or the auto-off timer). Events older than 90 days are dropped once a day. The sheet shows the newest 50; each row's **Log** shows the last lines of that tunnel's cloudflared log. Hostnames, tokens and logs stay on this PC.
