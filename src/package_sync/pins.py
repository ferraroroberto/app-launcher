"""The versioned packages a repo can pin, the one-line pin that names a version, and the released versions.

A release is a ``<tag_prefix><X.Y.Z>`` tag on the package's source repo, read over plain git
(``git ls-remote``), so reading needs no forge account and works against any host or a local
folder. The pin is one line of the repo's requirements file.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from src.git_utils import run_git_proc

#: A tag listing that has not answered in this long is a source that is not reachable now.
LS_REMOTE_TIMEOUT_S = 60

_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")


@dataclass(frozen=True)
class Package:
    name: str  # the distribution name in the pin line
    tag_prefix: str
    source: str  # the repo the release tags live on; a repo's [ratchets_update] source overrides it


PACKAGES: Tuple[Package, ...] = (
    Package(
        name="fleet-ratchets",
        tag_prefix="ratchets-v",
        source="https://github.com/ferraroroberto/project-scaffolding",
    ),
)


class SourceError(RuntimeError):
    """The package source did not list its tags; the message is the one the page shows."""


def version(text: str) -> Tuple[int, int, int]:
    m = _VERSION.fullmatch(text)
    if not m:
        raise ValueError(f"not a version: {text!r}")
    return int(m[1]), int(m[2]), int(m[3])


def _pin_re(package: Package) -> "re.Pattern[str]":
    name = re.escape(package.name).replace(r"\-", "[-_]")
    return re.compile(
        r"^[ \t]*" + name + r"[ \t]*@[ \t]*\S*" + re.escape(package.tag_prefix) + r"(\d+\.\d+\.\d+)\S*",
        re.MULTILINE | re.IGNORECASE,
    )


def pinned(package: Package, requirements: str) -> Optional[str]:
    """The version the requirements text pins, or None when it has no pin line for ``package``."""
    m = _pin_re(package).search(requirements)
    return m[1] if m else None


def released_versions(package: Package, source: str, cwd: Path) -> List[str]:
    """Every released version on ``source``, oldest first; :class:`SourceError` when it does not answer.

    ``cwd`` is any folder for git to run in: ls-remote needs no repo.
    """
    proc = run_git_proc(
        cwd, ["ls-remote", "--tags", "--refs", source, f"refs/tags/{package.tag_prefix}*"],
        timeout=LS_REMOTE_TIMEOUT_S, no_prompt=True,
    )
    if proc is None:
        raise SourceError("the package source did not answer in time")
    if proc.returncode != 0:
        lines = [line.strip() for line in (proc.stderr or "").splitlines() if line.strip()]
        # git follows its error with advice, so the last line alone reads "and the repository exists."
        said = next((line for line in lines if line.startswith(("fatal:", "error:"))), lines[-1] if lines else "")
        raise SourceError(f"the package source could not be read: {said or 'exit ' + str(proc.returncode)}")
    found = []
    for line in proc.stdout.splitlines():
        ref = line.split("\t", 1)[-1].strip()
        tag = ref.rsplit("/", 1)[-1]
        if tag.startswith(package.tag_prefix) and _VERSION.fullmatch(tag[len(package.tag_prefix):]):
            found.append(tag[len(package.tag_prefix):])
    return sorted(set(found), key=version)
