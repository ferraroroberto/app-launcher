"""The folder defaults follow the machine's fleet paths, and fall back beside the checkout."""

from __future__ import annotations

from pathlib import Path

import pytest

from src import webapp_config
from src.webapp_config import WebappConfig
from src.webapp_settings.fleet_folders import LIFE_OS_REPO


@pytest.fixture
def fleet_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty fleet home, with no environment override, so the resolver reads only what a test writes."""
    home = tmp_path / "fleet-home"
    home.mkdir()
    monkeypatch.setenv("FLEET_HOME", str(home))
    monkeypatch.delenv("FLEET_ROOT", raising=False)
    monkeypatch.delenv("FLEET_CONFIG_HOME", raising=False)
    return home


def _write_fleet_file(home: Path, config: Path, root: Path) -> None:
    body = f'version = 1\nconfig_home = "{config.as_posix()}"\nfleet_root = "{root.as_posix()}"\n'
    (home / "fleet.toml").write_text(body, encoding="utf-8")


def test_defaults_follow_the_recorded_fleet_paths(fleet_home: Path, tmp_path: Path) -> None:
    root = tmp_path / "root"
    config = root / "global-config"
    (root / LIFE_OS_REPO).mkdir(parents=True)
    config.mkdir()
    _write_fleet_file(fleet_home, config, root)

    cfg = WebappConfig()

    assert Path(cfg.projects_dir) == root
    assert Path(cfg.life_os_dir) == root / LIFE_OS_REPO
    assert Path(cfg.fleet_config_dir) == config


def test_environment_beats_the_recorded_file(fleet_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    recorded, chosen = tmp_path / "recorded", tmp_path / "chosen"
    recorded.mkdir()
    chosen.mkdir()
    _write_fleet_file(fleet_home, recorded, recorded)
    monkeypatch.setenv("FLEET_CONFIG_HOME", str(chosen))

    assert Path(WebappConfig().fleet_config_dir) == chosen


def test_no_answer_falls_back_beside_the_checkout(fleet_home: Path) -> None:
    """An unrecorded config home (the resolver has no walk-up for it) and a missing Life OS repo keep the old defaults."""
    parent = webapp_config.PROJECT_ROOT.parent

    cfg = WebappConfig()

    assert Path(cfg.fleet_config_dir) == parent / "fleet-config"
    assert Path(cfg.life_os_dir) == parent / LIFE_OS_REPO


def test_an_unusable_record_falls_back_rather_than_guessing_a_tree(fleet_home: Path, tmp_path: Path) -> None:
    """A fleet.toml naming a folder that is gone is an unresolved answer, so the old default applies."""
    _write_fleet_file(fleet_home, tmp_path / "gone", tmp_path / "gone")

    cfg = WebappConfig()

    assert Path(cfg.fleet_config_dir) == webapp_config.PROJECT_ROOT.parent / "fleet-config"
    assert Path(cfg.projects_dir) == webapp_config.PROJECT_ROOT.parent
