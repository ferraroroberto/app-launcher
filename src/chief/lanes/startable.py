"""Whether the chief's free-slot fallback ring has anything to ring about.

Free slots beside ``queued`` rows are worth a ring only when one of those rows
could start and no open ask already answers for the idle slot. The rule is
fleet-config's drain, run by :mod:`src.chief.lanes.startable_rows` in fleet-config's
venv python because it lives there and reads GitHub. Anything that cannot be
established is ``None``, which rings: unknown is not "nothing to do".
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from src.chief.planning.reminders import cli_argv
from src.subprocess_flags import NO_WINDOW
from src.webapp_settings.chief_admission import chief_admission_payload

logger = logging.getLogger(__name__)

#: An answer is reused this long while the plan and the live sessions are
#: unchanged. A merge on GitHub changes neither, so this bounds how late it is
#: noticed, and keeps a night of held rows to a few reads an hour each.
RECHECK_SECONDS = 300.0
#: One ``gh issue view`` per row until one can start, with room for a loaded box.
PROBE_TIMEOUT_SECONDS = 60.0

_SCRIPT = Path(__file__).with_name("startable_rows.py")
_PREFIX = "STARTABLE="
_VERDICTS = {"yes": True, "no": False, "unknown": None}
#: The card fields fleet-config's repo occupancy reads.
CARD_FIELDS = ("session_id", "project", "alive", "kind", "label")


def admission_settings(cfg: Any) -> Dict[str, Any]:
    """The chief settings dispatch reads for admission, under the
    ``/api/board/chief/settings`` names: what its live-lane count counts and
    the admission limits."""
    return {"worker_cap": cfg.chief_worker_cap, "worker_cap_scope": cfg.chief_worker_cap_scope,
            **chief_admission_payload(cfg)}


def run_script(script: Path, fleet_config_dir: str, plan_file: str, stdin: str,
               env: Optional[Mapping[str, str]] = None) -> Tuple[int, str, str]:
    """One of this folder's scripts under fleet-config's python, as
    ``(exit code, stdout, stderr)``; ``env`` adds to this process's own."""
    python, chief_ops = cli_argv(fleet_config_dir)
    proc = subprocess.run(  # noqa: S603 — our own script under fleet-config's python
        [python, str(script), str(Path(chief_ops).parent), plan_file],
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=PROBE_TIMEOUT_SECONDS,
        creationflags=NO_WINDOW,
        env={**os.environ, "PYTHONUTF8": "1", **(env or {})},
    )
    return proc.returncode, proc.stdout, proc.stderr


def _run_probe(fleet_config_dir: str, plan_file: str, stdin: str) -> Tuple[int, str, str]:
    """One probe run. Tests replace this."""
    return run_script(_SCRIPT, fleet_config_dir, plan_file, stdin)


def _ask(fleet_config_dir: str, plan_file: str, stdin: str) -> Tuple[Optional[bool], str]:
    try:
        code, out, err = _run_probe(fleet_config_dir, plan_file, stdin)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"the check did not finish ({type(exc).__name__}: {exc})"
    for line in out.splitlines():
        if line.startswith(_PREFIX):
            word, _, why = line[len(_PREFIX):].partition(" ")
            if word in _VERDICTS:
                return _VERDICTS[word], why
    detail = (err.strip().splitlines() or ["no output"])[-1]
    return None, f"the check exited {code} with no {_PREFIX} line: {detail}"


class StartableCheck:
    """The probe behind a short memory, so a held plan is not re-read every tick."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._key: Optional[str] = None
        self._asked_at = 0.0
        self._answer: Optional[bool] = None
        self._logged: Optional[str] = None

    def check(self, fleet_config_dir: str, plan_file: str, chief_sid: Optional[str],
              cards: List[Dict[str, Any]], settings: Mapping[str, Any]) -> Optional[bool]:
        """``True`` a queued row can start, ``False`` none can, ``None`` unknown."""
        live = sorted(
            ({field: card.get(field) for field in CARD_FIELDS}
             for card in cards if card.get("alive") is True),
            key=lambda card: str(card["session_id"]),
        )
        stdin = json.dumps({"chief_sid": chief_sid, "cards": live, "settings": dict(settings)})
        try:
            stat = os.stat(plan_file)
            plan_mark = f"{stat.st_mtime_ns}:{stat.st_size}"
        except OSError:
            plan_mark = "unreadable"
        key = f"{plan_mark}|{stdin}"
        now = self._clock()
        if key == self._key and now - self._asked_at < RECHECK_SECONDS:
            return self._answer

        answer, why = _ask(fleet_config_dir, plan_file, stdin)
        self._key, self._asked_at, self._answer = key, now, answer
        note = f"{answer}: {why}"
        if answer is not True and note != self._logged:
            if answer is None:
                logger.warning("⚠️ chief startable rows unknown, so the ring stands: %s", why)
            else:
                logger.info("ℹ️ chief has no startable row: %s", why)
        self._logged = note
        return answer
