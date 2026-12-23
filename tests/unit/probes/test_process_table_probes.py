"""Probes that walk or look up the process table, fed each platform's rows."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from src import app_runtime, process_restart
from src.chief.events import machine_critical
from src.launching import bat_running, channel_health
from src.session_view.conversation import copilot_reopen

from ._platforms import LINUX, MACOS, PLATFORM_IDS, PLATFORMS, WINDOWS, Machine, Proc


@pytest.fixture
def on(monkeypatch):
    def install(module, platform, *procs):
        monkeypatch.setattr(module, "psutil", Machine(platform, *procs))

    return install


# ------------------------------------------------------------ bat_running


@pytest.mark.parametrize("platform", PLATFORMS, ids=PLATFORM_IDS)
def test_a_bats_script_is_found_under_each_interpreter_image(on, tmp_path: Path, platform):
    bat = tmp_path / "mini.bat"
    bat.write_text("python worker.py\r\n", encoding="utf-8")
    # Another user's process: its command line and directory arrive as None.
    hidden = Proc(5, denied=frozenset({"cmdline", "cwd", "exe"}))
    worker = Proc(
        10, name_=platform.python_name, exe_=platform.python_exe,
        cmdline_=[platform.python_exe, "worker.py"], cwd_=str(tmp_path),
    )
    on(bat_running, platform, hidden, worker)
    assert bat_running.find_running_target(bat) == 10


@pytest.mark.parametrize("platform", PLATFORMS, ids=PLATFORM_IDS)
def test_an_empty_process_table_is_unknown_not_stopped(on, tmp_path: Path, platform):
    on(bat_running, platform)
    with pytest.raises(RuntimeError):
        bat_running.find_running_target(tmp_path / "mini.bat")


# --------------------------------------------------------- channel_health

_SETTINGS = {
    "win32": r"X:\data\channel-settings\main.json",
    "darwin": "/data/channel-settings/main.json",
    "linux": "/data/channel-settings/main.json",
}


@pytest.mark.parametrize("platform", PLATFORMS, ids=PLATFORM_IDS)
def test_a_channels_server_is_found_under_the_platforms_names(on, platform):
    claude = Proc(10, name_=platform.agent_name, cmdline_=["claude", "--settings", _SETTINGS[platform.sys_platform]])
    on(channel_health, platform, claude, Proc(11, name_=platform.server_name, ppid_=10))
    rows = channel_health.snapshot()
    assert channel_health.server_states(["main"], rows) == {"main": True}


def test_a_refused_macos_command_line_keeps_the_row_and_claims_nothing(on):
    on(channel_health, MACOS, Proc(10, name_=MACOS.agent_name, denied=frozenset({"cmdline"})))
    rows = channel_health.snapshot()
    assert [(r.pid, r.cmdline) for r in rows] == [(10, ())]
    assert channel_health.server_states(["main"], rows) == {"main": None}


def test_a_snapshot_reads_parents_only_from_a_server_up_to_its_claude(on, monkeypatch):
    """#3124: Windows psutil snapshots the whole machine per ``ppid()``, so
    reading every row's parent cost minutes on a busy box. Only the links
    from a Bun server up to its Claude process are read."""
    asked = []
    real = Proc.ppid

    def counting(self):
        asked.append(self.pid)
        return real(self)

    monkeypatch.setattr(Proc, "ppid", counting)
    others = [Proc(pid, name_="svchost.exe", ppid_=4) for pid in range(20, 60)]
    claude = Proc(10, name_="claude.exe", ppid_=5, cmdline_=["claude", "--settings", _SETTINGS["win32"]])
    shell = Proc(11, name_="cmd.exe", ppid_=10)
    server = Proc(12, name_="bun.exe", ppid_=11)
    on(channel_health, WINDOWS, *others, claude, shell, server)
    rows = channel_health.snapshot()
    assert channel_health.server_states(["main"], rows) == {"main": True}
    assert sorted(asked) == [11, 12]


# -------------------------------------------------------- process_restart

_HEALTH = {"verdict": "act", "fix": "Restart wavelink.exe"}


def test_the_windows_image_and_folder_match_the_allowlist(on):
    exe = r"X:\Program Files\Elgato\WaveLink\WaveLink.exe"
    on(process_restart, WINDOWS, Proc(10, name_="WaveLink.exe", exe_=exe))
    assert process_restart.annotate(_HEALTH)["restart_id"] == "wavelink"


@pytest.mark.parametrize(
    "platform, name, exe",
    [
        (MACOS, "Wave Link", "/Applications/Elgato Wave Link.app/Contents/MacOS/Wave Link"),
        (LINUX, "wavelink", "/opt/elgato/wavelink/wavelink"),
    ],
    ids=("darwin", "linux"),
)
def test_no_other_platforms_process_is_restartable(on, platform, name, exe):
    on(process_restart, platform, Proc(10, name_=name, exe_=exe))
    assert process_restart.annotate(_HEALTH)["restart_id"] is None
    with pytest.raises(process_restart.RestartError) as refused:
        process_restart.restart("wavelink")
    assert refused.value.status == 409


# ------------------------------------------------------------ app_runtime


def test_windows_keeps_the_exited_parents_pid_so_the_child_is_found(on):
    on(app_runtime, WINDOWS, Proc(10, name_="Python.exe", ppid_=7, create_time_=100.0))
    assert app_runtime.find_child_process(7, "python.exe", created_after=100.0) == 10


def test_age_and_parent_are_read_only_of_processes_matching_by_name(on, monkeypatch):
    """#3123: Windows psutil snapshots the whole machine per ``ppid()``, and
    per ``create_time()`` of a process it may not open, so reading them of
    every process took minutes on a busy box and hung ``spawn_bat``. Only the
    name matches pay for the age, and only one of the right age for the parent."""
    asked = {"ppid": [], "create_time": []}
    for attr in asked:
        real = getattr(Proc, attr)

        def counting(self, _attr=attr, _real=real):
            asked[_attr].append(self.pid)
            return _real(self)

        monkeypatch.setattr(Proc, attr, counting)
    others = [Proc(pid, name_="svchost.exe", create_time_=100.0) for pid in range(20, 60)]
    older = Proc(11, name_="cmd.exe", ppid_=7, create_time_=10.0)
    child = Proc(12, name_="cmd.exe", ppid_=7, create_time_=100.0)
    on(app_runtime, WINDOWS, *others, older, child)
    assert app_runtime.find_child_process(7, "cmd.exe", created_after=100.0) == 12
    assert asked == {"ppid": [12], "create_time": [11, 12]}


@pytest.mark.parametrize("platform", (MACOS, LINUX), ids=("darwin", "linux"))
def test_an_orphan_reparented_to_pid_one_is_not_claimed(on, platform):
    on(app_runtime, platform, Proc(10, name_=platform.python_name, ppid_=1, create_time_=100.0))
    assert app_runtime.find_child_process(7, platform.python_name, created_after=100.0) is None


@pytest.mark.parametrize("platform", PLATFORMS, ids=PLATFORM_IDS)
def test_a_refused_create_time_is_unknown(on, platform):
    on(app_runtime, platform, Proc(10, denied=frozenset({"create_time"})))
    assert app_runtime._create_time(10) is None


# ------------------------------------------- machine_critical, copilot_reopen


@pytest.mark.parametrize("platform", PLATFORMS, ids=PLATFORM_IDS)
def test_an_offender_is_matched_across_image_name_spellings(on, tmp_path: Path, platform):
    (tmp_path / "my-repo").mkdir()
    on(machine_critical, platform, Proc(10, name_=platform.python_name))
    row = machine_critical.classify(
        {"name": "python.exe", "pid": 10}, str(tmp_path), owner_folder=lambda pid: "my-repo"
    )
    assert (row["owner"], row["repo"]) == (machine_critical.OWNER_FLEET, "my-repo")


@pytest.mark.parametrize("platform", PLATFORMS, ids=PLATFORM_IDS)
def test_an_offender_whose_name_is_refused_is_unknown(on, tmp_path: Path, platform):
    on(machine_critical, platform, Proc(10, name_=platform.python_name, denied=frozenset({"name"})))
    row = machine_critical.classify({"name": "python.exe", "pid": 10}, str(tmp_path))
    assert row["owner"] == machine_critical.OWNER_UNKNOWN


@pytest.mark.parametrize("platform", PLATFORMS, ids=PLATFORM_IDS)
def test_only_a_lock_with_a_live_pid_names_a_holder(on, tmp_path: Path, platform):
    for pid in (10, 11):
        (tmp_path / f"inuse.{pid}.lock").write_text("", encoding="utf-8")
    os.utime(tmp_path / "inuse.10.lock", (500.0, 500.0))
    on(copilot_reopen, platform, Proc(10, name_=platform.agent_name))
    assert copilot_reopen._lock_holders(tmp_path, since=0.0) == {10: 500.0}
