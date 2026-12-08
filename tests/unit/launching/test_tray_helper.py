"""The tray helper resolves shared, else vendored, else unknown, and every caller says so in its own words."""

from __future__ import annotations

from pathlib import Path
from typing import Tuple

import pytest

from app.tray import tray as tray_mod
from src import boot_autostart
from src.launching import install_checks, tray_helper


def _places(tmp_path: Path) -> Tuple[Path, Path]:
    home, root = tmp_path / "home", tmp_path / "repo"
    return home, root


def _put(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")


def test_the_shared_copy_wins_when_both_exist(tmp_path: Path) -> None:
    home, root = _places(tmp_path)
    _put(tray_helper.shared_path(home))
    _put(tray_helper.vendored_path(root))
    found = tray_helper.resolve(home=home, root=root)
    assert (found.source, found.path) == (tray_helper.SHARED, tray_helper.shared_path(home))


def test_the_vendored_copy_serves_a_pc_with_no_fleet_config(tmp_path: Path) -> None:
    home, root = _places(tmp_path)
    _put(tray_helper.vendored_path(root))
    found = tray_helper.resolve(home=home, root=root)
    assert (found.source, found.path) == (tray_helper.VENDORED, tray_helper.vendored_path(root))


def test_neither_copy_is_unknown_and_names_both_places(tmp_path: Path) -> None:
    home, root = _places(tmp_path)
    found = tray_helper.resolve(home=home, root=root)
    assert found.source == tray_helper.UNKNOWN and found.path is None and not found.found
    assert str(found.shared) in found.missing_reason() and str(found.vendored) in found.missing_reason()


def test_the_repos_own_vendored_copy_exists() -> None:
    assert tray_helper.vendored_path().is_file()


@pytest.fixture
def helper_at(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Tuple[Path, Path]:
    """Point the resolver every caller uses at a fake home and repo."""
    home, root = _places(tmp_path)
    real = tray_helper.resolve
    monkeypatch.setattr(tray_helper, "resolve", lambda: real(home=home, root=root))
    return home, root


def test_install_check_is_ok_for_either_copy_and_missing_for_neither(helper_at) -> None:
    home, root = helper_at
    assert install_checks.tray_helper_state() == install_checks.MISSING
    _put(tray_helper.vendored_path(root))
    assert install_checks.tray_helper_state() == install_checks.OK


def test_reclaim_with_neither_copy_says_the_helper_is_missing_not_that_a_reclaim_failed(helper_at) -> None:
    reason = tray_mod._reclaim_port(8445)
    assert reason is not None and reason.startswith("no tray helper found")
    assert "reclaim of" not in reason


def test_reclaim_runs_the_vendored_copy_when_the_shared_one_is_absent(helper_at, monkeypatch) -> None:
    _, root = helper_at
    _put(tray_helper.vendored_path(root))
    seen = {}
    monkeypatch.setattr(
        tray_mod.ps_script, "run_script",
        lambda script, argv, timeout: seen.update(script=script, argv=argv) or 0,
    )
    assert tray_mod._reclaim_port(8445) is None
    assert seen["script"] == tray_helper.vendored_path(root) and seen["argv"][0] == "reclaim"


def test_autostart_wrapper_checks_both_helper_locations(tmp_path: Path) -> None:
    tray_bat = tmp_path / "repo" / "tray.bat"
    content = boot_autostart._wrapper_bat_content(tray_bat)
    shared, vendored = tray_helper.SHARED_BAT_PATH, tmp_path / "repo" / tray_helper.VENDORED_BAT_RELATIVE
    # Only when BOTH are absent does the wrapper log the precondition warning.
    assert f'if not exist "{shared}" if not exist "{vendored}" ' in content
