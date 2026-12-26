"""The Test action for a gate host: the gate runner's own smoke test.

project-scaffolding's ``scripts/ci/remote_gate.py --smoke`` sends a throwaway
repo to the host, so ``passed`` proves SSH, the host lock, Python, a package
install and the skip list together. ``failed`` and ``unknown`` carry the
runner's reason and are never a pass. A PC with no runner checkout falls back to
the SSH check in :mod:`src.chief.gate_probe`, and the detail says so. The
destination is never put in a log line.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, Optional

from src.chief import gate_probe
from src.diagnostics import kill_process_tree
from src.subprocess_flags import NO_WINDOW

logger = logging.getLogger(__name__)

# Bounds the whole run: enough for a first run's package install, far short of
# the runner's own 38 minute host hold.
RUN_TIMEOUT_S = 150
_RUNNER = Path("project-scaffolding", "scripts", "ci", "remote_gate.py")
_VERDICT = re.compile(
    r"^REMOTE_GATE=(?P<word>pass|fail|unknown) reason=(?P<reason>[a-z-]+) "
    r".*?skipped=(?P<skipped>\d+|unknown) seconds=\d+(?: detail=(?P<detail>.*))?$",
    re.MULTILINE,
)
_WORDS = {"fail": "failed", "unknown": "unknown"}
_REASONS = {
    "busy": "the host is busy with another run",
    "unreachable": "no SSH connection",
    "ssh-failed": "SSH could not run or ran out of time",
    "no-python": "the host is missing Python",
    "install-failed": "a package install failed on the host",
    "command-not-started": "the host is missing a tool",
    "gate-failed": "the smoke test failed on the host",
    "not-confirmed": "the host could not confirm the result",
    "timeout": "the host ran out of time",
    "bad-host": "the runner does not accept this destination",
}


def runner_path(projects_dir: str) -> Optional[Path]:
    """The runner in the project-scaffolding checkout under ``projects_dir``, or None."""
    if not str(projects_dir or "").strip():
        return None
    path = Path(projects_dir) / _RUNNER
    return path if path.is_file() else None


def _env() -> Dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
    env["PYTHONUTF8"] = "1"
    root = os.environ.get("SystemRoot")
    if root:
        # The runner calls plain ``ssh``: Windows' own first, as in gate_probe.
        env["PATH"] = str(Path(root) / "System32" / "OpenSSH") + os.pathsep + env.get("PATH", "")
    return env


def _smoke(runner: Path, alias: str, destination: str) -> Dict[str, str]:
    argv = [
        sys.executable, str(runner), "--smoke",
        # The runner's aliases have no dots.
        "--host", alias.replace(".", "-"),
        "--destination", destination,
    ]
    started = time.monotonic()
    try:
        proc = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", env=_env(), creationflags=NO_WINDOW,
        )
    except OSError as exc:
        logger.warning("⚠️ gate smoke test could not start: %s", type(exc).__name__)
        return gate_probe.gate_result("unknown", "the smoke test could not be started on this PC")
    try:
        out, _ = proc.communicate(timeout=RUN_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        # The whole tree: the runner's ssh child would otherwise outlive it.
        kill_process_tree(proc.pid)
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            logger.warning("⚠️ gate smoke test did not exit after being killed")
        return gate_probe.gate_result("unknown", f"smoke test gave no verdict within {RUN_TIMEOUT_S} seconds")
    seconds = round(time.monotonic() - started)
    verdict = _VERDICT.search(out or "")
    if verdict is None:
        return gate_probe.gate_result("unknown", f"smoke test ended with no verdict (exit {proc.returncode})")
    word, reason = verdict["word"], verdict["reason"]
    logger.info("ℹ️ gate smoke test verdict: %s (%s) in %s s", word, reason, seconds)
    if word == "pass":
        return gate_probe.gate_result("passed", f"smoke test in {seconds} s, {verdict['skipped']} test skipped on purpose")
    said = _REASONS.get(reason, f"the runner answered {reason}")
    extra = f": {verdict['detail']}" if verdict["detail"] else ""
    return gate_probe.gate_result(_WORDS[word], f"{said}{extra} (smoke test, {seconds} s)")


def check_gate_host(alias: str, destination: str, projects_dir: str) -> Dict[str, str]:
    """``{result, detail}`` for one host: the smoke test, or the SSH check without a runner."""
    runner = runner_path(projects_dir)
    if runner is not None:
        return _smoke(runner, alias, destination)
    answer = gate_probe.probe_gate_host(destination)
    return gate_probe.gate_result(answer["result"], f"{answer['detail']} (SSH check only: the gate runner is not on this PC)")
