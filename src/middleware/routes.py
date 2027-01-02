"""Which paths skip auth, and which are terminal-grade (Tailscale, passkey)."""

from __future__ import annotations

from typing import Callable, Optional, Tuple

AUTH_EXEMPT_PREFIXES = ("/static/", "/healthz")
# /push-sw.js is the push service worker: public code with no secret in it,
# fetched by the browser on its own, where no bearer header rides along.
AUTH_EXEMPT_EXACT = frozenset({"/", "/healthz", "/api/login", "/push-sw.js"})


def is_screen_path(path: str) -> bool:
    """The screen view's HTTP routes. They show the whole desktop, so the LAN
    override that admits the other terminal routes does not reach them."""
    return path.startswith("/api/screen/")


def is_webhook_hook_path(path: str) -> bool:
    """``POST /api/jobs/<id>/hook`` authenticates itself via the
    job's provider-specific signature, never the bearer token — an external
    service (GitHub, Stripe, …) can't carry it, and the whole point is a URL
    that's safe to hand to a third party in plaintext.
    """
    return path.startswith("/api/jobs/") and path.endswith("/hook")

# Gated-endpoint inventory driving terminal_guard_level, as a table of
# ``(predicate, level, comment)`` instead of an accreting if-chain (one check
# per feature/issue number) — a new gated endpoint is one row here, and the
# full inventory stays scannable in one place instead of spread across prose
# comments. Order matters only in that the first matching predicate wins;
# in practice every predicate here targets a disjoint path shape.
#
# The rule a new route is measured against: anything that spawns a
# coding session, or reads or injects terminal-grade content, is passkey-gated.
# Starting an app or a job (/api/apps, /api/jobs) is ordinary launcher work
# and stays on the bearer token.
_TerminalGuardRule = Tuple[Callable[[str], bool], str, str]

