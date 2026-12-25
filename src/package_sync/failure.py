"""What failed in a repo's gate, or why it gave no result, and the prompt handed to whoever repairs it.

:func:`failing_checks` keeps only the gate's own summary lines: which check, which rule, where and
how many. A finding's message is dropped because it can quote the file, and local paths are removed
because the lines end up in a GitHub issue (:func:`fix_prompt`).
"""

from __future__ import annotations

import re
from pathlib import PurePath
from typing import Any, List, Mapping, Optional, Tuple

#: Lines kept per failed repo; the rest is counted.
MAX_CHECKS = 40
_LINE_CHARS = 200

_BLOCK = re.compile(r"(?m)^(?=>> )")
_STAGE_END = re.compile(r"^\[(?:FAIL|CONFIG ERROR|NOT CONFIRMED|exit -?\d+)\] \S.*")
_RATCHET = re.compile(r"^(?P<name>[a-z][a-z \-]* ratchet|runtime write probe|temp leak guard): (?P<rest>.+)")
#: What a ratchet line says when it reports no failure.
_QUIET = re.compile(r"^(?:PASS|WARN|OFF|not listed in |warning band|layout check not|not enabled|wrote )|: OFF ")
_PYTEST = re.compile(r"^(?:FAILED|ERROR) (?P<node>\S+::\S+|\S+\.py)(?: - .*)?$")
#: ``path:line``, with an optional column and rule id; whatever follows is a message.
_FINDING = re.compile(
    r"^\s+(?P<at>[^\s:\[\]<>]*[./][^\s:\[\]<>]*:\d+)(?::\d+)?:?(?: (?P<rule>\[[\w\-]+\]|[A-Z]+\d+)(?=\s|$))?")
_PER_FILE = re.compile(
    r"^ {2}(?P<path>[^\s\[:]+): (?P<count>(?:\[[\w\-]+\] )?[\d,]+ (?:hit|history|bytes|use|write)[^:]*|\d+ \(baseline [^)]*\))")
_LINE_OF = re.compile(r"^\s{4,}line (?P<line>\d+)\b")
_GROUPED = re.compile(r"^ {2}\[[\w \-/]+\] \S.*")
_MEMBER = re.compile(r"^ {6}- \S.*")
_ABSOLUTE = re.compile(r"(?:\b[A-Za-z]:[\\/]|/(?:Users|home)/)[^\s'\"`:;,)\]]*")


#: A line saying what could not be established, with its detail; and the bare stage marker without one.
_CAUSE = re.compile(r"NOT CONFIRMED\b\W*\w|\bcould not\b|\bunknown\b: |not taken in time", re.IGNORECASE)
_BARE_CAUSE = re.compile(r"^(?:\[NOT CONFIRMED\]|NOT CONFIRMED\b)")
_NOT_A_CAUSE = re.compile(r"\bPASS\b|\[WARN\]|GATE-RESULT")
_STAGE_START = re.compile(r"(?m)^>> (.+)$")
#: What :func:`src.package_sync.move.run_command` adds to the output of a command it stopped.
STOPPED = "[package sync] stopped after"


def _root_forms(root: PurePath) -> Tuple[str, str]:
    """``root`` spelled with each separator: a gate can print either, whatever the host's own is."""
    forward = str(root).replace("\\", "/")
    return forward.replace("/", "\\"), forward


def redact(line: str, root: Optional[PurePath] = None) -> str:
    """``line`` with the repo's own folder made relative, any other local path removed, and bounded."""
    if root is not None:
        for form in _root_forms(root):
            line = re.sub(re.escape(form) + r"[\\/]?", "", line, flags=re.IGNORECASE)
    return _ABSOLUTE.sub("<path>", line).strip()[:_LINE_CHARS]


def _block_checks(block: str, root: Optional[PurePath]) -> List[str]:
    """The failing lines of one ``>> stage`` block, or of a whole output that has no stages."""
    found: List[str] = []
    failing = False  # findings count only under a ratchet's own failing header
    path = ""
    for raw in block.splitlines():
        line = raw.rstrip()
        if root is not None:
            for form, separator in zip(_root_forms(root), ("\\", "/")):
                line = line.replace(form + separator, "")
        header = _RATCHET.match(line)
        if header:
            failing = not _QUIET.search(header["rest"])
            if failing:
                found.append(line)
            continue
        test = _PYTEST.match(line)
        if test:
            found.append(f"FAILED {test['node']}")
        elif _STAGE_END.match(line):
            found.append(line)
        elif not failing:
            continue
        elif finding := _FINDING.match(line):
            found.append(finding["at"].replace("\\", "/") + (f" {finding['rule']}" if finding["rule"] else ""))
        elif per_file := _PER_FILE.match(line):
            path = per_file["path"]
            found.append(f"{path}: {per_file['count'].strip()}")
        elif (of := _LINE_OF.match(line)) and path:
            found.append(f"{path}:{of['line']}")
        elif _GROUPED.match(line) or _MEMBER.match(line):
            found.append(line)
    return found


