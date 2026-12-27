"""Throwaway repos for package sync: a release source with tags and a repo that pins it.

The source is a local folder (package sync reads tags with ``git ls-remote``, which takes a
path as well as a URL). The pinning repo's gate is a Python one-liner whose exit the test picks,
and ``.fleet.toml`` points its ``[ratchets_update] source`` at the folder. Every name is invented.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional, Sequence, Tuple

from fleet_ratchets.update_bot.bump import HELPERS, RATCHETS

from src.package_sync.pins import PACKAGES
from src.package_sync.repos import pinned_repos
from src.scanner import ProjectDir
from tests._git_helper import git

PKG = PACKAGES[0]
PIN = ("fleet-ratchets @ https://example.invalid/releases/download/ratchets-v{v}/"
       "fleet_ratchets-{v}-py3-none-any.whl")


def isolate_git(tmp_path: Path, monkeypatch) -> None:
    """A global git config of the test's own, so no machine hook or identity reaches the repos."""
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text("[user]\n\tname = t\n\temail = t@example.invalid\n[commit]\n\tgpgSign = false\n",
                         encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _write_changelog(src: Path, release, versions: Sequence[str]) -> None:
    log = src / release.changelog
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("".join(f"## {v} (patch)\n\nwhat changed\n\n" for v in versions), encoding="utf-8")


def make_source(root: Path, versions: Sequence[str] = ("1.0.0", "1.0.1", "1.1.0", "2.0.0"),
                entries: Optional[Sequence[str]] = None) -> Path:
    """A release source tagged ``versions``; its changelog has an entry for each of ``entries`` (default all)."""
    src = root / "release-source"
    src.mkdir(parents=True)
    git(src, "init", "-q", "-b", "main")
    (src / "README.md").write_text("source\n", encoding="utf-8")
    _write_changelog(src, RATCHETS, versions if entries is None else entries)
    _write_changelog(src, HELPERS, ("1.0.0", "1.0.1"))
    git(src, "add", "-A")
    git(src, "commit", "-q", "-m", "init")
    for v in versions:
        git(src, "tag", f"ratchets-v{v}")
    return src


def gate_line(code: int, out: str = "", sleep: float = 0) -> str:
    """A gate list for ``.fleet.toml``: prints ``out``, then exits ``code`` after ``sleep`` seconds."""
    exe = sys.executable.replace("\\", "/")
    script = f"import time,sys; print({out!r}); time.sleep({sleep}); sys.exit({code})"
    return f'gate = ["{exe}", "-c", "{script}"]'


def gate_script(repo_root: Path, *steps: Tuple[int, str]) -> str:
    """A gate that ends as each ``(exit, output)`` in turn, then as the last; its runs are counted in ``runs``."""
    script = repo_root / "gate.py"
    script.write_text(
        "import pathlib, sys\n"
        f"runs = pathlib.Path({str(repo_root / 'runs')!r})\n"
        "n = len(runs.read_text()) if runs.exists() else 0\n"
        "runs.write_text('x' * (n + 1))\n"
        f"steps = {list(steps)!r}\n"
        "code, out = steps[min(n, len(steps) - 1)]\n"
        "print(out)\nsys.exit(code)\n", encoding="utf-8")
    return f'gate = ["{Path(sys.executable).as_posix()}", "{script.as_posix()}"]'


def make_repo(root: Path, source: Path, *, name: str = "sample-app", pinned: str = "1.0.0",
              gate: str = "", origin: bool = True, timeout: int = 120) -> Path:
    repo = root / "projects" / name
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    (repo / "requirements.txt").write_text("requests>=2\n" + PIN.format(v=pinned) + "\n", encoding="utf-8")
    src = str(source).replace("\\", "/")
    (repo / ".fleet.toml").write_text(
        f'[ratchets_update]\nsource = "{src}"\n'
        f"gate_timeout = {timeout}\n{gate or gate_line(0)}\n",
        encoding="utf-8",
    )
    (repo / ".gitignore").write_text(".venv/\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    if origin:
        bare = root / "origins" / f"{name}.git"
        bare.parent.mkdir(parents=True, exist_ok=True)
        git(root, "init", "-q", "--bare", "-b", "main", str(bare))
        git(repo, "remote", "add", "origin", str(bare))
        git(repo, "push", "-q", "origin", "main")
    return repo


def add_helpers(repo: Path, source: Path, *, gate: str = "") -> None:
    """Pin the runtime package beside the ratchets, with its own table, committed and pushed."""
    pin = ("fleet-helpers @ https://example.invalid/releases/download/helpers-v1.0.0/"
           "fleet_helpers-1.0.0-py3-none-any.whl\n")
    with (repo / "requirements.txt").open("a", encoding="utf-8") as fh:
        fh.write(pin)
    src = str(source).replace("\\", "/")
    with (repo / ".fleet.toml").open("a", encoding="utf-8") as fh:
        fh.write(f'[helpers_update]\nsource = "{src}"\n{gate}\n')
    for tag in ("helpers-v1.0.0", "helpers-v1.0.1"):
        git(source, "tag", "-f", tag)
    git(repo, "commit", "-q", "-am", "helpers")
    git(repo, "push", "-q", "origin", "main")


def row_of(repo: Path, package: Optional[str] = None):
    rows = pinned_repos([ProjectDir(repo.name, repo.name, repo)])
    return next(r for r in rows if package is None or r.package.name == package)
