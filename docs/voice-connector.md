# Voice connector

The voice connector is an MCP server in this repo that a vendor's live voice mode (Claude, Grok, ChatGPT, Gemini) calls as a custom connector. The goal is to list, read and steer coding sessions by talking. For now it carries only two tools that touch nothing. They are there to prove whether each vendor's voice mode can reach a custom connector at all, and how it treats a read tool and a write tool.

It is off by default. While it is off, nothing listens on its port.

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
- **It reaches nothing in the launcher.** No module of it imports a webapp router or calls a launcher route (`tests/unit/voice_connector/test_import_boundary.py`).

## The tools

| Tool | Annotation | What it does |
|---|---|---|
| `ping` | read-only | Answers "The voice connector is reachable.", then the version (the build's short git sha) and the server time |
| `echo_note(text)` | write, not destructive | Stores nothing; answers with the length of the text |

`ping` shows whether a voice mode calls a read tool. `echo_note` shows whether it lets a write tool run hands-free or asks for a tap: OpenAI and Google both say a write needs manual confirmation, and Claude has a per-tool "Always allow" whose effect in voice is not established.

## The call log

`webapp/voice-connector.log` gets one JSON line per tool call and per refused request: `time`, `vendor`, `tool` (`-` for a refusal), `verdict` (`ok`, `error`, `not-found` or `refused:<reason>`), `duration_ms` and `text_length`. The text itself is never written. The duration is the connector's own time; the rest of the delay is the vendor's and the network's.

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

The tray starts the connector at boot when `enabled` is true and every other key is set; otherwise the tray's log, `webapp/watchdog.log`, says it is off or why it did not start. It is an ordinary child of the tray, so `tray.bat --restart` restarts it, and Quit stops it. To run it by hand: `.venv\Scripts\python.exe scripts\launcher.py voice-connector`.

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
