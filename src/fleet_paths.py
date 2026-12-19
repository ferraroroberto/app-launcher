"""Where the fleet's config repo, its Python and its repos live on this machine.

Fleet code, skills and hooks ask this module for a fleet path instead of
spelling one machine's absolute path, so the same text runs whatever the
config repo is called, whichever drive the repos sit on, and under whichever
agent harness. The machine's answer is written once, by the config repo's own
installer, into the harness-neutral folder ``~/.fleet``:

- ``fleet.toml``: ``version = 1``, ``config_kind``, ``config_home``,
  ``fleet_root``, ``written_by``, ``written_at``;
- ``config/``, ``venv/`` and ``root/``: junctions to the config repo, its
  ``.venv`` and the fleet root, for text an agent runs in a shell.

Resolution order for each path, highest precedence first:

1. The environment: ``FLEET_CONFIG_HOME`` for the config home, ``FLEET_ROOT``
   for the fleet root.
2. ``fleet.toml`` in the fleet home: ``$FLEET_HOME`` when it is set,
   otherwise ``~/.fleet``. ``FLEET_HOME`` redirects rather than adds, so a
   test pointed at a scratch home never reads the real one.
3. For the fleet root only: walking up from this module to the folder that
   holds a ``.fleet.toml`` marker; that repo's parent is the root. The config
   repo's folder name cannot be assumed, so the config home has no such step.

A step that has no answer (variable unset, no file, no key) passes to the
next. A step that answers with something unusable (not absolute, not a
directory, a file that does not parse, an unknown ``version``) stops there:
the result is unresolved and carries that reason, so a typo surfaces instead
of resolving to some other tree. When no step answers, the result is
unresolved too. An unresolved result is reported as ``unknown``, never
replaced by a guess.

``python -m src.fleet_paths --json`` prints every path with its source and
exits 0 when all resolve, 3 when any is ``unknown``.

Vendor-verbatim: adopters copy this file byte-identical into their own
``src/``. Stdlib-only and side-effect-free at import; every call resolves
afresh, so a test or a long-lived process sees a changed environment. It
imports on Python 3.9; reading ``fleet.toml`` needs 3.11+ (``tomllib``), and
on an older interpreter that step reports ``unknown`` with the reason.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

FLEET_HOME_ENV = "FLEET_HOME"
CONFIG_HOME_ENV = "FLEET_CONFIG_HOME"
FLEET_ROOT_ENV = "FLEET_ROOT"
FLEET_FILE = "fleet.toml"
MARKER = ".fleet.toml"
SUPPORTED_VERSION = 1
UNKNOWN = "unknown"


@dataclass(frozen=True)
class Resolved:
    """One fleet path: where it is and how it was found, or why it was not."""

    name: str
    path: Path | None
    source: str
    reason: str = ""

    @property
    def known(self) -> bool:
        return self.path is not None

    def as_dict(self) -> dict[str, str | None]:
        return {
            "path": str(self.path) if self.path is not None else None,
            "source": self.source,
            "reason": self.reason or None,
        }


class _Unusable(Exception):
    """A step answered with a value that cannot be used; resolution stops."""


def fleet_home() -> Path:
    """The folder holding this machine's answer: ``$FLEET_HOME``, else ``~/.fleet``."""
    override = os.environ.get(FLEET_HOME_ENV, "").strip()
    return Path(override).expanduser() if override else Path.home() / ".fleet"


def _checked_dir(raw: object, source: str) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise _Unusable(f"{source} must be a non-empty string")
    path = Path(raw.strip()).expanduser()
    if not path.is_absolute():
        raise _Unusable(f"{source} is not an absolute path: {raw!r}")
    if not path.is_dir():
        raise _Unusable(f"{source} is not an existing directory: {raw!r}")
    return path


