"""CPU and memory readings over each platform's process table, refusals included."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.cli.commands import run_job_supervision
from src import diagnostics, system_load
from src.request_health import snapshot

from ._platforms import LINUX, MACOS, PLATFORM_IDS, PLATFORMS, WINDOWS, Machine, Proc

# ------------------------------------------------------------ system_load


def test_windows_reads_the_one_call_snapshot(monkeypatch):
    monkeypatch.setattr(system_load, "sys", SimpleNamespace(platform=WINDOWS.sys_platform))
    monkeypatch.setattr(system_load, "ctypes", SimpleNamespace(sizeof=lambda _t: 8, c_void_p=None))
    monkeypatch.setattr(system_load, "_windows_process_times", lambda: {(10, 1): ("python.exe", 2.0)})
    assert system_load._process_times() == {(10, 1): ("python.exe", 2.0)}


@pytest.mark.parametrize("platform", (MACOS, LINUX), ids=("darwin", "linux"))
def test_posix_reads_psutil_and_skips_what_it_may_not(monkeypatch, platform):
    monkeypatch.setattr(system_load, "sys", SimpleNamespace(platform=platform.sys_platform))
    machine = Machine(
        platform,
        Proc(0, name_="kernel_task", cpu=9.0),
        Proc(10, name_=platform.python_name, cpu=2.0, create_time_=3.0),
        Proc(11, name_="root-daemon", denied=frozenset({"cpu_times"})),
    )
    monkeypatch.setattr(system_load, "psutil", machine)
    assert system_load._process_times() == {(10, 3_000_000): (platform.python_name, 2.0)}


@pytest.mark.parametrize("platform", PLATFORMS, ids=PLATFORM_IDS)
def test_a_process_is_named_by_module_and_owned_by_its_repo(monkeypatch, tmp_path: Path, platform):
    repo = tmp_path / "my-repo"
    (repo / ".git").mkdir(parents=True)
    argv = [platform.python_exe, "-m", "pytest"]
    machine = Machine(
        platform,
        Proc(10, cmdline_=argv, cwd_=str(repo)),
        Proc(11, denied=frozenset({"cmdline", "cwd"})),
    )
    monkeypatch.setattr(system_load, "psutil", machine)
    assert system_load.display_name(platform.python_name, argv).endswith("(pytest)")
    assert system_load.process_owner(10) == "my-repo"
    assert system_load.process_owner(11) is None


# ------------------------------------------------ request_health.snapshot


@pytest.mark.parametrize("platform", PLATFORMS, ids=PLATFORM_IDS)
def test_agents_are_counted_by_the_platforms_image_name(monkeypatch, platform):
    machine = Machine(
        platform,
        Proc(10, name_=platform.agent_name, cpu=50.0, rss=2 * 1024 * 1024),
        Proc(11, name_="root-daemon", denied=frozenset({"memory_info"})),
        Proc(12, name_="gone", zombie=True),
    )
    monkeypatch.setattr(snapshot, "psutil", machine)
    rows = snapshot.sample_processes(0)
    assert rows == [(platform.agent_name, 10, 50.0, 2.0)]
    assert "agent processes: 1" in snapshot._process_sections(rows)


@pytest.mark.parametrize(
    "platform, expected",
    [(WINDOWS, "pid 1"), (MACOS, "unknown"), (LINUX, "unknown")],
    ids=PLATFORM_IDS,
)
def test_a_listener_line_says_unknown_where_the_owner_is_hidden(monkeypatch, platform, expected):
    # Windows names every user's pid, so only the other two can hide one.
    hidden = platform is not WINDOWS
    machine = Machine(platform, Proc(1, listens=[("0.0.0.0", 8445)], owner_hidden=hidden))
    monkeypatch.setattr(diagnostics, "psutil", machine)
    monkeypatch.setattr(diagnostics, "scan_listeners", machine.scan_listeners, raising=False)
    assert expected in snapshot._listener_line("webapp", 8445)


# ---------------------------------------------------- run_job_supervision


class _OneTick:
    """A stop event that lets the sampler's loop run exactly once."""

    def is_set(self) -> bool:
        return False

    def wait(self, _timeout: float) -> bool:
        return True


@pytest.mark.parametrize(
    "platform, child, cpu_seconds",
    [
        (WINDOWS, Proc(11, ppid_=10, rss=300, cpu=4.0), 6.0),
        (MACOS, Proc(11, ppid_=10, rss=300, denied=frozenset({"cpu_times"})), 2.0),
        (LINUX, Proc(11, ppid_=10, zombie=True), 2.0),
    ],
    ids=PLATFORM_IDS,
)
def test_a_job_tree_is_summed_past_what_a_child_refuses(platform, child, cpu_seconds):
    machine = Machine(platform, Proc(10, rss=100, cpu=2.0), child)
    sampler = run_job_supervision.ResourceSampler(10)
    sampler._psutil = machine
    sampler._stop = _OneTick()
    sampler._loop()
    assert sampler.cpu_seconds == cpu_seconds
    assert sampler.peak_rss_bytes == 100 + (0 if child.zombie else 300)
