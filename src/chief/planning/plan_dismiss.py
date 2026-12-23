"""Remove one of the chief's waiting questions from the Board, with no chief turn.

The plan file has one writer, fleet-config's ``chief_ops.py plan``; this module
runs its ``plan dismiss <id> [--updated-at <stamp>]`` verb and reads the one
result line it prints. It never opens the plan itself and sends the chief
nothing: the question is gone from the plan, which is all the chief reads.

The verb matches the question's id only, never a position or its text, so a
re-asked plan cannot lose a different question. ``updated_at`` is the plan
stamp the Board showed: a plan written since then refuses (``stale``) and
writes nothing.
"""

from __future__ import annotations

import logging
import re
import subprocess
from dataclasses import dataclass

from src.chief.planning.reminders import run_chief_ops

logger = logging.getLogger(__name__)

#: A question id as the chief's ``plan ask`` writes it (``q12``, ``slots-idle``):
#: anything else is refused before a process starts.
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
#: A plan stamp as the writer prints it; refused otherwise, so no flag-shaped
#: text reaches the command line.
_STAMP = re.compile(r"^[0-9T:.+Z-]{10,40}$")

DISMISSED = "dismissed"
NONE = "none"
STALE = "stale"


class DismissUnavailable(Exception):
    """fleet-config could not run the verb (missing, too old, timed out); nothing is known to be written."""


@dataclass(frozen=True)
class DismissResult:
    """What the writer said: ``dismissed``, ``none`` (not waiting) or ``stale``."""

    outcome: str
    updated_at: str


def valid_id(value: object) -> str:
    """The question id, or ``ValueError``."""
    if not isinstance(value, str) or not _ID.match(value):
        raise ValueError("a question id is letters, digits, '.', '_' or '-'")
    return value


def valid_stamp(value: object) -> str:
    """The plan stamp the client saw, or ``ValueError``."""
    if not isinstance(value, str) or not _STAMP.match(value):
        raise ValueError("updated_at must be the plan's timestamp")
    return value


def _parse(stdout: str) -> DismissResult | None:
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if line.startswith("DISMISSED="):
            return DismissResult(DISMISSED, _field(line, "updated_at"))
        if line.startswith("DISMISS=none"):
            return DismissResult(NONE, "")
        if line.startswith("DISMISS=stale"):
            return DismissResult(STALE, _field(line, "updated_at"))
    return None


def _field(line: str, name: str) -> str:
    match = re.search(rf"\b{name}=(\S+)", line)
    return match.group(1) if match else ""


def dismiss(fleet_config_dir: str, plan_file: str, question_id: str, updated_at: str) -> DismissResult:
    """Run ``plan dismiss``; blocking. Raises :class:`DismissUnavailable` when no result line came back."""
    args = ["plan", "--plan-file", plan_file, "dismiss", question_id, "--updated-at", updated_at]
    try:
        code, out, err = run_chief_ops(fleet_config_dir, args)
    except FileNotFoundError as exc:
        raise DismissUnavailable("fleet-config's chief_ops.py is not set up in Settings.") from exc
    except subprocess.TimeoutExpired as exc:
        logger.warning("⚠️ chief plan dismiss %s: timed out", question_id)
        raise DismissUnavailable("The plan writer did not answer in time; the question may still be there.") from exc
    result = _parse(out)
    if result is None:
        # An older fleet-config has no `dismiss` verb: argparse exits 2 with no result line.
        logger.warning("⚠️ chief plan dismiss %s: no result (exit %d): %s", question_id, code, err.strip()[-300:])
        raise DismissUnavailable("This fleet-config cannot remove a question; update it.")
    logger.info("ℹ️ chief plan dismiss %s: %s (plan %s)", question_id, result.outcome, result.updated_at or "-")
    return result