_TERMINAL_GUARD_RULES: Tuple[_TerminalGuardRule, ...] = (
    (
        lambda p: p.startswith("/api/webauthn/"),
        "tailnet",
        "WebAuthn ceremony endpoints — Tailscale-only; no passkey check (that's what they issue).",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/image"),
        "passkey",
        "Coding-tab image paste into a live PTY.",
    ),
    (
        lambda p: p.startswith("/api/package-sync/"),
        "passkey",
        "Package sync: a run commits a pin, installs it, runs each repo's gate and "
        "pushes with this computer's git sign-in. The list at /api/package-sync and "
        "the count at /api/package-sync-progress stay token-gated, so the Code card "
        "draws without a passkey.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/large-file"),
        "passkey",
        "Compose-bar large-file attach (#1430): writes a file of up to "
        "large_upload_max_mb into a session's project, the same reach as /image.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/input"),
        "passkey",
        "Board drill-down (#301): reply proxy writes into a live PTY.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/compact-and-quit"),
        "passkey",
        "Session menu Compact and quit: types /compact into a live PTY, then stops the session.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/chief-lane"),
        "passkey",
        "Session menu Hand to chief and Release from chief: moves who a session "
        "reports to, so whose word steers it next.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and "/pending-input/" in p,
        "passkey",
        "Chat queued chip: discarding a pending message presses keys in a live "
        "PTY, the same write power as /input.",
    ),
    (
        lambda p: p.startswith("/api/board/sessions/") and p.endswith("/steer"),
        "passkey",
        "Board drawer Pause and Continue: types a fixed steer into a live PTY, "
        "the same write power as /input.",
    ),
    (
        lambda p: p.startswith("/api/board/sessions/") and p.endswith("/restart"),
        "passkey",
        "Board drawer Restart: stops a chief lane and spawns a coding session "
        "resuming its conversation.",
    ),
    (
        lambda p: p.startswith("/api/board/sessions/") and p.endswith("/exchange"),
        "passkey",
        "Board drill-down (#301): last-exchange surfaces transcript text (terminal-grade content).",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/transcript"),
        "passkey",
        "Coding-tab transcript view (#953): the whole conversation, terminal-grade content.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/answer"),
        "passkey",
        "Chat question card (#1149): types an answer into a live PTY or console — "
        "the same write power as /input.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/interrupt"),
        "passkey",
        "Session menu Stop: presses Esc in a live PTY, the same write power as /input.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/plan-picker"),
        "passkey",
        "Chat plan card (#1151): reads the plan picker, and the plan, off a live "
        "terminal screen — terminal-grade content.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/plan-answer"),
        "passkey",
        "Chat plan card (#1151): types a plan answer into a live PTY — the same "
        "write power as /input.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/permission-prompt"),
        "passkey",
        "Board permission card: reads a permission prompt's command off a live "
        "terminal screen, terminal-grade content.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/permission-answer"),
        "passkey",
        "Board permission card: types Allow once or Deny into a live PTY, the same "
        "write power as /input.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/resume-sessions"),
        "passkey",
        "Chat resume card (#1300): lists the project's conversations by title "
        "and first prompt, read from the transcripts: terminal-grade content.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/resume"),
        "passkey",
        "Chat resume card (#1300): types `/resume <id>` into a live PTY, the "
        "same write power as /input.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/model"),
        "passkey",
        "Chat model chip: types `/model <id>` into a live PTY and answers the "
        "agent's switch dialog, the same write power as /input.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/context"),
        "passkey",
        "Overlay context ring (#1223): reads a live terminal screen (the same read "
        "as /plan-picker) — terminal-grade content, however small the answer.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/transcript/entry"),
        "passkey",
        "Coding-tab transcript copy (#985): one turn's uncapped text — the same "
        "sensitivity as /transcript above, and a distinct row because it does not "
        "end with '/transcript' so the rule above does not already cover it.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/transcript/diff"),
        "passkey",
        "Chat per-step diffs (#1349): one edit's whole diff out of the transcript, "
        "fetched on demand: the transcript's own sensitivity.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/changed-files"),
        "passkey",
        "Session Changed files (#1349): every file a session edited, with counts, "
        "folded from the transcript: the transcript's own sensitivity.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/links"),
        "passkey",
        "Session Links: every URL a session's transcript mentioned, "
        "credential-looking query strings removed: the transcript's own sensitivity.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/background-tasks"),
        "passkey",
        "Session Background tasks (#1955): what a session launched in the background "
        "and a task's output tail, read from its own transcript and task files: "
        "terminal-grade content.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/changed-files/diff"),
        "passkey",
        "Session Changed files (#1349): one file's edits out of the transcript — "
        "a distinct row, since it does not end with '/changed-files'.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/changed-files/content"),
        "passkey",
        "Changed files' File view (#1689): one changed file's text off the disk, "
        "jailed to the session's own edited set: terminal-grade content.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and "/repo-changes" in p,
        "passkey",
        "Session repo diff (#3256): the session checkout's git working tree and one file's "
        "diff, read-only: the repo's own contents, as sensitive as the transcript.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/brief"),
        "passkey",
        "Session brief: the text a lane was dispatched with, as /api/board/playbooks/ guards it.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/changes/") and p.endswith("/discard"),
        "passkey",
        "Show changes' discard: throws away working-tree edits and moves files to the "
        "Recycle Bin, an owner-only write.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/changed-files/open"),
        "passkey",
        "Changed files' Open on PC (#1689): opens a changed file in the PC's editor. "
        "The route itself also refuses anyone but the PC (403).",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/transcript/image"),
        "passkey",
        "Chat transcript images (#1265): a pasted image or screenshot out of the "
        "transcript, decoded on demand — the transcript's own sensitivity.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/transcript/file"),
        "passkey",
        "Chat sent files (#1530): a file a Claude SendUserFile call named, read "
        "from disk through the outbox's guards: the transcript's own sensitivity.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and (
            p.endswith(("/files/probe", "/files/raw", "/files/folder")) or "/files/folder/" in p
        ),
        "passkey",
        "Chat file chips: whether a file a reply names may be shown, its bytes, "
        "and the folder view's listing and reads, from disk through the outbox's "
        "guards: the transcript's own sensitivity. Opening a folder on the PC "
        "also refuses anyone but the PC (403).",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and (
            p.endswith("/outbox") or "/outbox/" in p
        ),
        "passkey",
        "Chat sent files (#1530): a session's outbox list and one file's bytes. "
        "The POST that fills it is loopback-only in its handler, so this row "
        "only ever admits the phone to read.",
    ),
    (
        lambda p: p.startswith("/api/jobs/") and "/runs/" in p and (
            p.endswith("/outbox") or "/outbox/" in p
        ),
        "passkey",
        "Job sent files: a run's outbox list and one file's bytes, the session "
        "outbox's sensitivity. The POST that fills it is loopback-only in its "
        "handler, so this row only ever admits the phone to read.",
    ),
    (
        lambda p: p.startswith("/api/board/proof/"),
        "passkey",
        "Board Done proof chip: a merged UI PR's walkthrough, real-app screenshots "
        "read from the machine-local store: the transcript's own sensitivity; "
        "and the owner's Looks fine on the proof judge's doubt. The lane's "
        "on-demand judge is loopback-only in its handler.",
    ),
    (
        lambda p: p == "/api/board/design-review"
        or (p.startswith("/api/board/issues/") and p[len("/api/board/issues/"):] not in ("start", "file")),
        "passkey",
        "The voice connector's plain reads: a private repo's issue text and comments, "
        "and design-review findings. The connector calls them from this PC.",
    ),
    (
        lambda p: p == "/api/board/issues/start",
        "passkey",
        "Board drill-down (#301): issue-start spawns a coding session.",
    ),
    (
        lambda p: p.startswith("/api/board/playbooks/"),
        "passkey",
        "Board playbooks: a saved lane brief's text (scope, queue, constraints) "
        "and its save, rename, edit and delete. The list at /api/board/playbooks "
        "carries no text and stays token-only for the Board's poll.",
    ),
    (
        lambda p: p == "/api/board/answers" or p.startswith("/api/board/answers/"),
        "passkey",
        "Board answers: removes labels and posts comments on GitHub with "
        "the owner's own gh account, and types into the chief's PTY.",
    ),
    (
        lambda p: p.startswith("/api/board/worktrees/") and p.endswith(("/keep", "/remove")),
        "passkey",
        "Board leftover worktrees: Remove deletes a working tree and its "
        "uncommitted work, Keep hides it from that decision.",
    ),
    (
        lambda p: p.startswith("/api/board/chief/") or p == "/api/board/chief-plan/prune",
        "passkey",
        "Fleet chief (#245): ensure spawns + types into a PTY, settings steer "
        "it — both terminal-grade; /answered (#1487) records what the answer "
        "sheet typed into it; /chief-plan/prune (#1866) rewrites the plan "
        "file the chief steers by, as /questions/{id}/dismiss does. Loopback (the daily job, the /chief skill) "
        "bypasses like everything else.",
    ),
    (
        lambda p: p == "/api/transcribe" or p.startswith("/api/transcribe/"),
        "passkey",
        "Voice dictation (#165/#168): the recording is as sensitive as terminal "
        "input — covers the single-shot proxy and the streamed/SSE session proxy.",
    ),
    (
        lambda p: p == "/api/ocr",
        "passkey",
        "Screenshot OCR (#171): extracted text drops straight into the terminal compose bar.",
    ),
    (
        lambda p: p in ("/api/tts/speak", "/api/tts/summarize"),
        "passkey",
        "Read-aloud hub TTS (#203/#206) + summarize-&-read (#210): both POST the "
        "agent's last reply — terminal content. /api/tts/health stays token-only "
        "so the SPA can decide button visibility even off-tailnet.",
    ),
    (
        lambda p: p.startswith("/api/documents/"),
        "passkey",
        "Settings > Documents: one document's text, read off the fleet's repos "
        "(the fleet guide, the decision register), which describe the home "
        "stack's internals. The list at /api/documents carries titles and times "
        "only and stays token-gated, so Settings can draw it without a passkey.",
    ),
    (
        lambda p: p.startswith("/api/diagnostics/"),
        "passkey",
        "Settings > Diagnostics: the launcher's own logs and the reasons for its "
        "forced restarts, which name sessions, paths and addresses.",
    ),
    (
        lambda p: p == "/api/skill-repo/file" or p.startswith("/api/skill-repo/file/"),
        "passkey",
        "Life OS private-content browser (#102): file read/delete/rename, and "
        "the conversation viewer's parsed read /file/transcript (#1119), "
        "surface gitignored private knowledge. The skills list stays token-gated.",
    ),
    (
        lambda p: (
            p == "/api/skill-repo/recap/launch" or
            # exactly /skills/{id}/launch — /conversations/launch has its own row
            (p.startswith("/api/skill-repo/skills/") and p.endswith("/launch")
             and p.count("/") == 5)
        ),
        "passkey",
        "Life OS skill launch (#102) + weekly-recap launch (#167): both spawn a "
        "coding session, so they are terminal-grade like /api/board/issues/start "
        "(#1036). The Life OS tab sends X-Terminal-Token on both.",
    ),
    (
        # exactly /skill-sources/{source}/skills/{id}/launch
        lambda p: (
            p.startswith("/api/skill-sources/") and p.endswith("/launch")
            and p.count("/") == 6
        ),
        "passkey",
        "A launch from a skill source beside Life OS spawns a coding session in "
        "that source's folder, so it is terminal-grade like the Life OS skill "
        "launch. The sources list stays token-gated.",
    ),
    (
        lambda p: (
            p.startswith("/api/skill-repo/channels/")
            and (p.endswith("/launch") or p.endswith("/restart"))
        ),
        "passkey",
        "Life OS Telegram channel launch (#1366) and restart (#1675): each "
        "spawns a coding session with a chat bot attached (a restart stops the "
        "old one first), so they are terminal-grade like the skill launch "
        "above. The profile list (GET /api/skill-repo/channels) carries no path or "
        "secret and stays token-gated.",
    ),
    (
        lambda p: p.startswith("/api/skill-repo/channels/") and p.count("/") == 4,
        "passkey",
        "Life OS Telegram bot settings (#1902): PATCH rewrites a bot's profile "
        "(its skill, relay switch and model), which steers what the next "
        "launch hands the bot, so it is as terminal-grade as the launch. Exactly "
        "/channels/{id}; the launch, restart and relay rows beside it keep "
        "their own suffix.",
    ),
    (
        lambda p: p.startswith("/api/skill-repo/channels/") and "/relay/" in p,
        "passkey",
        "Life OS Telegram relay (#1639): finds, resumes and steers a skill's "
        "conversations and reads their replies — terminal-grade. The routes "
        "also refuse every caller but the PC itself and demand the profile's "
        "relay token, so this row is the off-box backstop, not the gate.",
    ),
    (
        lambda p: p.startswith("/api/skill-repo/skills/") and p.endswith("/files"),
        "passkey",
        "Life OS per-skill file tree (#102) — same sensitivity as the file endpoint above.",
    ),
    (
        lambda p: (
            p.startswith("/api/skill-repo/skills/") and
            (p.endswith("/conversations") or p.endswith("/conversations/launch")
             or p.endswith("/conversations/resume-latest")
             or p.endswith("/conversations/model")
             or p.endswith("/conversations/pin"))
        ),
        "passkey",
        "Life OS conversation index (#727): the digest — topic and summary "
        "— is a distillation of terminal content, so it is gated exactly "
        "like the captures it summarises. Resume-latest (#1503) reattaches "
        "to one, so it carries the same gate; so does the sheet's read of the "
        "model one ran on (the transcript's own record), and a pin, which names "
        "a capture file.",
    ),
    (
        lambda p: p == "/api/skill-repo/archived" or p.startswith("/api/skill-repo/archived/"),
        "passkey",
        "Life OS archived conversations: the zombie cleanup's backup holds "
        "captures, so listing, reading and restoring them is gated like the "
        "captures themselves.",
    ),
    (
        lambda p: p.startswith("/api/skill-repo/calendar/"),
        "passkey",
        "Life OS Google Calendar picker: the owner's calendar names are private "
        "content, so listing them is gated like the other Life OS private reads. The "
        "connection row beside it (/api/google/connection) holds only a masked account.",
    ),
    (
        lambda p: p == "/api/skill-repo/conversations/search",
        "passkey",
        "Life OS conversation search (#727): searches the full capture text, so "
        "a hit can quote anything the terminal ever showed.",
    ),
    (
        is_screen_path,
        "passkey",
        "Screen view (#1520): the PC's desktop, live — whatever is on screen, "
        "terminals included, so terminal-grade. The /api/screen/ws stream is "
        "a WebSocket this middleware never sees; desktop_screen.screen_ws "
        "re-applies these legs inline.",
    ),
    (
        lambda p: p.startswith("/api/ports/") and p.endswith("/kill"),
        "tailnet",
        "Listener kill (#1002): force-kills whatever process owns the port, "
        "including :8446 and every live PTY under it — the same blast radius "
        "as the rows above, so it carries the same reachability requirement. "
        "No passkey — /api/ports/probe stays token-only so the Apps tab can "
        "still render the listeners panel off-tailnet, like /api/tts/health.",
    ),
    (
        lambda p: p.startswith("/api/system/restart/"),
        "tailnet",
        "PC load Restart: stops one allowlisted process (src/process_restart.py) "
        "by its id alone, resolved to pids server side. Far narrower than the "
        "listener kill above, so the same tailnet reachability without a passkey; "
        "the phone's health read (/api/system/health) stays token-only.",
    ),
    (
        lambda p: p.startswith("/api/web-push/"),
        "passkey",
        "Settings › Notifications: subscribing a device decides where Board events "
        "go, so it carries the passkey of the other private routes. "
        "GET /api/web-push (the public key) stays token-only.",
    ),
    (
        lambda p: p.startswith("/api/security/tunnels/") and p.count("/") == 4
        and p != "/api/security/tunnels/log",
        "passkey",
        "Settings › Security › Tunnels: POST /api/security/tunnels/{id} opens or "
        "closes an app's public endpoint, so it carries the passkey. The list, the "
        "log and a tunnel's cloudflared log stay token-only.",
    ),
    (
        lambda p: p == "/api/voice-connector/switch",
        "passkey",
        "Settings › Security › Voice connector: a switch publishes or withdraws the "
        "endpoint a vendor's voice mode reads every session through, so it carries "
        "the passkey. GET /api/voice-connector (switches, URLs, recent calls) stays "
        "token-only.",
    ),
    (
        lambda p: p in ("/api/voice-connector/arm", "/api/voice-connector/disarm"),
        "passkey",
        "Settings › Security › Voice connector: arming opens the 12-hour window in "
        "which a voice assistant can type into sessions, so arming and disarming "
        "carry the passkey and are refused over the public tunnel.",
    ),
    (
        lambda p: p == "/api/voice-connector/settings",
        "passkey",
        "Settings › Security › Voice connector: the setup fields decide the "
        "connector's port, which Access tokens it trusts and whose, how long it "
        "waits and how long its call log keeps every exchange, so an edit carries "
        "the passkey.",
    ),
    (
        lambda p: p == "/api/voice-connector/telegram/send",
        "passkey",
        "The voice connector's Telegram send, asked from this PC: it writes to other "
        "people as the owner, so any other caller needs the passkey and the public "
        "tunnel is refused. GET .../telegram/chats (names only) stays token-only.",
    ),
    (
        lambda p: p == "/api/voice-connector/memory" or p.startswith("/api/voice-connector/memory/"),
        "passkey",
        "Settings › Security › Voice connector › Memory: the owner's standing notes, "
        "which every voice assistant hears as the owner's own words at the start of "
        "every conversation, so reading and changing them carry the passkey.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/projects/") and p.endswith("/resume-sessions"),
        "passkey",
        "A project's past conversations by title and first prompt, read from the "
        "transcripts with no live session: terminal-grade content, like the "
        "session-keyed resume list.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/resolve-conversation/"),
        "passkey",
        "The #resume/<id> deep link: names the live session running a conversation "
        "and the project it belongs to, the first step of opening that session.",
    ),
)


def terminal_guard_level(path: str) -> Optional[str]:
    """Classify a request path's terminal-gating requirement.

    ``"passkey"`` — Tailscale-only **and** a valid passkey terminal token.
    ``"tailnet"`` — Tailscale-only (the WebAuthn ceremony endpoints).
    ``None``      — not a terminal endpoint; normal bearer-token rules apply.

    Driven by :data:`_TERMINAL_GUARD_RULES`.
    """
    for predicate, level, _comment in _TERMINAL_GUARD_RULES:
        if predicate(path):
            return level
    return None
