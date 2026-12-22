"""Which requirement lines count as met, and what a changed pin does at a restart."""

from __future__ import annotations

import base64
import hashlib
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from src.launching import requirements_sync as rs

BUILD = "py3-none-any.whl"


def _dist(site: Path, name: str, version: str, *requires: str) -> None:
    info = site / f"{name}-{version}.dist-info"
    info.mkdir(parents=True)
    lines = [f"Name: {name}", f"Version: {version}", *(f"Requires-Dist: {r}" for r in requires)]
    (info / "METADATA").write_text("Metadata-Version: 2.1\n" + "\n".join(lines) + "\n", encoding="utf-8")


@pytest.fixture
def site(tmp_path, monkeypatch) -> Path:
    folder = tmp_path / "site"
    folder.mkdir()
    monkeypatch.syspath_prepend(str(folder))
    monkeypatch.setattr(rs, "owns_environment", lambda _root: True)
    return folder


def _requirements(tmp_path: Path, *lines: str) -> Path:
    path = tmp_path / "requirements.txt"
    path.write_text("# a comment\n\n" + "\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_only_missing_or_wrong_lines_are_unmet(site, tmp_path):
    _dist(site, "zz_pinned", "1.0")
    _dist(site, "zz_extra", "1.0", 'zz_absent; extra == "more"')
    path = _requirements(
        tmp_path,
        "zz_pinned==1.0  # why",
        "zz_pinned>=2",
        f"zz_pinned @ https://example.invalid/zz_pinned-1.0-{BUILD}",
        f"zz_pinned @ https://example.invalid/zz_pinned-1.1-{BUILD}",
        "zz_absent",
        'zz_absent; sys_platform == "nowhere"',
        "zz_extra",
        "zz_extra[more]",
    )
    assert rs.unmet(path) == [
        "zz_pinned>=2", f"zz_pinned @ https://example.invalid/zz_pinned-1.1-{BUILD}", "zz_absent", "zz_extra[more]",
    ]


def test_a_changed_pin_is_installed_and_checked_again(site, tmp_path):
    _dist(site, "zz_pinned", "1.0")
    asked = []

    def install(lines):
        asked.append(lines)
        (site / "zz_pinned-1.0.dist-info").rename(tmp_path / "gone")
        _dist(site, "zz_pinned", "2.0")
        return 0, ""

    path = _requirements(tmp_path, "zz_pinned==2.0", "pytest")
    assert rs.sync(path, install) == rs.SyncResult(rs.INSTALLED, "zz_pinned==2.0")
    assert asked == [["zz_pinned==2.0"]]
    assert rs.sync(path, install).state == rs.OK and len(asked) == 1


@pytest.mark.parametrize("install, says", [
    (lambda lines: (1, "No matching distribution"), "pip exited 1"),
    (lambda lines: (0, ""), "still not met"),
    (lambda lines: (_ for _ in ()).throw(subprocess.TimeoutExpired("pip", 1)), "did not finish"),
    (lambda lines: (_ for _ in ()).throw(OSError("no python")), "the check itself failed"),
])
def test_a_failed_install_is_reported_never_raised(site, tmp_path, install, says):
    result = rs.sync(_requirements(tmp_path, "zz_absent"), install)
    assert result.state == rs.FAILED and says in result.detail


def test_an_unreadable_line_is_a_failure_not_a_pass(site, tmp_path):
    assert rs.sync(_requirements(tmp_path, "-r other.txt")).state == rs.FAILED


def test_another_checkouts_environment_is_left_alone(tmp_path):
    result = rs.sync(_requirements(tmp_path, "zz_absent"), lambda lines: pytest.fail("installed"))
    assert result.state == rs.SKIPPED


def test_this_repos_own_requirements_can_all_be_read():
    rs.unmet(rs.REQUIREMENTS)


def _wheel(folder: Path, version: str) -> Path:
    path = folder / f"zz_synced-{version}-{BUILD}"
    info = f"zz_synced-{version}.dist-info"
    files = {
        "zz_synced.py": f"VERSION = {version!r}\n",
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: zz-synced\nVersion: {version}\n",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    record = "".join(
        f"{name},sha256={base64.urlsafe_b64encode(hashlib.sha256(text.encode()).digest()).decode().rstrip('=')},"
        f"{len(text.encode())}\n" for name, text in files.items()
    )
    with zipfile.ZipFile(path, "w") as wheel:
        for name, text in {**files, f"{info}/RECORD": f"{record}{info}/RECORD,,\n"}.items():
            wheel.writestr(name, text)
    return path


def test_real_pip_moves_a_real_environment_to_the_new_pin(tmp_path, monkeypatch, project_root):
    """The whole path in a throwaway environment: old wheel in, pin changed, sync, new wheel in."""
    root = tmp_path / "checkout"
    subprocess.run([sys.executable, "-m", "venv", str(root / ".venv")], check=True, timeout=120,
                   creationflags=rs.NO_WINDOW)
    python = root / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    reqs = root / "requirements.txt"
    here = Path(__import__("packaging").__file__).parent.parent
    code = (
        "import sys; from pathlib import Path; "
        f"sys.path[:0] = [{str(project_root)!r}]; sys.path.append({str(here)!r}); "
        "from src.launching import requirements_sync as rs; "
        f"r = rs.sync(Path({str(reqs)!r})); print(r.state, r.detail)"
    )
    for version in ("1.0", "2.0"):
        reqs.write_text(f"zz-synced @ {_wheel(tmp_path, version).as_uri()}\n", encoding="utf-8")
        done = subprocess.run([str(python), "-c", code], capture_output=True, text=True, timeout=120,
                              cwd=root, creationflags=rs.NO_WINDOW)
        assert done.stdout.startswith("installed zz-synced"), done.stdout + done.stderr
        shown = subprocess.run([str(python), "-c", "import zz_synced; print(zz_synced.VERSION)"],
                               capture_output=True, text=True, timeout=60, cwd=root, creationflags=rs.NO_WINDOW)
        assert shown.stdout.strip() == version