def _read_fleet_file(fleet_file: Path) -> dict[str, object] | None:
    """The parsed ``fleet.toml``, or None when there is none."""
    if not fleet_file.is_file():
        return None
    try:
        import tomllib
    except ModuleNotFoundError as exc:
        raise _Unusable(f"reading {fleet_file} needs Python 3.11+ (tomllib)") from exc
    try:
        data = tomllib.loads(fleet_file.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise _Unusable(f"cannot read {fleet_file}: {exc}") from exc
    version = data.get("version")
    if version != SUPPORTED_VERSION:
        raise _Unusable(f"{fleet_file} has version {version!r}; this resolver reads version {SUPPORTED_VERSION}")
    return data


def _from_env(name: str, env_var: str) -> Resolved | None:
    raw = os.environ.get(env_var, "").strip()
    if not raw:
        return None
    return Resolved(name, _checked_dir(raw, f"${env_var}"), f"env:{env_var}")


def _from_fleet_file(name: str, key: str) -> Resolved | None:
    fleet_file = fleet_home() / FLEET_FILE
    data = _read_fleet_file(fleet_file)
    if data is None or key not in data:
        return None
    return Resolved(name, _checked_dir(data[key], f"{fleet_file} key {key!r}"), f"file:{fleet_file}")


def _from_marker(name: str, anchor: Path) -> Resolved | None:
    for folder in anchor.resolve().parents:
        if (folder / MARKER).is_file():
            return Resolved(name, folder.parent, f"marker:{folder / MARKER}")
    return None


def _resolve(name: str, steps: list[Callable[[], Resolved | None]], missing: str) -> Resolved:
    for step in steps:
        try:
            found = step()
        except _Unusable as exc:
            return Resolved(name, None, UNKNOWN, str(exc))
        if found is not None:
            return found
    return Resolved(name, None, UNKNOWN, missing)


def config_home() -> Resolved:
    """The config repo's root (fleet-config, or the lite config repo under any name)."""
    return _resolve(
        "config_home",
        [lambda: _from_env("config_home", CONFIG_HOME_ENV),
         lambda: _from_fleet_file("config_home", "config_home")],
        f"${CONFIG_HOME_ENV} is unset and {fleet_home() / FLEET_FILE} has no 'config_home'",
    )


def fleet_root(*, anchor: Path | None = None) -> Resolved:
    """The folder holding the fleet's repos.

    ``anchor`` is the file the marker walk starts from; it defaults to this
    module, so callers normally pass nothing.
    """
    start = anchor if anchor is not None else Path(__file__)
    return _resolve(
        "fleet_root",
        [lambda: _from_env("fleet_root", FLEET_ROOT_ENV),
         lambda: _from_fleet_file("fleet_root", "fleet_root"),
         lambda: _from_marker("fleet_root", start)],
        f"${FLEET_ROOT_ENV} is unset, {fleet_home() / FLEET_FILE} has no 'fleet_root', "
        f"and no {MARKER} is above {start}",
    )


def repo(name: str, *, anchor: Path | None = None) -> Resolved:
    """A sibling repo, ``<fleet root>/<name>``; unknown when the root is or the folder is absent."""
    label = f"repo:{name}"
    root = fleet_root(anchor=anchor)
    if root.path is None:
        return Resolved(label, None, UNKNOWN, f"fleet root unknown: {root.reason}")
    path = root.path / name
    if not path.is_dir():
        return Resolved(label, None, UNKNOWN, f"{path} is not an existing directory")
    return Resolved(label, path, root.source)


def config_python() -> Resolved:
    """The config repo's venv interpreter."""
    home = config_home()
    if home.path is None:
        return Resolved("config_python", None, UNKNOWN, f"config home unknown: {home.reason}")
    if sys.platform == "win32":
        python = home.path / ".venv" / "Scripts" / "python.exe"
    else:
        python = home.path / ".venv" / "bin" / "python"
    if not python.is_file():
        return Resolved("config_python", None, UNKNOWN, f"{python} does not exist")
    return Resolved("config_python", python, home.source)


def report(repos: list[str] | None = None) -> list[Resolved]:
    """Every path this module resolves, plus each named repo."""
    results = [config_home(), fleet_root(), config_python()]
    results.extend(repo(name) for name in repos or [])
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Resolve this machine's fleet paths.")
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    parser.add_argument("--repo", action="append", default=[], help="also resolve this sibling repo")
    args = parser.parse_args(argv)
    results = report(args.repo)
    if args.json:
        payload: dict[str, object] = {"fleet_home": str(fleet_home())}
        payload.update({r.name: r.as_dict() for r in results})
        print(json.dumps(payload, indent=2))
    else:
        print(f"fleet_home={fleet_home()}")
        for r in results:
            if r.known:
                print(f"{r.name}={r.path} source={r.source}")
            else:
                print(f"{r.name}={UNKNOWN} reason={r.reason}")
    return 0 if all(r.known for r in results) else 3


if __name__ == "__main__":
    sys.exit(main())
