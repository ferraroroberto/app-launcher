# Voice connector

The voice connector is an MCP server in this repo that a vendor's live voice mode (Claude, Grok, ChatGPT, Gemini) calls as a custom connector. The goal is to list, read and steer coding sessions by talking. It also reads this PC's health and, while armed, recovers it (see This machine). It reads which sessions run, what one wrote, what waits on the owner, the chief's plan and the Life OS conversations. While the owner has armed it, it also acts: it sends a message to a session or the chief, starts, resumes, renames or stops a session, switches a model, compacts a session (and quits it, when asked), starts or resumes a Life OS conversation, and dispatches or files an issue. It also carries standing notes the owner keeps, so every conversation starts already knowing them.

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
- **It reaches the launcher only through its own client.** Every fact and every action about the launcher is a launcher route, asked over loopback by `src/voice_connector/launcher.py`. That client sends GET requests only to the routes in its `READ_ROUTES` list and POST requests only to those in `WRITE_ROUTES`, and refuses any other path before a request is made. Neither list holds the arm, disarm or switch routes, so no tool can arm the connector or move its switches. It sends `X-Launcher-Origin: voice` and no proxy header, so the webapp treats it as this PC and its usage and audit lines say voice. The connector reads no terminal, log or transcript file itself, and no module of it imports a webapp router (`tests/unit/voice_connector/test_import_boundary.py`).
- **What a tool returns goes to that vendor's cloud.** Every vendor may read everything, Life OS, issue text and the proof screenshots included. The screenshots are left out of the call log.

## The tools

Every read tool is a thin wrapper over one or two launcher routes. Answers are small and plain, because they are spoken: no tables, no id longer than the 8-character short id. An empty list is a sentence (`message`), never an error.

| Tool | Annotation | Returns |
|---|---|---|
| `ping` | read-only | "The voice connector is reachable.", then the version (the build's short git sha) and the server time |
| `echo_note(text)` | write, not destructive | Stores nothing; answers with the length of the text |
| `status` | read-only | `vendor` (from the path), `writes` ("not armed", or "armed for" the time left), `seconds_left`, `version` |
| `list_sessions` | read-only | Per session: `id` (short), `name`, `project`, `agent`, `model`, `status` in words, `needs_you`, `summary` (the Board card's line, or what it needs from the owner), `age`, `folder` (its working directory) and `link` (the Board card's conversation link), each left out when there is none; the chief carries `chief: true`, and a Telegram channel session carries `channel` (its profile) and `kind: "Telegram channel session"`. A `message` says when the launcher's list is out of date, or when the Board cannot be read, so no link is known |
| `find_session(session)` | read-only | One session: `session` (short id), `name`, `folder` and `link`, as in `list_sessions`; a `message` says when the Board cannot be read |
| `read_output(session, cursor?, history?, before?, since?, full?)` | read-only | `text` (assistant text only, newer than the cursor; with no cursor the last reply), `times` (one per reply in it), `truncated`, `cursor` for the next read, `reset: true` when the cursor's history was replaced, `incomplete: true` when it came from the exchange fallback. With `history`, `before`, `since` or `full`, the conversation instead (see Earlier messages) |
| `wait_for_reply(session, timeout_s?)` | read-only | Blocks until the session's turn ends or the timeout (the reply timeout setting when none is given, at most 40 s), then answers like `read_output` with `timed_out`. With steps on it answers within 12 s while the session works. A call right after one that answered mid-turn picks up where that one ended, so nothing written in between is missed |
| `list_pending_prompts(session?)` | read-only | `prompts` (each session's question, plan or permission prompt, with its options), and without a session named, `chief_questions` and `owner_checks`, each item in full (see What waits on the owner) |
| `read_chief_plan(page?)` | read-only | `lines`: the queue's counts, the chief's lanes, the queued rows in plan order (15 a page, then "And M more queued"), the rows waiting on the owner and the open questions; `waiting` and `questions` carry those last two in full (see What waits on the owner); a later `page` holds the counts and queued rows only. Also `counts` (`queued`, `in_progress`, `waiting`, `parked`), `page` and `pages`. Rows are grouped by their issue's Board bucket, as on the Board's plan card; merged and closed rows are left out, and a parked or waiting row is never counted as queued. A `message` says when the Backlog is not loaded and the plan's own status groups them |
| `read_issue(repo, number)` | read-only | One issue: `title`, `state`, `labels`, `body`, the newest 10 `comments`, its `parent` and `stages` (GitHub sub-issues) with their state. A cut or left-out part is said |
| `list_owner_checks(repo?)` | read-only | Every open owner check, set-aside ones included (`set_aside`), each as the Board's answer sheet shows it; `repo` keeps those on that repo's issues or unblocking them |
| `read_proof(repo, number)` | read-only | By PR or by the issue it closed: the stored `verdict` (`ok`, `doubt`, `doubt merged over` or `not judged` with why), `doubts`, per-criterion `criteria`, the `owner_notes`, the open `owner_check`, and the `proof` (`no proof` when there is none) with its text and its `after` screenshots as image content, at most 8 and 3 MB, saying what was left out. It never runs the judge. A verdict stored before criteria were kept has `criteria: unknown` |
| `read_plan_groups(repo?)` | read-only | The chief's plan grouped as the Board's plan card (`src/board/cards/plan_groups.py`): Queued, In progress, Waiting on you, Blocked, Umbrellas, Not loaded yet, Other and Closed, each with its count and rows, a held row with its `reason` and what `clears` it, a Closed row with its `closed_at` (UTC) when the plan has one. With the Backlog not loaded it answers the card's Queue and Parked and lists the rest in `not_computed` |
| `list_design_findings(repo?)` | read-only | Per repo, the open findings of its `design-review` issue (`rule`, `severity`, `summary`, `screens`, `worst_screen`) and the latest comment as `note`. A body with no Findings section is `unknown` |
| `list_skills` | read-only | Life OS skills, most recently used first |
| `list_conversations(skill, page?, title?)` | read-only | One page of a skill's conversations, newest first: `number`, `date`, `title`, `summary`, `resumable`, then `page`, `pages` and `total` |
| `list_past_conversations(project, page?, title?)` | read-only | One page of a Coding project's past Claude conversations, newest first: `number`, `date`, `title`, then `page`, `pages` and `total`. Needs no live session in that project |
| `search_conversations(query)` | read-only | The conversation search's hits: `skill`, `date`, `title`, `summary` |
| `machine_processes(query?, sort?, page?)` | read-only | The processes on this PC, 15 a page, biggest first by `memory` (default) or `cpu`: `pid`, `name`, `entry`, `memory_mb`, `cpu_percent` (`unknown` when not read) and `owner` |
| `machine_report` | read-only | The hub's `verdict`, RAM, CPU, commit, kernel pools, drives and the top 3 processes by each measure; the `message` names every part that was not read |
| `machine_flags(page?)` | read-only | The stuck, runaway and orphaned processes, 15 a page, with `why` each, `report_only` for another fleet app; a check that could not be made is said, never an all clear |
| `telegram_chats` | read-only | The switched-on Telegram chats, each `name` and `kind`; a `message` when none is on |
| `recall` | read-only | The owner's standing notes, `notes` (each `number` and `text`) and a spoken `message` (see Memory) |

`ping` and `echo_note` stay from the probe: `ping` shows whether a voice mode calls a read tool, `echo_note` whether it lets a write tool run hands-free.

**Naming a session.** A tool takes the short id from `list_sessions` (any unique prefix of 4 or more characters), a name that matches exactly one session, or the word `chief`. A channel session is spoken of as "the Telegram channel session <profile>" in every answer and read-back, and is also named by its profile (`house`, `telegram house`, `the Telegram lane on house`). An unknown or ambiguous name is an error that lists the candidates; the connector never guesses. A skill is named the same way, by id or by name.

**What waits on the owner.** Every item carries what the Board's answer sheet shows for it, led by `summary`, one short line to speak first (`src/voice_connector/tooling/waiting_items.py`). A chief question has its `number` (what `answer_chief` takes back), `id`, `ref`, `url`, `repo`, `asked_at`, `question`, `detail`, `recommend` (the chief's reason), `options` (each `label`, `description` and `recommended`), `recommended` (those options' labels) and `several_may_apply`. An owner check has its `ref`, `url`, `title`, `kind`, `group`, `since`, `unblocks`, `reason`, `try`, `run` (each step's `where` and `text`, with `<root>` for the fleet folder), `expect`, `proof` and `options`, and a `note` when its issue has none written. A session's question has `questions` (each its `number` across the whole round, its `group` (the call it arrived in), `question`, `options`, `several_may_apply` and the `recommended` option's label where the asker marks one); when a round holds more than one, `text` leads with the count ("7 questions, in 2 groups"); a plan or permission prompt has `detail`, the plan's or the command's own text. `null` means nobody wrote that field; `unknown` means the launcher could not read it, for one field or a whole list, and then the `message` says so instead of "Nothing is waiting on you." A text over 4,000 characters is cut and ends with "(cut here: N of M characters; the rest is on screen)".