def failing_checks(output: str, root: Optional[PurePath] = None) -> List[str]:
    """The gate's failing checks, in its own order; empty when none could be read."""
    found: List[str] = []
    for block in _BLOCK.split(output):
        if re.search(r"(?m)^\[PASS\] ", block):
            continue
        found.extend(_block_checks(block, root))
    lines = list(dict.fromkeys(c for c in (redact(f, root) for f in found) if c))
    if len(lines) > MAX_CHECKS:
        lines = lines[:MAX_CHECKS] + [f"and {len(lines) - MAX_CHECKS} more"]
    return lines


def timed_out(code: Optional[int], output: str) -> bool:
    """Whether the command was stopped at its time limit, as opposed to one that never started."""
    return code is None and STOPPED in output


def unknown_cause(code: Optional[int], output: str, timeout: int, root: Optional[PurePath] = None) -> str:
    """Why a gate gave no result: its time limit, a failed start, or its own last line that says so."""
    if timed_out(code, output):
        stages = _STAGE_START.findall(output)
        limit = f"{timeout // 60} min" if timeout >= 60 else f"{timeout} s"
        return f"timed out after {limit}" + (redact(f", in its stage {stages[-1]}", root) if stages else "")
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if code is None:
        return redact(lines[-1], root) if lines else "it could not be started"
    said = [line for line in lines if not _NOT_A_CAUSE.search(line)]
    bare = [line for line in said if _BARE_CAUSE.match(line)]
    detailed = [line for line in said if _CAUSE.search(line) and line not in bare]
    for found in (detailed, bare):
        if found:
            return redact(found[-1], root)
    return f"it exited {code} and its output does not say why"


def unknown_next_step(code: Optional[int], output: str, branch: str, log_name: str) -> str:
    """The one thing to do about a gate that gave no result."""
    if timed_out(code, output):
        return "press Update again when the computer is quiet; if it times out again, raise gate_timeout in its .fleet.toml"
    if code is None:
        return "repair the gate command in its .fleet.toml or its .venv, then press Update again"
    return f"clear that cause, run the gate on {branch}, and merge that branch once it passes; " \
        f"its log is package-sync-logs/{log_name}"


def fix_title(result: Mapping[str, Any]) -> str:
    """One title per repo's bump, which is what a second filing is matched on."""
    what = "gate gives no result" if result["outcome"] == "unknown" else "gate fails"
    return f"fix: {what} moving {result['package']} {result['from']} to {result['to']}"


def unknown_prompt(result: Mapping[str, Any]) -> str:
    """A self-contained request to settle one move whose gate gave no result."""
    return (
        f"Settle a package bump in {result['name']}: its gate gave no result.\n\n"
        f"Package: {result['package']} {result['from']} to {result['to']}\n"
        f"Branch: {result['branch']}, kept by package sync in that repo's local checkout (not pushed)\n"
        f"Cause: {result['cause']}\n"
        f"Next step: {result['next_step']}\n\n"
        "Check out the branch and run the repo's gate until it gives a real result. An unknown result is not a pass. "
        "If the gate fails, fix the code on that branch; never grow or regenerate a ratchet baseline, raise a limit or "
        "add an exemption. Merge the branch only after the gate passes."
    )


def fix_prompt(result: Mapping[str, Any]) -> str:
    """A self-contained request to repair one failed move on its kept branch."""
    checks = "\n".join(f"- {c}" for c in result["checks"]) or "- failure detail unknown: run the gate to see it"
    return (
        f"Fix the gate on a package bump in {result['name']}.\n\n"
        f"Package: {result['package']} {result['from']} to {result['to']}\n"
        f"Branch: {result['branch']}, kept by package sync in that repo's local checkout (not pushed)\n\n"
        f"Failing checks:\n\n```\n{checks}\n```\n\n"
        "Check out the branch, run the repo's gate, and fix the code on that branch until the gate passes. "
        "Never pass it by growing or regenerating a ratchet baseline, raising a limit or adding an exemption. "
        "Then merge it."
    )
