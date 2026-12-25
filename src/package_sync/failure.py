"""What failed in a repo's gate, and the fix handed to whoever repairs it.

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


def fix_title(result: Mapping[str, Any]) -> str:
    """One title per repo's bump, which is what a second filing is matched on."""
    return f"fix: gate fails moving {result['package']} {result['from']} to {result['to']}"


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
