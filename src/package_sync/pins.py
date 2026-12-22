"""The versioned packages a repo can pin, the one-line pin that names a version, and the released versions.

A package is either read only by a repo's gate or imported by its running app (``runtime``); only
the second kind asks for a restart.

A release is a ``<tag_prefix><X.Y.Z>`` tag on the package's source repo, read over plain git
(``git ls-remote``), so reading needs no forge account and works against any host or a local
folder. The pin is one line of the repo's requirements file; a bump moves the version in it,
which appears twice (in the tag and in the wheel name). Same rules as project-scaffolding's
update bot, so a repo moved here and one moved by the bot end in the same line.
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
    dist: str  # the wheel's file-name stem
    tag_prefix: str
    source: str  # the repo the release tags live on; a repo's table ``source`` overrides it
    table: str  # the .fleet.toml table holding the repo's settings for this package
    runtime: bool  # the running app imports it, so a served repo needs a restart to take a move

    @property
    def bot_branch_prefix(self) -> str:
        """Where project-scaffolding's update bot pushes its own move: ``<slug>-bump/v<X.Y.Z>``."""
        return self.tag_prefix.removesuffix("-v") + "-bump/v"


PACKAGES: Tuple[Package, ...] = (
    Package(
        name="fleet-ratchets",
        dist="fleet_ratchets",
        tag_prefix="ratchets-v",
        source="https://github.com/ferraroroberto/project-scaffolding",
        table="ratchets_update",
        runtime=False,
    ),
    Package(
        name="fleet-helpers",
        dist="fleet_helpers",
        tag_prefix="helpers-v",
        source="https://github.com/ferraroroberto/project-scaffolding",
        table="helpers_update",
        runtime=True,
    ),
)


class SourceError(RuntimeError):
    """The package source did not list its tags; the message is the one the page shows."""


def version(text: str) -> Tuple[int, int, int]:
    m = _VERSION.fullmatch(text)
    if not m:
        raise ValueError(f"not a version: {text!r}")
    return int(m[1]), int(m[2]), int(m[3])


def bump_kind(old: str, new: str) -> str:
    """``major``, ``minor`` or ``patch``: the highest part that differs, in either direction (a revert too)."""
    a, b = version(old), version(new)
    return "major" if a[0] != b[0] else "minor" if a[1] != b[1] else "patch"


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


def pin_spec(package: Package, requirements: str) -> Optional[str]:
    """The pin line itself (``name @ url``), what pip installs; None when there is none."""
    m = _pin_re(package).search(requirements)
    return m[0].strip() if m else None


def repin(package: Package, requirements: str, new: str) -> str:
    """The requirements text with the pin line moved to ``new`` (tag and wheel name alike)."""
    m = _pin_re(package).search(requirements)
    if not m:
        raise ValueError(f"no {package.name} pin line to move")
    old = m[1]
    moved = m[0].replace(f"{package.tag_prefix}{old}", f"{package.tag_prefix}{new}").replace(
        f"{package.dist}-{old}-", f"{package.dist}-{new}-"
    )
    return requirements[: m.start()] + moved + requirements[m.end():]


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
