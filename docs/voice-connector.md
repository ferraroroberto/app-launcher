# Voice connector

The voice connector is an MCP server in this repo that a vendor's live voice mode (Claude, Grok, ChatGPT, Gemini) calls as a custom connector. The goal is to list, read and steer coding sessions by talking. Today it reads: which sessions run, what one wrote, what waits on the owner, the chief's plan and the Life OS conversations. Nothing it does changes a session.

It is off by default. While it is off, nothing listens on its port. It is switched on and off in Settings › Security › Voice connector.

## How a call reaches it

```
vendor voice mode (the vendor's cloud)
   │  MCP over streamable HTTP, port 443
   ▼
Cloudflare edge: voice.<domain>, behind a Cloudflare Access application (managed OAuth)
   │  the launcher's existing tunnel; cloudflared on this PC dials loopback
   ▼
voice connector, http://127.0.0.1:8454   (app/webapp/voice_connector/server.py)
```

- **Vendor clouds make the calls**, so the connector needs a public hostname. That hostname is a second one on the launcher's existing Cloudflare tunnel, routed only to the connector's port. The launcher's own hostname does not change.
- **Two sign-in layers.** Cloudflare Access is the one OAuth sign-in the vendor completes, so unauthenticated traffic never reaches this PC. The connector then checks Access's signed token itself on every request: it must be in `Cf-Access-Jwt-Assertion`, be signed by one of the team's published keys, carry the team as issuer and the application's audience, be in date, and name the owner. A request from loopback proves nothing, because cloudflared delivers every public request from `127.0.0.1`.
- **No unauthenticated route.** The token check runs before routing, so a request without a valid token gets 401 (no token) or 403 (any other failure) on every path, health checks included. A missing token and a bad token get different messages. If the team's keys cannot be fetched the answer is 503, which says the keys are unknown rather than calling the token bad.
- **One path per vendor:** `/claude/mcp`, `/grok/mcp`, `/chatgpt/mcp`, `/gemini/mcp`. A vendor whose switch is off answers 404, and so does any other path. The path is how the call log knows who is calling.
- **It reaches the launcher only by reading.** Every fact comes from a launcher route, asked over loopback by `src/voice_connector/launcher.py`. That client may only send GET requests to the routes in its `READ_ROUTES` list and refuses any other path before a request is made. It sends `X-Launcher-Origin: voice` and no proxy header, so the webapp treats it as this PC and its usage and audit lines say voice. The connector reads no terminal, log or transcript file itself, and no module of it imports a webapp router (`tests/unit/voice_connector/test_import_boundary.py`).
- **What a tool returns goes to that vendor's cloud.** Every vendor may read everything, Life OS included.

## The tools

Every read tool is a thin wrapper over one or two launcher routes. Answers are small and plain, because they are spoken: no tables, no id longer than the 8-character short id. An empty list is a sentence (`message`), never an error.

