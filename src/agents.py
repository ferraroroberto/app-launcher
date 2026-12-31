"""Terminal-agent registries for Coding launches and loopback PTY clients.

The Coding tab launches one of several interactive terminal agents in
a project folder, all hosted by the same session-host PTY/remote
machinery:

- ``claude`` — Claude Code (the launcher's original agent).
- ``codex`` — OpenAI's Codex CLI (the Rust terminal agent; runs on the
  user's ChatGPT-plan login, not API-key billing).
- ``agy`` — Google's Antigravity CLI (the Go-based terminal agent that
  replaced Gemini CLI).
- ``copilot`` — GitHub Copilot CLI (GitHub's terminal-native agentic
  coding agent; authenticates in-session via ``/login``).
- ``pi`` — the Pi coding agent, launched under the ``claude-agent-sdk``
  provider so it runs on the Claude subscription (no API credits); see
  ``build_pi_flags`` and ``docs/sessions/pi-coding-agent.md``.
- ``grok`` — xAI's Grok Build CLI (the Rust terminal agent; browser
  OAuth or ``XAI_API_KEY``, both out-of-band like every other agent).

This module is the single source of truth for the agent id → command
mapping. ``AGENTS`` contains the coding agents exposed by the webapp;
``SESSION_HOST_AGENTS`` adds loopback-only PTY commands such as SSH. The
split keeps service integrations out of the Coding tab while letting the
session-host reuse its normal ConPTY/WebSocket machinery for them.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from typing import Dict, List

from src.env_path import effective_path


@dataclass(frozen=True)
class Agent:
    """One command that the terminal session-host can launch.

    ``id`` is the stable key threaded through the launch API; ``label``
    is the display name; ``command`` is the executable resolved off
    ``PATH`` when the agent is spawned; ``quit_command`` is the
    interactive command typed into the PTY for a graceful stop (each
    program uses its own — Claude's is ``/quit``; Copilot's and SSH's are
    ``/exit`` and ``exit`` respectively).

    ``fullscreen`` marks a full-screen *differential* TUI (Codex's
    ratatui, and the other terminal agents) that repaints in place rather
    than scrolling inline like Claude Code. The session-host streams these
    differently: it must **not** replay the raw scrollback ring on
    (re)connect — doing so dumps stale move-cursor/clear deltas into a
    fresh xterm and re-answers the agent's startup terminal queries (the
    ``[?1;2c`` DA leak) — and instead forces a clean repaint.

    ``resume_token`` is the agent's *native* resume invocation, spliced
    between the command and the flags for a Resume launch so
    the agent renders its own session picker over the PTY — the launcher
    never builds a session list of its own. It is a flag for the
    flag-shaped agents (Claude/Copilot ``--resume``) and a subcommand for
    Codex (``resume``). Antigravity has no picker flag, so it maps to
    ``--continue`` (reopen the most recent conversation — the closest
    native behaviour); a resume that names a conversation uses
    ``--conversation <id>`` instead (``build_resume_flags``). Empty means the agent has no resume path.

    ``native_name_flag`` is a spawn-time flag that gives a new session a
    picker-visible title. It is intentionally separate from a live rename:
    the launcher must never type into a running agent TUI. Empty means
    the agent exposes no verified non-PTY naming mechanism.

    ``per_launch_model`` records whether a **per-launch** model override
    reaches this agent's CLI. It is deliberately not "does the agent have a
    ``--model`` flag": Pi is launched with one, but it is composed from the
    persisted ``pi_model`` setting and no caller can vary it per launch, so
    Pi sits with Copilot and Grok on the ``False`` side. ``True``
    means a launch route may pass a ``model_override`` and the agent will
    actually run on it; ``False`` means the launcher cannot honour a
    per-launch model at all, and a route handed one must say so rather than
    drop it. Adding a seventh agent sets this, and the launch
    route's model catalog and cfg-only builder table are both checked against
    it by ``tests/test_apps_launch_dispatch.py``.

    ``console_input`` records whether a *detached* session of this agent
    was empirically shown to take a follow-up message typed into its
    console from outside (``AttachConsole`` + ``WriteConsoleInputW`` key
    records — ``src/console_input.py``). Only agents the probe
    proved get the Coding tab's **Send message** item and the
    session-host's remote input path; ``False`` means *not probed*, never
    *known broken* — a menu must not offer a dead end, so an unprobed
    agent simply gets no item until it is probed.

    ``type_ahead`` records whether a CR typed while the agent is mid-turn was
    empirically shown to *queue* the composer for the agent rather than be
    lost (Claude Code v2.1.296 paints "Press up to edit queued
    messages" and answers the message once the turn yields; Antigravity
    CLI 1.5.28 does the same, see its entry below). The
    session-host's deferred submit presses Enter at once for such an agent
    instead of waiting for the turn to go quiet. ``False`` means *not
    probed*, and keeps the wait-for-quiet watcher.

    ``enqueue_key`` is the key that queues the composer text as the agent's next
    prompt without interrupting a running turn, or ``""`` when the agent has
    none that was probed. Copilot CLI shows it on its status row while it
    works and the composer holds text ("ctrl+q enqueue"); a probe on 1.0.121
    (2026-12-06) pasted a steer mid-turn, pressed Ctrl+Q, saw it leave the
    composer for a "Queued (1)" block within 1.5 s, and the agent answered it
    when the turn ended. The session-host's deferred submit presses this key
    at once for such an agent instead of waiting for the turn to go quiet,
    which a long turn never does.

    ``composer_tracked`` records whether the agent's composer was probed for
    the keys :mod:`src.session_host_composer` reads (typed text,
    Backspace, Ctrl-U, Ctrl-C and Enter, idle and mid-turn, on Claude Code,
    Codex and Pi on 2026-10-17). Only those sessions report
    ``composer_dirty`` as ``True``/``False``; ``False`` here means *not
    probed*, and the session reports ``None``. ``backslash_newline`` is the
    one difference the probe found: a backslash right before Enter inserts a
    newline (Claude Code, Pi) instead of being submitted (Codex).

    ``queue_edit`` records whether a message the agent queued mid-turn was
    shown to come back out of its queue from the keyboard. A throwaway probe
    on Claude Code v2.1.316 (2026-11-01) found Up moves every queued message
    back into the composer as one block, and Ctrl-U then clears it. Neither
    key submits anything, and with nothing queued both do nothing. The
    session-host's pending-input discard uses that sequence, and also clears
    a payload still waiting in the composer with Ctrl-U. ``False`` means
    *not probed*: the session lists its pending messages but cannot remove
    them.
    """

    id: str
    label: str
    command: str
    quit_command: str
    fullscreen: bool = False
    resume_token: str = ""
    native_name_flag: str = ""
    per_launch_model: bool = False
    console_input: bool = False
    type_ahead: bool = False
    enqueue_key: str = ""
    composer_tracked: bool = False
    backslash_newline: bool = False
    queue_edit: bool = False


# id → Agent. The order here is the order the Coding tab renders the
# per-tile launch buttons in.
AGENTS: Dict[str, Agent] = {
    "claude": Agent(
        id="claude", label="Claude Code", command="claude",
        quit_command="/quit", fullscreen=False, resume_token="--resume",
        native_name_flag="--name", per_launch_model=True, console_input=True,
        type_ahead=True, composer_tracked=True, backslash_newline=True,
        queue_edit=True,
    ),
    "codex": Agent(
        id="codex", label="Codex CLI", command="codex",
        quit_command="/quit", fullscreen=True, resume_token="resume",
        per_launch_model=True, console_input=True, composer_tracked=True,
    ),
    "antigravity": Agent(
        id="antigravity", label="Antigravity CLI", command="agy",
        quit_command="/quit", fullscreen=True, resume_token="--continue",
        per_launch_model=True, console_input=True,
        # agy 1.5.28 ConPTY probe (2026-12-11): Enter mid-turn moves the
        # composer into a "▸ <text>" queue row, paints "Press up to edit
        # queued messages", and the agent answers it when the turn ends.
        # So Enter is the queue key and no enqueue_key is needed (its
        # "alt+m to send immediately" interrupts instead). queue_edit stays
        # off: Up pulls every queued message back as one multi-line block,
        # but Ctrl-U clears only the cursor's line, so the discard's
        # Up + Ctrl-U would leave the rest in the composer. composer_tracked
        # stays off: Ctrl-C on a draft arms exit (or interrupts a turn) and
        # keeps the draft, where the tracker reads it as a clear.
        type_ahead=True,
    ),
    "copilot": Agent(
        id="copilot", label="GitHub Copilot CLI", command="copilot",
        quit_command="/exit", fullscreen=True, resume_token="--resume",
        native_name_flag="--name", console_input=True,
        enqueue_key="\x11",  # Ctrl+Q
    ),
    # Pi coding agent, driven by the claude-agent-sdk provider —
    # the Claude **subscription** path (no API credits); see the launch flags
    # in `build_pi_flags` and docs/sessions/pi-coding-agent.md. `-r` renders pi's own
    # session picker. fullscreen=True: pi uses no alternate-screen
    # buffer, but it is still a *differential* TUI — during a response it
    # repaints its bottom chrome (header/status/input box/separator) in place
    # via cursor-up + clear-line wrapped in synchronized output (DEC 2026),
    # ~4 redraw ops per line. That makes its raw scrollback ring replay-unsafe
    # (unlike Claude's inline-append output): replaying it into a fresh xterm
    # scrolls through the whole redraw history and never settles. So pi
    # takes Codex's skip-replay + forced-repaint path, not Claude's.
    "pi": Agent(
        id="pi", label="Pi", command="pi",
        quit_command="/quit", fullscreen=True, resume_token="-r",
        native_name_flag="--name", console_input=True, composer_tracked=True,
        backslash_newline=True,
    ),
    # Grok Build. fullscreen=True is empirical, not assumed: a
    # ConPTY probe of grok 0.2.112 showed an alt-screen enter (CSI ?1049h)
    # plus DEC 2026 synchronized-output writes on startup — a differential
    # TUI in the Codex bucket, so it takes the skip-replay + forced-repaint
    # path. The same probe saw an OSC title write traverse the ConPTY
    # layer: Grok self-names per conversation like Claude (an LLM-generated
    # session title), so no spawn-time name flag is needed — and none
    # exists (`--session-id` takes only a UUID, not a label).
    # Bare `--resume` resumes the cwd's most recent session (Antigravity's
    # `--continue` shape, not a Claude-style picker). console_input=True is
    # the console-input probe finally run for the one agent that matrix left at 0
    # tries — it was blocked on a device-code login screen, never on a
    # failure, and the sign-in has since happened. Re-run on grok
    # 1.0.34 under Windows Terminal, 4/4: the text reached the composer, the
    # settled Enter submitted it, and the agent answered — including a
    # two-line message (the embedded newline arrived as a soft break, not a
    # premature submit) and a 509-unit payload. Each try spawned and killed
    # its own throwaway console; no live session was attached to.
    "grok": Agent(
        id="grok", label="Grok Build", command="grok",
        quit_command="/quit", fullscreen=True, resume_token="--resume",
        console_input=True,
    ),
}

# The loopback session-host accepts the Coding-tab agents plus commands used
# by trusted sibling services. SSH is intentionally absent from ``AGENTS``:
# it is a service integration, not a sixth Coding-tab launch button.
SESSION_HOST_AGENTS: Dict[str, Agent] = {
    **AGENTS,
    "ssh": Agent(
        id="ssh", label="SSH", command="ssh",
        quit_command="exit", fullscreen=False,
    ),
}

DEFAULT_AGENT = "claude"


def command_for(agent_id: str) -> str:
    """Return the PATH command for ``agent_id``.

    Raises :class:`ValueError` for an unknown id so a bad value can
    never silently fall through to spawning the wrong process.
    """
    agent = SESSION_HOST_AGENTS.get(agent_id)
    if agent is None:
        raise ValueError(f"unknown agent: {agent_id!r}")
    return agent.command


def quit_command_for(agent_id: str) -> str:
    """Return the interactive quit command for ``agent_id``.

    Typed into the PTY for a graceful "Stop" (the terminal window stays
    open while the agent exits cleanly). Falls back to the default
    agent's command for an unknown id rather than raising — a bad id
    must never block a stop.
    """
    agent = SESSION_HOST_AGENTS.get(agent_id) or AGENTS[DEFAULT_AGENT]
    return agent.quit_command


def resume_command_for(agent_id: str) -> str:
    """Return the agent's native resume token.

    Spliced between the command and the flags for a Resume launch so the
    agent shows its own session picker (Claude/Copilot ``--resume``, Codex
    ``resume`` subcommand) or — for Antigravity, which has no picker flag —
    continues the most recent conversation (``--continue``). Returns an
    empty string for an unknown id or an agent with no resume path; the
    caller treats that as "not resumable" rather than raising, so a bad id
    can never break a launch.
    """
    agent = SESSION_HOST_AGENTS.get(agent_id)
    return agent.resume_token if agent else ""


# The command-line metacharacters ``is_safe_command_text`` always excludes
# (no caller's ``extra_chars`` adds any of these back): ``& | < > ^ % ! $ `
# ~ * + \ '`` — everything cmd.exe or PowerShell would treat specially
# (redirection, piping, chaining, variable expansion, escape introducers)
# when it lands unquoted on the line ``SessionManager`` builds.
# ``is_safe_command_text`` is the *one* allowlist predicate behind every
# externally-influenced fragment that reaches that line — a title fed to
# ``native_session_name_flags_for`` below, and the assembled ``flags`` string
# validated inside ``SessionManager.create``/``create_remote``
# (``src/session_host.py``) — so a future caller inherits the
# invariant by construction instead of re-deriving it at its own call site.
# Callers pass their own ``extra_chars`` because the safe punctuation differs
# by context: a title is about to be wrapped in a literal ``"..."`` by this
# module, so it must exclude ``"`` (a title containing one could break out of
# that quoting); the assembled ``flags`` string already contains such
# quoting (e.g. a quoted prompt), a literal ``=`` (config overrides like
# ``model_reasoning_effort=high``), and ``@`` (the loopback SSH agent's
# caller-supplied ``user@host`` target), so its allowlist includes all three
# — none of which is a cmd.exe/PowerShell metacharacter.
def is_safe_command_text(text: str, extra_chars: str) -> bool:
    """True if every character of ``text`` is alnum or in ``extra_chars``.

    Deliberately an allowlist, not a denylist: a fixed set of characters
    known to be needed by legitimate flags/titles, rather than a list of
    "bad" characters that a future shell quirk could extend around.
    """
    return all(char.isalnum() or char in extra_chars for char in text)


# Title-only allowlist: excludes ``"`` (see ``is_safe_command_text`` above)
# and ``=`` (a title has no legitimate use for it; keeping the set tight
# costs nothing here).
_SAFE_TITLE_CHARS = " .,:;()[]{}_-/#?"
# The agent's picker shows a short name; the launcher's own label keeps it whole.
_NATIVE_NAME_MAX_CHARS = 60


def native_session_name_flags_for(agent_id: str, title: str) -> str:
    """Return safe spawn-time picker-name flags for ``title``.

    The title originates outside the command line (for example, from a
    GitHub issue). Only pass it through ``cmd.exe`` when it contains no
    metacharacters; otherwise the launcher-side ``manual_title`` remains the
    safe source of truth. Unsupported agents also return an empty string.
    """
    agent = SESSION_HOST_AGENTS.get(agent_id)
    clean = title.strip()
    mark = ""
    if len(clean) > _NATIVE_NAME_MAX_CHARS:
        clean, mark = clean[:_NATIVE_NAME_MAX_CHARS - 1].rstrip(), "…"
    if not agent or not agent.native_name_flag or not clean:
        return ""
    if not is_safe_command_text(clean, _SAFE_TITLE_CHARS):
        return ""
    clean += mark  # not a shell metacharacter, so it is added after the check
    return f'{agent.native_name_flag} "{clean}"'


def is_fullscreen(agent_id: str) -> bool:
    """Whether ``agent_id`` is a full-screen differential TUI.

    Drives the session-host's (re)connect handling: full-screen agents
    skip the raw scrollback-ring replay and get a forced repaint instead.
    An unknown id is treated as non-fullscreen — the safe
    inline default, matching Claude Code.
    """
    agent = SESSION_HOST_AGENTS.get(agent_id)
    return bool(agent and agent.fullscreen)


def supports_console_input(agent_id: str) -> bool:
    """Whether a detached session of ``agent_id`` may be sent a message
    through its console (``Agent.console_input``).

    Unknown ids are ``False`` — the same *not probed* reading as an agent
    whose flag is unset, and the guard the session-host's remote input path
    applies before it spawns anything.
    """
    agent = SESSION_HOST_AGENTS.get(agent_id)
    return bool(agent is not None and agent.console_input)


def supports_type_ahead(agent_id: str) -> bool:
    """Whether a CR sent to a mid-turn ``agent_id`` queues its composer
    (``Agent.type_ahead``). Unknown ids are ``False``."""
    agent = SESSION_HOST_AGENTS.get(agent_id)
    return bool(agent is not None and agent.type_ahead)


def enqueue_key_for(agent_id: str) -> str:
    """The key that queues ``agent_id``'s composer mid-turn
    (``Agent.enqueue_key``); ``""`` for an unknown id or an agent with none."""
    agent = SESSION_HOST_AGENTS.get(agent_id)
    return agent.enqueue_key if agent is not None else ""


def supports_queue_edit(agent_id: str) -> bool:
    """Whether ``agent_id``'s queued and composer-held messages can be
    removed from the keyboard (``Agent.queue_edit``). Unknown ids are
    ``False``."""
    agent = SESSION_HOST_AGENTS.get(agent_id)
    return bool(agent is not None and agent.queue_edit)


def is_installed(agent_id: str) -> bool:
    """Whether ``agent_id``'s command resolves on the **effective** PATH.

    Not the inherited one: a CLI installed while the launcher
    is running writes its directory into the registry, which no running
    process ever re-reads — so ``shutil.which`` against ``os.environ`` would
    keep reporting "not installed" until Explorer restarted or the user
    logged off. :func:`src.env_path.effective_path` folds the registry
    values in, and the session-host spawns children with the same merged
    path, so detection and launch can't disagree.
    """
    agent = SESSION_HOST_AGENTS.get(agent_id)
    if agent is None:
        return False
    return shutil.which(agent.command, path=effective_path()) is not None


def detect_agents() -> List[Dict[str, object]]:
    """Detection snapshot for the SPA — one dict per known agent.

    Each dict is ``{"id", "label", "available", "fullscreen",
    "console_input"}``; ``available`` is the live ``PATH`` check,
    ``console_input`` is the probe-proven detached-send flag the
    Coding tab gates its **Send message** item on, and ``fullscreen`` lets the
    SPA tell a differential TUI (Codex/ratatui) apart from inline Claude so
    the phone terminal can pan the fixed canvas above the keyboard instead
    of reflowing — reflowing resizes the PTY and makes ratatui repaint on
    every keyboard open/close. The Coding tab disables an
    agent's launch button (with a hover hint) when ``available`` is
    ``False``.
    """
    return [
        {
            "id": agent.id,
            "label": agent.label,
            "available": is_installed(agent.id),
            "fullscreen": agent.fullscreen,
            "console_input": agent.console_input,
        }
        for agent in AGENTS.values()
    ]