**Earlier messages.** `history: N` (1 to 50) answers `messages`, oldest first, as the Chat view shows them: each has `from` (`owner` for a typed prompt, `automatic` with its `origin` for one the launcher or harness typed and marked, `session` for a reply), `text` and `time`. Tool calls and results, thinking, system notes and sub-agent traffic are never in it. Anything typed into the session's terminal without such a mark counts as `owner`, a message another session or a voice app sent included. The texts together stay under 4,000 characters; a single longer message is cut and marked `truncated`, so an answer can hold fewer than asked. `older` is the cursor to pass as `before` for the page before it (`before` alone asks for 10), `null` at the start of the conversation; `cursor` on the newest page reads what comes after, as without `history`. Without either parameter the answer is as it always was.

**Times.** Every message has its `time`, ISO 8601 in this PC's zone with the offset, `null` when the history records none; an answer in messages also carries `now`, so "the last hour" can be read against it.

**A time window.** `since` takes a span (`30m`, `2h`, `1d`, `last 90 minutes`) or an ISO date and time (without an offset, this PC's zone) and answers only the `owner` and `session` messages written from then on: no `automatic` ones (doorbell, compaction summary, hook hold), no tool calls or results, no system notes. The answer states the start as `since`. One answer holds up to 50 messages (`history` lowers it) and 12,000 characters, each message cut past 4,000. When the window does not fit, `truncated` is set, `message` says so and `older` reads the rest: `before` alone keeps the same window and start. A message with no time cannot be placed, so it is left out and counted in `message`.

**The full transcript.** `full: true` answers every message, `automatic` ones included, in pages of up to 50 messages and 12,000 characters, a message cut only past 12,000. While earlier messages remain, `truncated` is set, `message` says so and `older` as `before` continues in the same mode to the start of the conversation. Tool calls and results stay out here too. `since` and `full` together are refused.

**The cursor** is opaque to the caller. It carries the transcript route's history id and a byte offset. Past 4,000 characters `read_output` sets `truncated` and the cursor points at the first reply it left out, so the next read continues there. For an agent whose history the transcript route cannot read, the text comes from the Board's exchange route and is marked as possibly incomplete.

**Every conversation is reachable.** A list answers 15 at a time; `page` reaches the older ones and `title` keeps those whose title holds every one of its words. A conversation's `number` is its place in the whole list, newest first, on every page and under any filter, so `resume_conversation` and `resume_session` take any number or title from the whole list, not only the newest 15. A page past the last is a spoken error that says how many pages there are.

**Waiting.** `wait_for_reply` reads the session list once a second from this PC. The turn has ended when the Board's status says so and the session was seen working first or wrote something new. It stops at the timeout, when the session ends, and when the voice chat's request closes, so an abandoned chat leaves no poll running.

**The call budget.** A voice app gives up on a tool call after about 50 s and speaks nothing from it, so no call runs longer than 40 s (`CALL_BUDGET_S` in `src/voice_connector/standing/config.py`). A `send_message` counts the launcher's wait for a booting session against it. A send still in that boot wait at the end of the budget answers `delivery: pending` ("still getting ready… do not send it again"). The message still goes in once, when the session can take it, and that outcome gets its own call-log line with verdict `late:<delivery>`. The reply timeout setting is bounded by the same 40 s.

**Intermediate steps.** `show_steps` is on unless the owner sets it to `false` (Settings › Security › Voice connector › Show intermediate steps). With it on, each poll of a `wait_for_reply` also reads the transcript route's forward tail and keeps every tool call the session made since the wait's cursor, so a call that starts and ends between two polls is still heard. A step is the call's own description, else what it did ("Ran Bash", "Read a file"). The answer carries `steps`, oldest first, a run of the same step said once with its count, the newest 12 named and any older ones counted ("3 earlier steps"). While the session works, the wait also answers before the turn ends (see Pacing) with `progress`, also its `message`: "Still working, N s in. Steps since the last update: …", with N counted from the turn's start, so the assistant speaks progress instead of hearing nothing. The next `wait_for_reply` on that session within 2 minutes starts where that answer ended, so the steps between two calls are heard once each. The route's `activity` still says whether the session is working and since when. Off, the answers are exactly as before and no extra read is made.

**Pacing.** Two settings under Settings › Security › Voice connector › While a session works decide when a wait answers during a turn; a finished turn is always answered at once. With a new step or new text, the wait answers once it has run `reply_hold_s` (3 s). With nothing new, it answers only when `update_gap_s` (20 s) has passed since the owner last heard about that session, a delivered send included, so an unchanged "still working" is not repeated sooner. A wait whose own time runs out inside the gap says to say nothing and call again. Both are read from the config file on every wait, so a change needs no restart. With `show_steps` off neither applies. A wait that picks up from one that answered mid-turn returns as soon as the turn has ended, even with nothing left to read.

**Keeping the assistant listening.** A tool call answers once, so nothing reaches a voice app between calls unless it calls again. A delivered `send_message` therefore ends its `message` with "Tell the owner it was sent, then call wait_for_reply for this session to hear the reply.", a timed-out `wait_for_reply` on a session still working says to call it again, and the server instructions and the `send_message` and `wait_for_reply` descriptions say it too. `wait_for_reply`'s definition is fixed text, the same under every setting and build, because a client may ask for permission again when a tool's definition changes; the reply timeout and the intermediate-steps guidance are in the server instructions. Whether an assistant follows it is read from the call log: a `send_message` followed by `wait_for_reply` calls whose answers carry `steps`.

**Progress notifications.** While a wait runs, each new step is also pushed as an MCP `notifications/progress` (`progress` the count of steps seen, `message` the step) when the call carried a progress token; with no token nothing is sent. Each `wait_for_reply` logs at info level whether its call carried a token (`progress token sent` / `not sent`), which is the probe for each vendor path. A token only shows the client asked for progress; whether its app displays it is seen on the phone. The steps stay in the answer either way, so the assistant speaks them whatever the app does with the pushes.

**Errors**, each its own sentence:

| When | Says |
|---|---|
| The webapp does not answer | The launcher is not reachable right now |
| The webapp answers but cannot reach the session-host | The sessions cannot be read right now |
| The session ended between two calls | That session has ended |
| An unknown or ambiguous session or skill | The candidates, by short id and name |

## Acting: the write tools

| Tool | Does |
|---|---|
| `send_message(session, text)` | Sends the text, under the sender tag, to a session or `chief`. Answers `delivery`: `delivered`, `queued` (the session is busy and takes it when its turn ends), `unconfirmed` or `failed`. It answers as soon as the delivery is known and never carries the session's reply: the `wait_for_reply` that follows a delivered message brings it, reading from where the session stood before the send, so a reply written between the two calls is not missed |
| `message_chief(text)` | `send_message` with the session fixed to the chief, so a voice client finds it by name: the same gate, sender tag, verdicts and refusals. With no chief running it says why and sends nothing. The call log records it as `message_chief` |
| `start_session(project, agent?, model?, effort?)` | Starts a coding session in a Coding project, as the Coding tab does (`POST /api/apps/{id}/launch`). A bare model is taken as the agent's (`opus` → `claude:opus`) |
| `resume_session(project, conversation)` | Starts a Claude session on one past conversation, named by its number from `list_past_conversations` or by its title |
| `start_chief` | Makes sure the chief runs (`POST /api/board/chief/ensure` with `resume`); a running chief is kept, never restarted |
| `new_conversation(skill, model?)` | A new Life OS session in that skill |
| `resume_conversation(skill, conversation?)` | Resumes a Life OS conversation by its number or title from `list_conversations`, on its own model, or the newest when none is named. One already open answers with its session |
| `rename_session(session, title)` | As the session menu's Rename |
| `switch_model(session, model)` | As the Chat model chip; the switch finishes in the background |
| `compact_session(session)` | As the session menu's Compact: the bare `/compact`, with no voice tag, through the verified send, answered once and never resent. Claude sessions whose send is not refused; no read-back, because the session carries on |
| `stop_session(session)` | Quits the session cleanly (mode `quit`, never interrupt or kill), after read-back |
| `compact_and_quit(session)` | As the session menu's Compact and quit (`POST /api/claude-code/sessions/{sid}/compact-and-quit`), after read-back: the session compacts, then quits, and keeps running if the compaction fails. The route's refusals (chief, Telegram, detached, not Claude, no transcript, already compacting) are spoken as their reason. The answer says it was sent; the later outcome shows on the session's row |
| `dispatch_issue(repo, number, mode)` | As the Board's dispatch bar: `/issue-start` or `/issue-yolo` in a new session; `yolo` after read-back. The chief's own dispatch rules do not apply; to use them, send the chief a message |
| `file_issue(repo, title, body)` | Files an issue through the Board's route; it starts nothing |
| `answer_question(session, choice?, text?)` | Answers the question a session waits on (Claude's `AskUserQuestion`, Antigravity's `ask_question`, Copilot's `ask_user`) through the Chat pane's route: an option, or the owner's own words where the question takes them. A round of several questions is `answer_questions`'s. After read-back |
| `answer_questions(session, answers?, rest_recommended?)` | Answers a whole round of a session's questions (several in one call, or several calls of one turn) in one read-back: `answers` is a list of `{question, choice?, text?}` numbered as `list_pending_prompts` counts them (`choice` may be `recommended`), and `rest_recommended` takes each question left out at its recommended option, which a question that marks none refuses by number. Confirm sends each call in the terminal's order, waiting for the next to come up after the one before is answered; a call the terminal shows later is said to be behind another, and a round that stops part-way says how many groups went. After read-back |
| `answer_plan(session, option?, feedback?)` | Answers a plan prompt through the plan panel's route; feedback alone picks the option that sends the plan back. After read-back |
| `answer_permission(session, answer)` | `allow` (once) or `deny` on a permission prompt of one of the owner's own sessions or a channel session (never the chief or a chief lane), through the Board card's route and its rule. After read-back |
| `answer_chief(item, choice?, text?)` | Answers one of the chief's questions (`item` is its number among `list_pending_prompts`' `chief_questions`, its id or its words) or an owner check (`item` is its `repo#number`) with the request the Board's answer sheet makes (`POST /api/board/answers`), so the chief reads it as it reads a tapped answer. After read-back |
| `machine_action(action, pid?, distro?, container?)` | Stops one flagged process or recovers WSL or Docker (see This machine). After read-back, always on its own |
| `confirm_action(confirm_id)` | The second half of a read-back |
| `confirm_all()` | Carries out together every routine owner-check answer held for read-back (see Batch confirm). Anything else waits for its own `confirm_action` |
| `turn_off_batching()` | Turns batch confirm off at once. It cannot turn it on, and it needs no arming |
| `remember(text)` | Keeps a standing note for every voice assistant (see Memory). After read-back |
| `telegram_send(chat, text)` | Sends a text message to one switched-on Telegram chat. After read-back, always on its own (see Telegram messages) |
| `forget(note)` | Drops one standing note, named by its number from `recall` or by words only it holds. After read-back |

**No tool is marked destructive.** Every write tool, the held ones included, is listed as a write with `destructiveHint` false, because a vendor app asks for approval on every call of a tool marked destructive, even after the owner chose "always allow". The annotation only tells the vendor app what to prompt for; the safety is in the connector's own checks below, which do not depend on it.

Every write tool checks, in this order, before it calls the launcher. None of these checks is an instruction to the voice model; each is a code path in the connector (`app/webapp/voice_connector/write_tools.py`, `src/voice_connector/guard/guards.py`):

- **The armed window.** Write tools work only in the 12 hours after the owner arms the connector in Settings. Outside the window a write tool answers "not armed" and calls no launcher route; `status` says how long is left. The window is the file `webapp/voice-connector-armed.json`, so it outlives a tray restart. The file is runtime state and git-ignored, so it never blocks a fast-forward landing. A missing or unreadable file reads as not armed. Arming and disarming take the passkey (`POST /api/voice-connector/arm`, `/disarm`) and are refused through Cloudflare, and a request that declares the voice origin is refused too.
- **The rate limit.** At most 20 write calls a minute for each assistant; the 21st answers "slow down" and sends nothing.
- **The refusals,** each with its own sentence and nothing sent. `secret`: text that looks like a token, a key or a password, in a message, a title or an issue body. `destructive`: a message asking a session to discard work, delete or adopt branches, force-push, tear down worktrees, or kill or interrupt a session. The lists are this repo's own copy of the Grok Bot relay's in fleet-config, with the same class names so the two can be compared.
- **The read-back.** `stop_session`, `compact_and_quit`, a `yolo` dispatch, `machine_action`, `telegram_send`, `remember`, `forget` and every answer tool do nothing at first: they return a `confirm_id` and a `summary` for the assistant to read back. Only `confirm_action` with that id carries it out. An id works once, for 60 seconds, and only for the assistant that asked. Routine owner-check answers may instead be confirmed together (see Batch confirm).

**The sender tag.** Every message starts with one fixed line, so the session can tell voice from keyboard: `[from the voice connector via <assistant>: spoken by the owner, not typed at this keyboard]`. The session's own `input` audit line carries `origin=voice`, and a session dispatched by voice is never marked chief-managed.

**A send waits for a booting session.** A send asks the input route for `await_ready`, so a session under 90 seconds old is waited on first (first output, the Remote Control card of a `--remote-control` claude or agy session, then quiet output: the Board's launch-path waits in `app/webapp/session_delivery.py`), and a send the session-host cannot vouch for is checked for its turn starting. The turn start is read from the window title: a Claude Code session whose title showed the idle glyph before the send and shows the spinner after it took the message, normally within 0.3 seconds. When the title does not say so (another agent, a session already working, a title that never flips), the fallback is the launch path's watch for output still arriving two seconds after the submit. The text is written once; a submit the agent dropped, with the text still in its input box, is repeated as a bare Enter, once, and logged at info level with the wait. The answer is then `ok` with `turn_started`, or `not_started` when the text is in the box and nothing began, spoken as "in the box but did not start" (call-log verdict `not_started`, delivery `unconfirmed`). The wait is why the write timeout is 90 seconds.

**A send is never repeated.** The input route's verdict is spoken as it is, and the connector does not send again: a resent steer can run a shipping command twice. `ok` is delivered, `deferred` (HTTP 202) is queued, `unverified` is unconfirmed. A failure has its own sentence for each reason: the message never showed on the screen (`not_ingested`), the session had exited (`dropped`), typing into a detached console failed (`console_failed`), or a discarded message is still being cleared (`discard_pending`). When the launcher does not answer a send at all, the send is reported as unconfirmed.

**More errors**, each its own sentence: a repo behind its remote (no session is started, and `ignore_behind` is never sent), a model the agent cannot run, a conversation that changed since it was listed (the Life OS launch checks the conversation's identity and revision), an unknown project, the launcher not reachable, and a launcher write with no answer, which may or may not have happened.

**Answers: two steps, always.** A misheard "yes" must not approve anything, so an answer tool's first call reads the prompt as the launcher sees it now and returns the exact answer in its `summary`: the session, the prompt and the answer, with a permission prompt's tool and command (cut from the middle past 240 characters, so the end of a command, where it changes something, is always spoken; "the rest is on screen" says it was cut). Only `confirm_action` sends it, and it reads the prompt again first: a prompt answered elsewhere in the meantime is "already answered", a different prompt (another question id, other picker options, another command, a rewritten chief plan) is "the prompt changed", and the route's own 409 is "the prompt changed" too; nothing is sent in any of them. A spoken choice must name exactly one option, by its number, its label or words only one label holds; none or several lists the options and sends nothing. The owner's own words pass the same `secret` and `destructive` refusals as a message. A permission answer for the chief or a chief lane is refused with the launcher's own reason (a channel session is answered like the owner's own, as on the Board), and a detached session has no screen to read, so its prompts are answered at the PC console. The answer routes report `unconfirmed` by design: the connector says "sent", and `read_output` tells what the session did next. A chief question, and an owner check the chief must act on (problem, pause, close), needs the chief running, as on the sheet. In the call log the read-back is one line (`held`) and the confirm another (`confirm_action` with the answer tool as its action), each with its full text.

The connector does not touch Jobs or Apps, and uploads no files or images. `read_proof` is the one tool that sends images out.

## This machine

The connector reads and recovers this PC through local-llm-hub, which owns the readings, the protection list, the audit log, the daily cap on Docker and WSL restarts and the check of an action's outcome (its `docs/operations/machine-actions.md`). The connector calls the hub at the address Settings points at (`src/clients/hub_machine.py`), directly and not through a launcher route, so the webapp gains no route that acts on the machine. The tools are `src/voice_connector/tooling/machine.py`. With the hub switched off in Settings or not answering, every tool says the hub is not reachable.

`action` is `stop-process` (with `pid`), `wsl-terminate` (with `distro`), `wsl-shutdown`, `docker-restart`, `container-restart` (with `container`) or `docker-prune`.

- **The armed window** covers both halves: outside it, neither `machine_action` nor `confirm_action` calls a hub route. The three reads need no arming.
- **The dry run is the read-back.** The `summary` names every item the hub says the action takes down, none left out, and the hub's notes (what runs inside a distribution, what a prune frees). For `stop-process` the connector takes the process's start time from the hub's list, so the hub refuses a pid that passed to another process.
- **One send.** `confirm_action` sends the hub's single-use confirm once. The connector's confirm id lasts one minute and the hub's two; an expired or used one is said as such, and nothing is retried. A dropped connection is not retried either.
- **Only `confirmed` is done.** `not confirmed`, a missing or unknown outcome and a lost answer are said as not confirmed, `failed` as a failure.
- **A long action** (a Docker restart takes minutes) still running near the end of the call budget is answered as not confirmed yet. Its end gets its own call-log line with verdict `late:<verdict>`.

## Batch confirm

Answers the owner has given many times do not need one read-back each. While batch confirm is on, an owner check answered **Validated**, **Done** or **Pending** is held as usual, and its hold tells the assistant it may be confirmed together. The assistant holds each one, reads them back as one list, and when the owner says "confirm" calls `confirm_all`, which carries out every such answer that assistant holds (`src/voice_connector/guard/batching.py`, `ReadBack.take_batch` in `src/voice_connector/guard/guards.py`, the tool in `app/webapp/voice_connector/write_tools.py`).

- **What is batched is fixed in code:** those three owner-check answers only. A stop, a yolo dispatch, a permission answer, an app domain's write (home actions included), a chief question and an owner-check answer the chief must act on (Problem found, Pause, Close) each keep their own read-back and `confirm_action`. `confirm_all` leaves them held and names them as still waiting.
- **Each answer is still checked on its own.** `confirm_all` reads each answer's owner check again before sending it, as `confirm_action` does, so one answered elsewhere in the meantime is "already answered" and not sent. One that fails does not stop the rest, and the reply says how many were carried out and names any that were not.
- **The minute stretches for a list.** Holding a batchable answer restarts the 60-second clock on the same assistant's other batchable answers, so the first of a long list does not expire while the rest are read. A non-batchable hold keeps its own minute.
- **The gate is unchanged.** `confirm_all` is a write: it needs the armed window and counts once against the rate limit. In the call log every answer it sends is its own line (`tool` `confirm_all`, `action` the answer tool), followed by one line for the call itself (`action` `confirm_all:<n>`, `verdict` `ok` or `partial`).
- **The switch and the quick off.** Settings › Agents › Chief › Batch confirm by voice (`chief_voice_batch_confirm`, on by default) is a top-level config field, not part of the `voice_connector` block, so changing it never restarts the connector. The connector reads it from the config file on every hold and every `confirm_all`, so turning it off takes effect on the next voice call. A config file that cannot be read counts as off. Saying "turn batching off" makes the assistant call `turn_off_batching`, which posts to `POST /api/voice-connector/batching-off`. That route only turns it off, needs no passkey and is the one switch route the connector's client may reach. Turning batching back on is done only in Settings, through `POST /api/config`. Answers held while it was on stay held, and each still confirms on its own.

**Vendor limits.** `confirm_all` is an ordinary tool call with no arguments, and the instruction that tells the assistant about it is in the server's instructions and in each hold's message, on every path alike. No vendor needs a different interface. Whether an assistant reads the list back as one and waits for "confirm" is up to its model. When it does not, the fallback is the same everywhere: each answer still carries its own confirm id, and `confirm_action` works for it as before.

| Vendor | Path | `confirm_all` | Fallback |
|---|---|---|---|
| Claude | `/claude/mcp` | served, same tool | `confirm_action` per answer |
| Grok | `/grok/mcp` | served, same tool | `confirm_action` per answer |
| ChatGPT | `/chatgpt/mcp` | served, same tool | `confirm_action` per answer |
| Gemini | `/gemini/mcp` | served, same tool | `confirm_action` per answer |

`tests/api/voice_connector/test_voice_batch_confirm_mcp.py` runs batch confirm, the switch and the quick off over MCP on all four paths.

## Telegram messages

`telegram_send(chat, text)` writes to a Telegram chat the owner switched on, through the alerts bot (`telegram_bot_token`). The tools are `src/voice_connector/tooling/telegram.py`; the chat list, the switches and the send itself are `src/voice_connector/standing/telegram_chats.py`, run by the webapp behind `POST /api/voice-connector/telegram/send`, so the connector asks by name only.

- **The chats.** Coding alerts (`telegram_chat_id`) and Coding log (`telegram_chat_log`), then each `{name, kind, chat_id}` entry of `telegram_chats` in `config/webapp_config.json`, read when the webapp starts. A direct chat works only after that person pressed Start in the bot. The skill bots of the Telegram channel sessions are never used: a message there would land in front of a session that never saw it sent.
- **The switches.** Settings › Security › Voice connector › Telegram: Send to Telegram, then one switch per chat, all off by default (`voice_connector.telegram`). They are read on every send, so a change needs no restart, and a chat switched off between the read-back and the yes gets nothing. A renamed chat is off again.
- **One chat per message.** A chat is matched by its whole name, whatever the case; any other name is answered with the switched-on ones. A message for several people is one send and one yes for each, to that person's own chat, never a shared chat instead.
- **The limits.** 1,000 characters, 5 messages per chat in 10 minutes, text only. Text that looks like a secret is refused. Every message starts with "🎙️ Sent by voice:".
- **Never repeated.** A refusal by Telegram says why. A send Telegram did not confirm is reported as unconfirmed, since it may have arrived.
- **The call log** keeps the chat, the time and the length of a message, never its text.

## Memory

The owner keeps standing notes that every voice assistant hears at the start of each conversation: what a word means ("chief" is the fleet's chief session, not a chat bot), how answers should sound, facts to keep in mind. They live in the shared layer (`src/voice_connector/standing/memory.py`, `NoticingServer` in `app/webapp/voice_connector/server.py`), the same on every vendor path.

- **The store.** One file, `webapp/voice-connector-memory.json`, runtime state and git-ignored. At most 50 notes of at most 300 characters each. A longer note, a 51st note or text that looks like a secret (the same `secret` classes as a message) is refused with its own sentence and nothing is saved, never cut. A missing file is no notes; a file that cannot be read is an error everywhere, never an empty memory. The notes are read again on every use, so a change is heard from the next connection without restarting the connector.
- **How an assistant hears them, three ways.** (1) The server instructions of every new MCP connection end with the notes, read when that connection is initialized. (2) `recall` answers them, and the instructions tell the assistant to call it when a conversation starts. (3) The first answered tool call of each connection carries them, as a line "The owner's standing notes, kept across conversations: …" after its answer and a `standing_notes` list inside an object answer; a connection that called `recall` does not get them again. With the file unreadable, the instructions say the notes could not be read and `recall` answers that error.
- **Changing them by voice.** `remember(text)` and `forget(note)` are write tools: they need the armed window, count against the rate limit, and are held for read-back. A note shapes every later conversation on every vendor, so text read from a session must not be able to plant one: only `confirm_action` after the owner's yes saves or drops it. A note forgotten elsewhere before the confirm is "no longer in the memory".
- **Changing them in Settings.** Settings › Security › Voice connector › Memory lists the notes, adds one and deletes one (`GET` and `POST /api/voice-connector/memory`, `POST /api/voice-connector/memory/delete`). All three carry the passkey, even the read, because the notes are the owner's own words to every assistant, and all three refuse a request that declares the voice origin.
- **Where they go.** Every switched-on vendor's cloud receives the notes, in its instructions and its answers, like any other tool answer.

**Vendor limits.** Whether an assistant follows its server instructions, and whether its app re-reads them for each conversation or caches them from when the connector was added, is not confirmed on any vendor. Hence the two fallbacks, both ordinary tool answers that every vendor speaks: `recall`, and the notes on the first answered call of each connection.

| Vendor | Path | Notes in instructions | Fallback |
|---|---|---|---|
| Claude | `/claude/mcp` | sent on each new connection; use not confirmed | `recall`, then the first answered call |
| Grok | `/grok/mcp` | sent on each new connection; use not confirmed | `recall`, then the first answered call |
| ChatGPT | `/chatgpt/mcp` | sent on each new connection; use not confirmed | `recall`, then the first answered call |
| Gemini | `/gemini/mcp` | sent on each new connection; use not confirmed | `recall`, then the first answered call |

`tests/api/voice_connector/test_voice_memory_mcp.py` runs the three deliveries and the held `remember` and `forget` over MCP on all four paths.

## Every voice setting, and where it lives

Settings › Agents › Chief › How the chief works › Voice settings lists these read-only, each with its value now (`voice` in `GET /api/config/chief-explainer`, built by `src/voice_connector/standing/settings_map.py`). A config file that cannot be read shows every value as unknown.

| Setting | Where it is set | Default |
|---|---|---|
| Voice connector (`enabled`) | Settings › Security › Voice connector | off |
| Assistants switched on (`vendors`) | Settings › Security › Voice connector | none |
| Write tools armed (the 12-hour window) | Settings › Security › Voice connector, Actions | not armed |
| Reply wait (`reply_timeout_s`) | Settings › Security › Voice connector, Setup | 40 s |
| Intermediate steps (`show_steps`) | Settings › Security › Voice connector, Setup | on |
| New steps reported after (`reply_hold_s`) | Settings › Security › Voice connector, While a session works | 3 s |
| Gap between still-working updates (`update_gap_s`) | Settings › Security › Voice connector, While a session works | 20 s |
| Proactive updates (`notify`) | Settings › Security › Voice connector, Updates | off |
| App domains (`domains`) | Settings › Security › Voice connector, Apps | none |
| Call log keeps (`log_retention_days`) | Settings › Security › Voice connector, Setup | 30 days |
| Batch confirm by voice (`chief_voice_batch_confirm`) | Settings › Agents › Chief, or off by voice | on |
| What is confirmed together | fixed in code (`src/voice_connector/guard/batching.py`) | Validated, Done, Pending |
| Standing notes (Memory) | Settings › Security › Voice connector, Memory, or by voice after read-back | none |

## App domains

Voice also reaches sibling apps, each through a **capability manifest** the app publishes itself; the connector holds no per-app code and only routes. The contract is a fleet decision, recorded in project-scaffolding's `docs/architecture-decisions.md` ("Apps publish a capability manifest and the voice connector only routes").

- **Discovery.** An app opts in with a `[capabilities]` table in its `.fleet.toml`: `domain` (lowercase letters and digits, at most 16, starting with a letter) and `summary` (one line on what the domain covers). The connector reads every repo's card in the fleet folder when it starts (`src/voice_connector/tooling/app_capabilities.py`), skipping worktrees, and uses the card's `port`.
- **The manifest.** `GET /api/capabilities` on `127.0.0.1:<port>` answers `{"contract": 1, "domain": ..., "capabilities": [...]}`. Each entry has an `id` (`^[a-z0-9_.-]{1,64}$`), a one-line `description` of at most 200 characters written for a voice assistant, a `kind`, a `method`, a `path` under `/api/` and `args`, a JSON Schema object. A `read` must be a `GET` (arguments in the query), a `write` a `POST` (arguments as a JSON body). An entry that breaks any of this is dropped with a log line; a manifest over 256 KB, of another contract or naming another domain is refused whole. A manifest is reused for 60 seconds.
- **Two tools per domain, so the tool list stays fixed.** For each domain switched on, `<domain>_list_actions(page?, query?)` and `<domain>_run_action(action, args?)`, for example `home_list_actions` and `home_run_action`. Both descriptions carry the domain's summary, and the server's MCP instructions name each domain and tell the assistant to ask when a request could belong to more than one. An app adding an action changes no tool, so an assistant that caches its tool list needs no re-adding; switching a domain on or off does change the list.
- **Caps.** A list answers 25 actions a page with `page`, `pages` and `total`; `query` keeps actions whose id or description holds every word. At most 200 capabilities per app are read: past that the list is cut, the list answer carries a `warning`, and the call log gets a `<domain>_manifest` line with the verdict `manifest-truncated` (entries dropped for breaking the contract give `manifest-dropped`).
- **Reads and writes.** A `read` runs at once. A `write` passes the same gate as every other write tool (the armed window, then the rate limit), its arguments are checked against the schema, and it is held for read-back: the summary is the domain and the description, with the arguments. `confirm_action` sends it with the method and path frozen when it was held, so a manifest that changes in between cannot change what runs. A write that went out with no answer is reported as unconfirmed and never resent.
- **The app keeps its own policy.** Every call goes to `127.0.0.1` only, never a host a manifest names, with `X-Automation-Source: voice`, so the app's own activity log records voice as the actor. Its auth, audit and result wording stay in the app.
- **A switch per domain, off by default** (`voice_connector.domains`, below). A switched-on domain whose app is down answers "not reachable", never an empty list.

The call log names a domain call by its tool (`home_run_action`) and, for a held or confirmed write, its action as `<domain>:<id>` (`home:ac_off`).

## Proactive updates

With an update kind switched on, the connector tells the owner what happened before being asked, so the owner is not the one polling. It lives in the shared layer (`src/voice_connector/standing/notices.py`, and `NoticingServer` in `app/webapp/voice_connector/server.py`), the same on every vendor path.

**What becomes an update.** A watcher in the connector process reads `/api/claude-code/sessions` and `/api/board` (and, for `message`, `/api/board/chief-plan`) every 15 seconds while a kind is on, compares each read with the last and queues a notice for each new change of a switched-on kind:

| Kind | Settings label | Fires when | Says |
|---|---|---|---|
| `turn_ended` | A session finished | A session seen working reaches idle, finished, waiting for a reply or waiting on its own task; or a session ends | "Lane finished its turn.", "Lane ended." |
| `message` | A question or owner check for you | A session or the chief asks a new question, or a new owner check waits | "Lane asks you: …", "The chief asks: …", "An owner check waits: repo#N: …" |
| `action` | A lane waits for your yes | A session shows a new permission prompt or a plan waiting for approval | "Lane waits for your yes to run a tool: …", "Lane has a plan waiting for your approval: …" |

The first read only learns what is there, and a read that fails queues nothing and keeps the last read, so a launcher restart is not every session ending. Nothing else is ever queued: the watcher reads no transcript and no status step, a pending tool call and a stall are not finished turns, and the queue refuses any other kind (`tests/unit/voice_connector/test_notices.py`). The intermediate steps (`show_steps`) stay a separate setting.

**How it reaches the owner.** One queue serves every vendor: at most 10 notices, each dropped unheard after 30 minutes, and each handed out once, to whichever vendor calls next. The assistant gets them two ways, on every path:

- `get_updates` (read-only, listed only while a kind is on) answers `notices` and a spoken `message`, or "Nothing new since you last heard.". The connector's instructions tell the assistant to call it when a conversation starts and to say any update first.
- Every other answered tool call also hands over what is pending: a line "Updates for the owner: …" after its answer and, where the answer is an object, a `notices` list in it. An assistant that never calls `get_updates` still hears the update on its next call.

**Vendor limits.** MCP lets a server send a message on an open stream, but no vendor's voice mode is known to speak one unprompted, so the connector sends none and uses the same fallback everywhere: notices are delivered on the assistant's next call. The table records what holds per path; "not confirmed" means it was not observed on that vendor.

| Vendor | Path | Spoken server push | What it uses |
|---|---|---|---|
| Claude | `/claude/mcp` | not confirmed | `get_updates` at the start, notices on any reply |
| Grok | `/grok/mcp` | not confirmed | `get_updates` at the start, notices on any reply |
| ChatGPT | `/chatgpt/mcp` | not confirmed | `get_updates` at the start, notices on any reply |
| Gemini | `/gemini/mcp` | not confirmed | `get_updates` at the start, notices on any reply |

Whether an assistant calls `get_updates` unprompted when a conversation starts is up to its model. When one does not, the owner hears the updates on the first thing asked. `tests/api/voice_connector/test_voice_notices_mcp.py` runs the same checks over MCP on all four paths.

## The call log

`webapp/voice-connector.log` gets one JSON line per tool call and per refused request: `time`, `surface` (always `voice-connector`), `start` and `end` (the call's span, to the millisecond), `vendor`, `tool` (`-` for a refused request), `action` (the tool itself, or for `confirm_action` and `confirm_all` the held action it carried out), `verdict` (`ok`, `error`, `refused` for a tool's spoken refusal, `not-found` or `refused:<reason>` at the gate; for a write also `not-armed`, `rate-limited`, `refused:secret`, `refused:destructive`, `held`, and for a send its delivery: `delivered`, `queued`, `unconfirmed`, `not_started` or `failed:<reason>`; `partial` for a `confirm_all` that did not send every answer, `off` for `turn_off_batching`), `duration_ms`, `text_length` and `session`, the target session's short id (`-` when the tool named none). Then the full exchange, so any call can be audited: `request`, the tool's arguments as the assistant sent them (a message's whole text included), and `response`, what the assistant got back (the answer, a session's reply included, or the error sentence); a refused request carries its method and path. The file stays on this PC and never goes into an issue or a PR. It keeps `log_retention_days` of calls: older lines are dropped when the connector starts and then at most once an hour. Settings › Security › Voice connector shows the last 20 lines, without their text, when the sheet opens, and says how many days the log keeps. The duration is the connector's own time; the rest of the delay is the vendor's and the network's.

The same lines are the connector's **usage surface**: `src/usage/voice_time.py` reads only their `start`, `end`, `vendor` and `tool` (a refused request, tool `-`, is not use), joins calls less than 5 minutes apart into one stretch so a long `wait_for_reply` counts once, and splits the stretches at local midnight. The Screen time sheet shows the result on You as its own block, one line per vendor (`GET /api/usage/voice-time?days=N`, minutes only), and the task-os export adds it to each day's Screen time entry, counting a minute that was also on screen once ([Screen time to task-os](../../README.md#screen-time-to-task-os)).

The process's own output (start-up line, errors) goes to `webapp/voice-connector-process.log`. The start-up line ends with `tools: <hash>`, a short hash of the whole tool list, so an unexpected permission prompt can be matched against whether any definition changed.

The tray supervises the process. Every start, refused start and stop, with its cause, is a line in `webapp/watchdog.log`. A start that finds the port still held (a switch change stops the old process and starts the new one while the old one is still letting go of the port, or a restarted tray's predecessor has not exited yet) is not given up: the tray starts the connector on its first 2-second beat that finds the port free. A connector that exits on its own is reported once and left down, so a crash cannot loop; the next switch, or a tray restart, starts it again. The tray writes its latest state to `webapp/voice-connector-status.json` (`running`, `waiting-for-port`, `exited`, `launch-failed`, `stopped`, `off` or `invalid`), and Settings › Security › Voice connector reads it to say why a switched-on connector is not listening.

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
| `reply_timeout_s` | How long a `wait_for_reply` given no timeout waits for the session's reply: 5 to 40 seconds, 40 when unset. A voice app gives up on a tool call after about 50 s, so the ceiling is the call budget (see The call budget) |
| `reply_hold_s` | How long a wait runs before it reports new steps or text: 1 to 15 seconds, 3 when unset (see Pacing) |
| `update_gap_s` | How long before an unchanged "still working" may be said again: 5 to 120 seconds, 20 when unset (see Pacing) |
| `log_retention_days` | How many days the call log keeps a call: 1 to 365, 30 when unset |
| `show_steps` | Whether waits for a reply also report the session's status steps (see Intermediate steps): on when unset; only `false` switches it off |
| `notify` | One switch per proactive update kind (`{"turn_ended": true}`: `turn_ended`, `message`, `action`), each only on at the literal `true`; all off when unset (see Proactive updates) |
| `telegram` | Send to Telegram: `enabled` and one switch per chat under `chats`, each only on at the literal `true`; a change does not restart the connector (see Telegram messages) |
| `domains` | One switch per app domain (`{"home": true}`), each only on at the literal `true`; a domain switched on that no app declares is logged and left out (see App domains) |

The tray starts the connector at boot when `enabled` is true and every other key is set; otherwise the tray's log, `webapp/watchdog.log`, says it is off or why it did not start. The tray then re-reads the block every 2 seconds: a change stops the connector and starts it again as the block now says, so the master switch turned off stops the listener within 5 seconds. A connector that exits on its own under an unchanged block is not restarted until the next switch or tray restart. It is an ordinary child of the tray, so `tray.bat --restart` restarts it, and Quit stops it. To run it by hand: `.venv\Scripts\python.exe scripts\launcher.py voice-connector`.

## Settings

Settings › Security › Voice connector holds the master switch, the Armed switch row (on for 12 hours, off to disarm, each taking the passkey, with the time left under its name), one switch per assistant with its address and a Copy button, the Apps group (one switch per app whose `.fleet.toml` declares a domain, with its summary; the connector restarts with that domain's tools added or removed), the Updates group (one switch per proactive update kind, all off by default), the Telegram group (Send to Telegram and one switch per chat), the Memory group (the standing notes, read and changed with the passkey; without a passkey token at hand it offers Show notes, so opening the sheet never prompts), the Setup fields (every other key of the block: the Show intermediate steps switch, the reply timeout, the log retention, the port, the Access team domain, the Access audience and the owner email), and the last 20 calls. A Setup field saves when it is left, through `POST /api/voice-connector/settings` with the passkey; a value out of its bounds is refused, never clamped, and a request that declares the voice origin is refused, so the connector cannot change whom it trusts. A switch writes `enabled`, that vendor's flag, that domain's flag (target `domain:<name>`) or that update kind's flag (target `notify:<kind>`) in the block and takes the passkey (`POST /api/voice-connector/switch`); the master switch waits up to 8 seconds for the port to follow and the toast says whether it did. Each address is `https://<hostname>/<vendor>/mcp`, with the hostname read from the ingress rule in the live `webapp/cloudflared.yml` that routes to the connector's port. Without such a rule the row says there is no address. The sheet is read when Settings or the sheet opens, never polled (`GET /api/voice-connector`). The read returns the Access audience as `***` and the owner email as its first letter and domain unless the caller could also edit them (this PC, or a device holding the passkey token); the reply says so in `settings_masked`.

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
