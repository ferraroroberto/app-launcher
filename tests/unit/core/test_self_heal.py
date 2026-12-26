"""Tray self-heal: grace period, bounded restarts, and the tray wiring."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import List

from app.tray import tray
from app.tray.escalation import Escalation
from app.tray.self_heal import (
    MAX_TRACEBACK_LINES,
    WEDGE_GRACE_PROBES,
    ReplacementExited,
    RestartBudget,
    SelfHealer,
    failure_detail,
    should_heal_webapp,
)
from app.tray.watchdog import RespawnGuard
from app.webapp import observability
from app.webapp.manager import (
    HEALTH_ANSWERING,
    HEALTH_BOUND_NOT_ANSWERING,
    HEALTH_DOWN,
    OWNERSHIP_NONE,
    ProbeVerdict,
)


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_dead_webapp_heals_at_the_alert_but_a_wedge_waits_out_the_grace():
    assert should_heal_webapp(HEALTH_DOWN, 3, 3)
    assert not should_heal_webapp(HEALTH_ANSWERING, 99, 3)
    assert not should_heal_webapp(HEALTH_BOUND_NOT_ANSWERING, 3 + WEDGE_GRACE_PROBES - 1, 3)
    assert should_heal_webapp(HEALTH_BOUND_NOT_ANSWERING, 3 + WEDGE_GRACE_PROBES, 3)


def test_budget_backs_off_exponentially_then_caps_per_hour():
    clock = _Clock()
    budget = RestartBudget(max_per_hour=3, base_backoff_s=100, max_backoff_s=1000, clock=clock)
    assert budget.blocked_reason() is None
    budget.record()
    clock.now = 99
    assert "backing off 100s" in budget.blocked_reason()
    clock.now = 100
    assert budget.blocked_reason() is None
    budget.record()
    clock.now = 299
    assert "backing off 200s" in budget.blocked_reason()
    clock.now = 300
    budget.record()
    # Three attempts inside the hour: the cap holds even with no back-off left.
    budget.reset()
    clock.now = 3599
    assert "hourly cap" in budget.blocked_reason()
    clock.now = 3600  # the first attempt ages out of the window
    assert budget.blocked_reason() is None


def test_crash_loop_never_restarts_faster_than_the_cap():
    clock = _Clock()
    runs: List[float] = []
    healer = SelfHealer(
        "webapp",
        lambda: runs.append(clock.now) or "done",
        RestartBudget(max_per_hour=3, base_backoff_s=120, clock=clock),
        log=lambda _msg: None,
    )
    # A webapp that dies at once: the watchdog asks every 60 s for two hours.
    for minute in range(120):
        clock.now = minute * 60.0
        healer.attempt("down")
    # Back-off doubles while it stays dead; the hourly cap holds the 4th to 3600 s.
    assert runs == [0.0, 120.0, 360.0, 3600.0, 4560.0, 6360.0]


def test_deferral_logs_once_per_streak_and_failures_are_logged_not_raised():
    clock = _Clock()
    lines: List[str] = []

    def _boom() -> str:
        raise ReplacementExited("bind failed")

    healer = SelfHealer("webapp", _boom, RestartBudget(clock=clock), lines.append)
    assert healer.attempt("t1") is True
    assert healer.attempt("t2") is False
    assert healer.attempt("t3") is False
    assert lines == [
        "SELF-HEAL webapp restarting (t1)",
        lines[1],
        lines[2],
    ]
    assert lines[1].startswith("SELF-HEAL webapp restart failed: ReplacementExited: bind failed\n  Traceback")
    assert lines[2].startswith("SELF-HEAL webapp deferred (t2): backing off")


def test_a_restart_that_started_nothing_is_retried_at_the_next_probe():
    clock, lines, failures = _Clock(), [], [RuntimeError("port held")] * 5

    def _restart() -> str:
        if failures:
            raise failures.pop()
        return "started"

    healer = SelfHealer("webapp", _restart, RestartBudget(clock=clock), lines.append)
    for minute in range(6):
        clock.now = minute * 60.0
        assert healer.attempt("down") is True
    assert lines[-1] == "SELF-HEAL webapp started"
    assert sum("Traceback" in line for line in lines) == 1
    clock.now += 60
    assert healer.attempt("down") is False  # a replacement that did start is backed off as before


def test_a_failed_restart_logs_the_error_a_systemerror_wraps(tmp_path, monkeypatch):
    """The field report: the one line kept named the wrapper, never the OSError inside."""
    log = tmp_path / "watchdog.log"
    monkeypatch.setattr(tray, "WATCHDOG_LOG", log)

    def _boom() -> str:
        try:
            raise OSError(13, "socket is held", None, 10013)
        except OSError as inner:
            raise SystemError("<class 'OSError'> returned a result with an exception set") from inner

    SelfHealer("webapp", _boom, RestartBudget(), tray._wd_log).attempt("down")
    text = log.read_text(encoding="utf-8")
    assert "restart failed: SystemError: <class 'OSError'> returned a result" in text
    inner = OSError(13, "socket is held", None, 10013)
    assert f"{type(inner).__name__} errno={inner.errno} winerror={getattr(inner, 'winerror', None)}" in text
    assert "in _boom" in text and "The above exception was the direct cause" in text


def test_the_suite_never_writes_the_checkouts_watchdog_log():
    assert tray.PROJECT_ROOT not in tray.WATCHDOG_LOG.parents


def test_a_long_traceback_keeps_both_ends():
    def _deep(n: int) -> None:
        if n:
            exec("_deep(n - 1)", {"_deep": _deep, "n": n})  # a frame per level: no repeat folding
        raise OSError(5, "first")

    try:
        try:
            _deep(60)
        except OSError as inner:
            raise RuntimeError("last") from inner
    except RuntimeError as exc:
        detail = failure_detail(exc).splitlines()
    assert len(detail) == 2 + MAX_TRACEBACK_LINES
    assert detail[2].strip().startswith("Traceback") and detail[-1].strip() == "RuntimeError: last"
    assert sum("lines left out" in line for line in detail) == 1


class _FakeManager:
    def __init__(self, healths: List[str]) -> None:
        self.healths = healths
        self.config = SimpleNamespace(enabled=True, port=18445)
        self.calls: List[str] = []
        self.pids: List[int] = []
        self.wait_raises = False

    def probe_health(self) -> str:
        return self.healths.pop(0) if len(self.healths) > 1 else self.healths[0]

    def child_exit_code(self):
        return 1

    def status(self):
        return SimpleNamespace(ownership=OWNERSHIP_NONE)

    def stop(self):
        self.calls.append("stop")

    def start(self, wait: bool = True):
        self.calls.append("start")
        self.pids.append(100 + len(self.pids) + 1)
        return SimpleNamespace(health=HEALTH_ANSWERING, detail="running")

    def restart(self, wait: bool = True):
        self.calls.append("restart")
        return self.start(wait=wait)

    def child_pid(self):
        return self.pids[-1] if self.pids else None

    def wait_until_ready(self) -> None:
        self.calls.append("wait")
        if self.wait_raises:
            raise RuntimeError("did not become ready")


class _ProcessTable:
    """A fake process table + clock for the respawn guard."""

    def __init__(self) -> None:
        self.now = 0.0
        self.alive: set[int] = set()
        self.stopped: List[int] = []

    def clock(self) -> float:
        return self.now

    def identity(self, pid: int):
        return pid if pid in self.alive else None

    def stop_tree(self, pid: int) -> None:
        self.stopped.append(pid)
        self.alive.discard(pid)


def _tray(
    manager: _FakeManager,
    monkeypatch,
    lines: List[str],
    table: _ProcessTable | None = None,
) -> tray.TrayApp:
    table = table or _ProcessTable()
    app = tray.TrayApp.__new__(tray.TrayApp)
    app.manager = manager
    app.respawn_guard = RespawnGuard(
        lambda _m: None,
        identity=table.identity,
        stop_tree=table.stop_tree,
        clock=table.clock,
    )
    budget = RestartBudget(clock=table.clock)
    app.webapp_healer = SelfHealer("webapp", app._restart_webapp_for_heal, budget, lines.append)
    app.escalation = Escalation(
        app._force_restart_webapp, budget, lambda _line: None, lambda *a: tray._alert(*a),
        lambda *_a: {}, clock=table.clock,
    )
    return app


def test_wedged_webapp_is_stopped_then_reclaimed_then_started(monkeypatch):
    lines: List[str] = []
    reclaimed: List[int] = []
    monkeypatch.setattr(tray, "_reclaim_port", lambda port: reclaimed.append(port))
    manager = _FakeManager([HEALTH_BOUND_NOT_ANSWERING] * 3 + [HEALTH_ANSWERING])
    app = _tray(manager, monkeypatch, lines)
    app._heal_webapp(3 + WEDGE_GRACE_PROBES)
    assert manager.calls == ["stop", "start"]
    assert reclaimed == [18445]
    assert lines[0].startswith("SELF-HEAL webapp restarting (13 failed probes, health=bound_not_answering")
    assert "process exited with code 1" in lines[0]
    assert lines[1] == "SELF-HEAL webapp spawned webapp pid 101"


def test_a_second_spawn_is_refused_while_the_first_child_is_still_starting(monkeypatch):
    """A slow boot (child alive, port not bound yet) must not get a second copy."""
    lines: List[str] = []
    table = _ProcessTable()
    manager = _FakeManager([HEALTH_DOWN])
    app = _tray(manager, monkeypatch, lines, table)
    table.alive.add(101)

    assert app._restart_webapp_for_heal() == "spawned webapp pid 101"
    table.now = 120.0  # well inside the startup window, child still alive
    assert app._restart_webapp_for_heal() == "refused: webapp pid 101 is still starting"
    assert manager.calls == ["start"]
    assert table.stopped == []


def test_a_child_past_its_startup_window_is_stopped_before_the_next_spawn(monkeypatch):
    lines: List[str] = []
    table = _ProcessTable()
    manager = _FakeManager([HEALTH_DOWN])
    app = _tray(manager, monkeypatch, lines, table)
    table.alive.add(101)
    app._restart_webapp_for_heal()
    table.alive.add(102)
    table.now = 301.0

    assert app._restart_webapp_for_heal() == "stopped webapp pid 101, spawned webapp pid 102"
    assert table.stopped == [101]
    assert manager.calls == ["start", "start"]


def test_the_heal_leaves_a_starting_child_alone_without_spending_budget(monkeypatch):
    lines: List[str] = []
    table = _ProcessTable()
    manager = _FakeManager([HEALTH_DOWN])
    app = _tray(manager, monkeypatch, lines, table)
    table.alive.add(101)
    app.respawn_guard.track(101)

    app._heal_webapp(5)
    assert manager.calls == [] and lines == []
    assert app.webapp_healer._budget.blocked_reason() is None


def test_a_boot_whose_readiness_wait_times_out_still_leaves_the_child_tracked(monkeypatch):
    """The pid reaches the guard before the wait, so the timed-out child is never
    forgotten and a later heal refuses instead of stacking a second copy."""
    lines: List[str] = []
    table = _ProcessTable()
    manager = _FakeManager([HEALTH_DOWN])
    manager.wait_raises = True
    app = _tray(manager, monkeypatch, lines, table)
    table.alive.add(101)

    try:
        app._start_webapp(restart=False)
    except RuntimeError:
        pass
    assert app.respawn_guard.pid == 101
    assert app._restart_webapp_for_heal() == "refused: webapp pid 101 is still starting"
    assert manager.calls == ["start", "wait"]


def test_the_wedge_handler_backs_off_for_a_starting_child_and_rearms(monkeypatch):
    lines: List[str] = []
    notes: List[str] = []
    rearmed: List[bool] = []
    monkeypatch.setattr(tray, "_notify", lambda *a, **_k: notes.append(a[0]))
    monkeypatch.setattr(tray, "_wd_log", lines.append)
    table = _ProcessTable()
    app = _tray(_FakeManager([HEALTH_DOWN]), monkeypatch, [], table)
    app.watchdog = SimpleNamespace(rearm=lambda: rearmed.append(True))
    table.alive.add(101)
    app.respawn_guard.track(101)

    app._on_webapp_wedge(3)
    assert rearmed == [True] and notes == []
    assert lines == ["webapp pid 101 still starting (3 failed probes)"]


def test_webapp_answering_again_before_the_heal_is_left_alone(monkeypatch):
    lines: List[str] = []
    manager = _FakeManager([HEALTH_ANSWERING])
    app = _tray(manager, monkeypatch, lines)
    app._heal_webapp(50)
    assert manager.calls == [] and lines == []


def test_session_host_heal_spawns_only_when_nothing_listens(monkeypatch):
    spawned: List[list] = []
    monkeypatch.setattr(tray, "_session_host_port", lambda: 18446)
    monkeypatch.setattr(tray.subprocess, "Popen", lambda cmd, **_kw: spawned.append(cmd))
    monkeypatch.setattr(tray, "SESSION_HOST_LOG", Path("nul") if tray.sys.platform == "win32" else Path("/dev/null"))
    app = tray.TrayApp.__new__(tray.TrayApp)

    monkeypatch.setattr(tray.registered_trays, "port_listening", lambda _p: True)
    monkeypatch.setattr(tray, "port_owner", lambda _port, _root: SimpleNamespace(state=tray.OURS, detail=""))
    assert app._start_session_host() == "adopted the session-host already listening on :18446"
    assert spawned == []

    monkeypatch.setattr(tray.registered_trays, "port_listening", lambda _p: False)
    assert app._start_session_host() == "spawned a detached session-host on :18446"
    assert spawned[0][-3:] == ["session-host", "--port", "18446"]


def test_session_host_watchdog_never_kills(monkeypatch):
    """The session-host path has no stop or reclaim in it: a listening one,
    however slow, counts as up, and a dead one is only respawned."""
    called: List[str] = []
    monkeypatch.setattr(tray, "_reclaim_port", lambda p: called.append("reclaim"))
    monkeypatch.setattr(tray.TrayApp, "_stop_session_host", lambda self: called.append("stop"))
    app = tray.TrayApp.__new__(tray.TrayApp)
    app.session_host_healer = SelfHealer(
        "session-host", lambda: called.append("start") or "spawned", RestartBudget(), lambda _m: None
    )
    app._heal_session_host(2)
    assert called == ["start"]


def test_webapp_warning_lands_in_the_rotating_log(tmp_path, monkeypatch):
    path = tmp_path / "webapp-warnings.log"
    monkeypatch.setattr(observability, "_WARNINGS_LOG_PATH", path)
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        observability.ensure_warning_log_handler()
        observability.ensure_warning_log_handler()  # idempotent
        added = [h for h in root.handlers if h not in before]
        assert len(added) == 1
        assert isinstance(added[0], logging.handlers.RotatingFileHandler)
        logging.getLogger("app.webapp.probe").warning("⚠️ probe warning")
        logging.getLogger("app.webapp.probe").info("not persisted")
        added[0].flush()
        text = path.read_text(encoding="utf-8")
        assert "[WARNING] app.webapp.probe: ⚠️ probe warning" in text
        assert "not persisted" not in text
    finally:
        for h in root.handlers[:]:
            if h not in before:
                root.removeHandler(h)
                h.close()



class _DownManager(_FakeManager):
    """A webapp that never answers and has nothing listening."""

    def __init__(self) -> None:
        super().__init__([HEALTH_DOWN])

    def probe(self) -> ProbeVerdict:
        return ProbeVerdict(HEALTH_DOWN, "", 0)


def test_tray_watchdogs_hand_every_failed_probe_to_their_recovery_policy(monkeypatch):
    """The two real watchdogs the tray builds fire ``on_failing`` from the alert
    on, which is what drives the self-heal; a vendored watchdog that dropped the
    hook would leave both services dead until someone restarted the tray."""
    manager = _DownManager()
    monkeypatch.setattr(tray, "WebappManager", lambda _cfg: manager)
    monkeypatch.setattr(tray, "load_config", lambda _cfg: manager.config)
    monkeypatch.setattr(tray, "read_tunnel_hostname", lambda _path: None)
    monkeypatch.setattr(tray, "_notify", lambda *_a, **_kw: None)
    monkeypatch.setattr(tray, "_wd_log", lambda _msg: None)
    monkeypatch.setattr(tray, "_session_host_port", lambda: 18446)
    monkeypatch.setattr(tray.registered_trays, "port_listening", lambda _p: False)

    app = tray.TrayApp(SimpleNamespace(webapp=None), instance=None)
    webapp_attempts: List[str] = []
    session_host_attempts: List[str] = []
    monkeypatch.setattr(app.webapp_healer, "attempt", webapp_attempts.append)
    monkeypatch.setattr(app.session_host_healer, "attempt", session_host_attempts.append)

    for _ in range(tray.DEFAULT_FAILURES_TO_ALERT + 1):
        app.watchdog.tick()
    for _ in range(tray.SESSION_HOST_FAILURES_TO_ALERT + 1):
        app.session_host_watchdog.tick()

    n = tray.DEFAULT_FAILURES_TO_ALERT
    assert webapp_attempts == [
        f"{n} failed probes, health=down, spawned webapp process exited with code 1",
        f"{n + 1} failed probes, health=down, spawned webapp process exited with code 1",
    ]
    m = tray.SESSION_HOST_FAILURES_TO_ALERT
    assert session_host_attempts == [
        f"{m} probes found nothing listening",
        f"{m + 1} probes found nothing listening",
    ]
