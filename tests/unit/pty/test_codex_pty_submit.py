"""Real-Codex semantic submit regression for issue #436.

The browser-level compose tests prove WebSocket framing, but that did not prove
that Codex interpreted the final carriage return as Submit.  On Windows,
Codex's fallback paste-burst detector reclassified the launcher's already
bracketed bulk write and intentionally converted the first Enter to a newline.

This test launches a real Codex ConPTY with the compatibility override, pastes
``/quit`` through the production framing, and asserts that one carriage return
actually exits the TUI.  It makes no model request.  Machines without Codex (CI
included) skip cleanly.

Codex 0.144.x adds a "Hooks need review" startup modal whenever ``~/.codex``
carries new or changed lifecycle hooks (issue #462), and a separate
"Update available!" startup modal appears whenever a newer Codex CLI release
exists (issue #485).  Either interstitial paints over the composer and
captures Enter, so the probe disables update discovery and hooks for this
process before reaching the composer it is meant to verify.  The submit
contract itself is unchanged — once the composer is reached, one bracketed
paste plus one carriage return still submits.  These test-only launch options
neither persist a preference nor change hook trust.

Timing (issue #493): the CR is sent only after the pasted text has visibly
rendered in the composer.

Verdict: the proof of a submit is what the Enter itself starts, Codex painting
"Shutting down..." (or already being gone), not the process finishing its exit.
Codex flushes queued analytics to its service before it exits, one request
after another with a 10 s timeout each, so while that endpoint is not
answering, an Enter acknowledged within a second can be followed by a 20 s
exit.  The probe kills what is left instead of waiting out the network.

Trust: Codex asks "Trust this folder?" for a directory spelling that is not in
its trust list, and nothing on the command line trusts one for a single
process.  The probe skips with that reason instead of answering, because
answering would persist a trust decision into the user's Codex config.

Readiness (issue #1232): the composer paints before the Codex session is
configured, and a submit in that window is dropped.  The probe waits for the
header's ``model:`` field to leave ``loading`` before pasting.  That replaced
a fixed 2 s settle, which only covered the window on an idle host.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import sys
from pathlib import Path

import pytest

from src.session_host import PtyProcess, PtySession, SessionManager
from tests._pty_frame_text import rendered as _rendered

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or PtyProcess is None or shutil.which("codex") is None,
    reason="Windows, pywinpty, and Codex CLI are required",
)

# Every marker below is matched against ``_rendered()`` text, never the raw VT
# frame: a TUI is free to paint one phrase as several styled runs, and an SGR
# reset dropped between two words destroys the literal substring while the
# screen still reads correctly.  That is exactly what silently broke the Claude
# sibling's ``[Pasted text`` marker (#1109); these share its shape, so they are
# normalised the same way rather than left to break the same way later.
#
# Text that only appears once the composer banner has painted.  Note that the
# composer box paints in the background even while an overlay modal/panel sits
# on top of it, so this alone does not prove input will land in the composer —
# the modal markers below must be checked first on every poll.
_COMPOSER_MARKER = "OpenAI Codex"
# The "Update available!" startup modal (issue #485) appears whenever a newer
# Codex CLI release exists.  "2. Skip" dismisses it for this run only, without
# running the update or persisting a "skip until next version" preference.
# Matched on its "Press enter to continue" prompt rather than the "Update
# available!" title: that title stays painted as a static banner above the
# composer even after the modal itself is dismissed, so matching on it would
# make this branch fire forever and starve the hooks/composer checks below.
_UPDATE_MODAL_MARKER = "Press enter to continue"
# The hooks-review startup panel (issue #462, reshaped since — issue #485)
# whenever ``~/.codex`` carries new or changed lifecycle hooks.  Matched
# case-insensitively since the exact phrasing/casing has already changed once
# ("Hooks need review" -> "N hooks need review"). "esc to close" dismisses it
# without trusting anything.
_HOOKS_MODAL_MARKER = "hooks need review"
# Session-configured signal (issue #1232).  Codex 0.154 paints the header as
# "model:     loading" until the session is configured, then swaps in the model
# name.  A submit before then is dropped even though the paste renders:
# measured under a CPU burn, all 20 swallowed Enters landed while the header
# still said "loading", and waiting for this cleared it (20/20). Codex 0.164
# dropped that header field: its footer status row, led by the context-used
# item, appears only once the session has its model.
_SESSION_CONFIGURED = re.compile(r"model:\s+(?!loading\b)\S|Context \d+% used · ")
# The folder-trust prompt Codex shows for a directory that is not in its trust
# list.  The list is keyed by the path's exact spelling, so a checkout reached
# through a junction, a drive alias or a git worktree is "new" even when the
# repo is trusted under another spelling.  The prompt paints about half a
# second after the composer banner and covers it, so it is invisible to the
# composer check and the session then never configures behind it.
_TRUST_MODAL_MARKER = "Trust this folder?"
# Replaces the composer line as soon as Codex accepts /quit, before any of the
# network work its exit waits on.
_SHUTDOWN_MARKER = "Shutting down"


def _skip_if_folder_untrusted(frame: str) -> None:
    """Skip when Codex is asking whether to trust the project directory.

    Answering would save a trust decision into the user's own Codex config,
    which this probe must not do (it persists nothing).  No launch flag sets
    trust for one process, so the probe cannot proceed here.
    """
    if _TRUST_MODAL_MARKER in frame:
        pytest.skip(
            "Codex asks to trust this project directory (its trust list is "
            "keyed by exact path spelling); trust it once in a real Codex "
            "session to run this probe — it will not persist trust itself"
        )


async def _reach_composer(session: PtySession) -> bool:
    """Poll until the Codex composer is up, clearing startup interstitials.

    Returns ``True`` once the composer banner is visible with no known modal
    on top of it. The "Update available!" modal is dismissed with
    ``2<Enter>`` ("Skip"); the hooks-review panel is dismissed with ``Esc``
    ("close" without trusting). Modals are checked before the composer marker
    on every poll, since the composer banner paints in the background even
    while a modal overlays it. Bounded so a genuinely stuck TUI fails the
    assertion instead of hanging.
    """
    for _ in range(75):  # ~15 s ceiling at 0.2 s per poll, two modals to clear
        frame = _rendered(session.snapshot_frame() or "")
        _skip_if_folder_untrusted(frame)
        if _UPDATE_MODAL_MARKER in frame:
            # Numbered-select modal: digit moves the cursor, Enter confirms.
            session.write("2\r")
        elif _HOOKS_MODAL_MARKER in frame.lower():
            session.write("\x1b")
        elif _COMPOSER_MARKER in frame:
            return True
        if not session.alive:
            return False
        await asyncio.sleep(0.2)
    frame = _rendered(session.snapshot_frame() or "")
    return (
        _UPDATE_MODAL_MARKER not in frame
        and _HOOKS_MODAL_MARKER not in frame.lower()
        and _COMPOSER_MARKER in frame
    )


async def _wait_for_session_configured(session: PtySession) -> bool:
    """Poll until the Codex header shows a model instead of ``loading``.

    Bounded at 30 s: unloaded this takes ~1 s, but a synthetic CPU burn on
    this box pushed it to 33 s, and failing here names the real cause instead
    of the swallowed-Enter symptom further down.  The trust prompt is checked
    on every poll because it only appears after the composer has painted.
    """
    for _ in range(300):
        frame = _rendered(session.snapshot_frame() or "")
        _skip_if_folder_untrusted(frame)
        if _SESSION_CONFIGURED.search(frame):
            return True
        if not session.alive:
            return False
        await asyncio.sleep(0.1)
    return False


async def _wait_for_submit(session: PtySession) -> bool:
    """Poll until Codex shows it took the /quit: shutdown notice, or exited.

    The 15 s ceiling covers a loaded host; a healthy run returns on one of the
    first polls.
    """
    for _ in range(150):
        if not session.alive:
            return True
        if _SHUTDOWN_MARKER in _rendered(session.snapshot_frame() or ""):
            return True
        await asyncio.sleep(0.1)
    return False


async def test_bracketed_prompt_plus_one_enter_semantically_submits_to_codex(
) -> None:
    manager = SessionManager()
    manager.attach_loop(asyncio.get_running_loop())
    session = manager.create(
        # Codex shows an interactive trust prompt for a brand-new pytest temp
        # directory, which would test that prompt rather than the composer.
        # The checked-out repo is the same trusted project used by the app's
        # own full-control launches.
        str(Path(__file__).resolve().parents[3]),
        "codex-submit-probe",
        # Keep release availability and installed user hooks out of this
        # semantic-submit proof.  All overrides apply only to the spawned test
        # process; user and production Codex configuration remains unchanged.
        "-c disable_paste_burst=true "
        "-c check_for_update_on_startup=false --disable hooks",
        agent="codex",
        rows=40,
        cols=100,
    )
    try:
        # Answer the terminal identity query and allow the TUI to finish its
        # first paint before exercising input.  This is the same handshake an
        # attached xterm performs; no model call is involved.
        await asyncio.sleep(1.0)
        session.write("\x1b[?1;2c")
        session.write("\x1b[I")

        # Clear any startup interstitial (Codex 0.144.x hooks-review panel,
        # #462; update-available modal, #485) so the paste lands in the
        # composer, not a modal.
        assert await _reach_composer(session), (
            "Codex composer never became ready — a startup interstitial other "
            "than the known hooks-review or update-available modals may be "
            "blocking input"
        )
        # The composer paints before the session is configured, and Codex drops
        # a submit that arrives in that window (issue #1232): the pasted text
        # still renders, but the Enter does nothing.  Wait for the signal Codex
        # itself shows for it — the header's "model:" field replacing
        # "loading" with a model name — instead of a fixed settle.
        assert await _wait_for_session_configured(session), (
            "Codex exited before its session finished configuring"
            if not session.alive
            else "Codex session never finished configuring within 30 s — the "
            "header still reads 'model: loading', so a submit would be dropped"
        )

        session.write("\x1b[200~/quit\x1b[201~")
        # Only send the CR once the composer has visibly rendered the paste
        # (issue #493): on a loaded host the CR can otherwise land while Codex
        # is still processing the bracketed paste and be treated as a newline
        # instead of Submit.  Typical render latency is ~65 ms (timing probe,
        # #493); the ceiling only matters under heavy load.
        for _ in range(100):  # 10 s ceiling
            if "/quit" in _rendered(session.snapshot_frame() or ""):
                break
            if not session.alive:
                pytest.fail("Codex died before the pasted /quit rendered")
            await asyncio.sleep(0.1)
        else:
            pytest.fail(
                "pasted /quit never rendered in the Codex composer within 10 s"
            )
        session.write("\r")

        submitted = await _wait_for_submit(session)
        assert submitted, (
            "one Enter did not submit /quit within 15 s — "
            + (
                "/quit is still in the composer (Enter was swallowed)"
                if "/quit" in _rendered(session.snapshot_frame() or "")
                else "/quit left the composer, but Codex showed no shutdown notice"
            )
        )
    finally:
        if session.alive:
            session.stop(mode="kill")