| Tool | Annotation | Returns |
|---|---|---|
| `ping` | read-only | "The voice connector is reachable.", then the version (the build's short git sha) and the server time |
| `echo_note(text)` | write, not destructive | Stores nothing; answers with the length of the text |
| `status` | read-only | `vendor` (from the path), `writes` (always "not armed" for now), `version` |
| `list_sessions` | read-only | Per session: `id` (short), `name`, `project`, `agent`, `model`, `status` in words, `needs_you`, `summary` (the Board card's line, or what it needs from the owner), `age`; the chief carries `chief: true`. A `message` says when the launcher's list is out of date |
| `read_output(session, cursor?)` | read-only | `text` (assistant text only, newer than the cursor; with no cursor the last reply), `truncated`, `cursor` for the next read, `reset: true` when the cursor's history was replaced, `incomplete: true` when it came from the exchange fallback |
| `wait_for_reply(session, timeout_s)` | read-only | Blocks until the session's turn ends or the timeout (at most 50 s), then answers like `read_output` with `timed_out` |
| `list_pending_prompts(session?)` | read-only | `prompts` (each session's question, plan or permission prompt, with its options), and without a session named, `chief_questions` and `owner_checks` |
| `read_chief_plan` | read-only | `lines`: the chief's lanes, the head of its queue and its open questions |
| `list_skills` | read-only | Life OS skills, most recently used first |
| `list_conversations(skill)` | read-only | One skill's conversations, newest first: `date`, `title`, `summary`, `resumable` (at most 15) |
| `search_conversations(query)` | read-only | The conversation search's hits: `skill`, `date`, `title`, `summary` |

`ping` and `echo_note` stay from the probe: `ping` shows whether a voice mode calls a read tool, `echo_note` whether it lets a write tool run hands-free.

**Naming a session.** A tool takes the short id from `list_sessions` (any unique prefix of 4 or more characters), a name that matches exactly one session, or the word `chief`. An unknown or ambiguous name is an error that lists the candidates; the connector never guesses. A skill is named the same way, by id or by name.

**The cursor** is opaque to the caller. It carries the transcript route's history id and a byte offset. Past 4,000 characters `read_output` sets `truncated` and the cursor points at the first reply it left out, so the next read continues there. For an agent whose history the transcript route cannot read, the text comes from the Board's exchange route and is marked as possibly incomplete.

**Waiting.** `wait_for_reply` reads the session list once a second from this PC. The turn has ended when the Board's status says so and the session was seen working first or wrote something new. It stops at the timeout, when the session ends, and when the voice chat's request closes, so an abandoned chat leaves no poll running.

**Errors**, each its own sentence:

| When | Says |
|---|---|
| The webapp does not answer | The launcher is not reachable right now |
| The webapp answers but cannot reach the session-host | The sessions cannot be read right now |
| The session ended between two calls | That session has ended |
| An unknown or ambiguous session or skill | The candidates, by short id and name |

## The call log

`webapp/voice-connector.log` gets one JSON line per tool call and per refused request: `time`, `vendor`, `tool` (`-` for a refused request), `verdict` (`ok`, `error`, `refused` for a tool's spoken refusal, `not-found` or `refused:<reason>` at the gate), `duration_ms`, `text_length` and `session`, the target session's short id (`-` when the tool named none). The text itself is never written. Settings › Security › Voice connector shows the last 20 lines when the sheet opens. The duration is the connector's own time; the rest of the delay is the vendor's and the network's.

The process's own output (start-up line, errors) goes to `webapp/voice-connector-process.log`.

## Config

The `voice_connector` block in `config/webapp_config.json` (gitignored; the sample is in `config/webapp_config.sample.json`):

| Key | Meaning |
|---|---|
| `enabled` | The master switch. Only the literal `true` turns it on |
| `port` | The loopback port; the sample uses `8454` |
| `vendors` | One switch per vendor (`claude`, `grok`, `chatgpt`, `gemini`), each only on at the literal `true` |
| `access_team_domain` | The Access team domain, `<team>.cloudflareaccess.com` |
| `access_audience` | The Access application's audience (AUD) tag |
| `owner_email` | The one identity whose token is accepted |

The tray starts the connector at boot when `enabled` is true and every other key is set; otherwise the tray's log, `webapp/watchdog.log`, says it is off or why it did not start. The tray then re-reads the block every 2 seconds: a change stops the connector and starts it again as the block now says, so the master switch turned off stops the listener within 5 seconds. A connector that exits on its own under an unchanged block is not restarted until the next switch or tray restart. It is an ordinary child of the tray, so `tray.bat --restart` restarts it, and Quit stops it. To run it by hand: `.venv\Scripts\python.exe scripts\launcher.py voice-connector`.

## Settings

Settings › Security › Voice connector holds the master switch, one switch per assistant with its address and a Copy button, and the last 20 calls. A switch writes `enabled` or that vendor's flag in the block and takes the passkey (`POST /api/voice-connector/switch`); the master switch waits up to 8 seconds for the port to follow and the toast says whether it did. Each address is `https://<hostname>/<vendor>/mcp`, with the hostname read from the ingress rule in the live `webapp/cloudflared.yml` that routes to the connector's port. Without such a rule the row says there is no address. The sheet is read when Settings or the sheet opens, never polled (`GET /api/voice-connector`).

None of these values belongs in the repo, an issue or a log sample: the repo is public.

## Owner setup in Cloudflare

These steps are done by the owner in the Cloudflare dashboard. No credential or Cloudflare value is ever typed into an agent session.

1. **Add the hostname to the tunnel.** In the live `webapp/cloudflared.yml`, add an ingress rule above the catch-all, `hostname: voice.<domain>` with `service: http://localhost:8454` (the sample file shows it commented out). Route DNS to it with `cloudflared tunnel route dns <tunnel-name> voice.<domain>`, or add the public hostname in Zero Trust under Networks, Tunnels.
2. **Create the Access application.** In Zero Trust, Access, Applications, add a self-hosted application on `voice.<domain>`. Give it one Allow policy that includes only the owner's email.
3. **Turn on managed OAuth** for that application, so Access serves the OAuth discovery an MCP client follows ([Cloudflare's managed OAuth page](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/)). Allow dynamic client registration: Gemini needs it, and Claude and ChatGPT can use it. Claude's callback is `https://claude.ai/api/mcp/auth_callback`. Do not put an address filter in front of the sign-in: Anthropic's discovery calls come from Anthropic's shared ranges.
4. **Read the two values.** The team domain is in Zero Trust settings (Custom pages or General, "Team domain"). The audience tag is on the application's overview page ("Application Audience (AUD) Tag").
5. **Fill in the config.** In `config/webapp_config.json`, set the `voice_connector` block: the team domain, the audience tag, the owner's email, `enabled: true` and the vendors to try. Then run `.\tray.bat --restart` so the tray starts the connector and cloudflared picks up the new hostname.
6. **Check it from the PC.** `webapp/voice-connector-process.log` shows the start-up line with the version and the vendors. A request to `https://voice.<domain>/claude/mcp` from a browser that is not signed in should stop at Cloudflare's sign-in page, never at the connector.

## Adding the connector in each vendor's app

The URL is `https://voice.<domain>/<vendor>/mcp`, with the vendor's own path.

- **Claude:** Settings, Connectors, Add custom connector, paste the Claude URL, then sign in through Access.
- **Grok:** Settings, Connectors, New Connector, Custom, paste the Grok URL, then sign in. One unverified write-up says Grok's connector waits for a tool-list notification before asking for the tools; if Grok shows no tools, note it in the probe.
- **ChatGPT:** on the web, Plugins, Add custom MCP server, paste the ChatGPT URL, then sign in. The help centre lists custom MCP servers for Business and Enterprise/Edu on the web only.
- **Gemini:** on the web, add a custom app by MCP URL with the Gemini URL, then sign in. It then appears in the phone app.

## The probe

For each case (Claude, Grok phone app, Grok in the car, ChatGPT, Gemini), record:

1. Can the connector be added on the owner's plan?
2. Does the Cloudflare Access sign-in complete?
3. In live voice, does "use the voice connector to ping" speak the fixed sentence?
4. In live voice, does "use the voice connector to echo a note that says hello" run hands-free, or does the app demand a tap? Can it be set to always allow?
5. How fast does it feel: fast, acceptable or too slow? The call log gives the connector's own duration for each call.
6. Does the voice chat keep working with the phone locked?

In the car, try the car's own Grok assistant first, then the Grok phone app connected over Bluetooth.

Post the answers on the umbrella issue as a table, one row per case, writing "not established" where a step could not be tried and naming the step where a vendor stopped. A vendor that cannot complete the Access sign-in is recorded as such and left switched off.
