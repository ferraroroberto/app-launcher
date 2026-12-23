"""/api/apps/running surface — launcher-spawned app tracking (issue #35).

In-process FastAPI ``TestClient``, same pattern as
``test_webapp_api_apps.py``. ``psutil`` is faked in both
``src.app_runtime`` and ``src.diagnostics`` — no real processes spawn.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Iterator, List, Optional

import pytest

from src import app_runtime
from src.diagnostics import listening_port_for_pid_tree

# --------------------------------------------------------------- fake psutil


class _NoSuchProcess(Exception):
    pass


class _AccessDenied(Exception):
    pass


class _TimeoutExpired(Exception):
    pass


class FakeProc:
    """Minimal stand-in for ``psutil.Process``."""

    def __init__(
        self,
        pid: int,
        *,
        running: bool = True,
        create_time: float = 0.0,
        children: Optional[List["FakeProc"]] = None,
        listen_port: Optional[int] = None,
    ) -> None:
        self.pid = pid
        self._running = running
        self._create_time = create_time
        self._children = children or []
        self._listen_port = listen_port
        self.terminated = False
        self.killed = False

    def is_running(self) -> bool:
        return self._running

    def create_time(self) -> float:
        return self._create_time

    def children(self, recursive: bool = False) -> List["FakeProc"]:
        return list(self._children)

    def net_connections(self, kind: str = "inet"):
        if self._listen_port is None:
            return []
        laddr = SimpleNamespace(ip="0.0.0.0", port=self._listen_port)
        return [SimpleNamespace(status="LISTEN", laddr=laddr, pid=self.pid)]

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True


class FakePsutil:
    """Configurable fake exposing the psutil surface the code touches."""

    NoSuchProcess = _NoSuchProcess
    AccessDenied = _AccessDenied
    TimeoutExpired = _TimeoutExpired
    CONN_LISTEN = "LISTEN"

    def __init__(self) -> None:
        self._procs: dict[int, FakeProc] = {}
        self._exists: set[int] = set()

    def register(self, proc: FakeProc, exists: bool = True) -> FakeProc:
        self._procs[proc.pid] = proc
        if exists:
            self._exists.add(proc.pid)
        return proc

    def pid_exists(self, pid: int) -> bool:
        return pid in self._exists

    def Process(self, pid: int) -> FakeProc:
        if pid not in self._procs:
            raise _NoSuchProcess(pid)
        return self._procs[pid]

    def wait_procs(self, procs, timeout=None):
        return list(procs), []


@pytest.fixture
def fake_psutil(monkeypatch) -> Iterator[FakePsutil]:
    """Swap a fresh FakePsutil into src.diagnostics; clear the tracker.

    One patch point since #689: ``app_runtime._is_alive`` delegates its
    PID-reuse-guarded liveness check to ``diagnostics.is_pid_alive`` rather
    than keeping a second psutil import of its own.
    """
    fake = FakePsutil()
    import src.diagnostics as diagnostics_mod

    monkeypatch.setattr(diagnostics_mod, "psutil", fake)
    # The route also reads each port's bind: never the host's own socket table.
    monkeypatch.setattr(diagnostics_mod, "scan_listeners", lambda port=None: [])
    # The spawn tracker is module-level — reset it so tests don't bleed.
    app_runtime._instances.clear()
    yield fake
    app_runtime._instances.clear()


def _alive_proc(fake: FakePsutil, inst, **kw) -> FakeProc:
    """Register a FakeProc that ``prune_dead`` will treat as alive."""
    proc = FakeProc(inst.pid, create_time=inst.started_at, **kw)
    return fake.register(proc)


# --------------------------------------------------------------- GET /running


class TestGetRunningApps:
    def test_empty_when_nothing_launched(self, webapp_client, fake_psutil):
        client, _, _ = webapp_client
        resp = client.get("/api/apps/running")
        assert resp.status_code == 200
        assert resp.json() == {"running": []}

    def test_row_shape_with_no_listener(self, webapp_client, fake_psutil):
        client, app, _ = webapp_client
        app.state.app_config.tailnet_host = "pc.example-tailnet.ts.net"
        inst = app_runtime.record_spawn(
            "voice-transcriber-webapp", "Voice Transcriber", "webapp", 12345
        )
        _alive_proc(fake_psutil, inst)  # alive, but binds no port

        resp = client.get("/api/apps/running")
        assert resp.status_code == 200
        running = resp.json()["running"]
        assert len(running) == 1
        row = running[0]
        assert row["app_id"] == "voice-transcriber-webapp"
        assert row["name"] == "Voice Transcriber"
        assert row["kind"] == "webapp"
        assert row["pid"] == 12345
        assert row["alive"] is True
        assert row["port"] is None
        assert row["url"] is None
        assert isinstance(row["started_at"], int)

    def test_resolves_port_and_https_url(
        self, webapp_client, fake_psutil, monkeypatch
    ):
        client, app, _ = webapp_client
        from app.webapp.routers.machine import apps as apps_router

        # An HTTPS sibling — the scheme probe sees a TLS handshake.
        monkeypatch.setattr(apps_router, "detect_local_scheme", lambda _p: "https")
        app.state.app_config.tailnet_host = "other-pc.example-tailnet.ts.net"
        inst = app_runtime.record_spawn("vt", "Voice Transcriber", "webapp", 100)
        # The bat's python descendant owns the socket, not the root cmd.
        child = FakeProc(200, listen_port=8501)
        _alive_proc(fake_psutil, inst, children=[child])

        # The address the page is on wins over a configured one.
        resp = client.get("/api/apps/running", headers={"host": "pc.example-tailnet.ts.net:8445"})
        row = resp.json()["running"][0]
        assert row["port"] == 8501
        assert row["url"] == "https://pc.example-tailnet.ts.net:8501/"

    def test_resolves_http_url_for_plain_app(
        self, webapp_client, fake_psutil, monkeypatch
    ):
        client, app, _ = webapp_client
        from app.webapp.routers.machine import apps as apps_router

        # A plain-HTTP Streamlit app — the TLS handshake fails.
        monkeypatch.setattr(apps_router, "detect_local_scheme", lambda _p: "http")
        app.state.app_config.tailnet_host = "pc.example-tailnet.ts.net"
        inst = app_runtime.record_spawn("rep", "Reporting", "streamlit", 100)
        child = FakeProc(200, listen_port=8501)
        _alive_proc(fake_psutil, inst, children=[child])

        resp = client.get("/api/apps/running", headers={"host": "192.0.2.77:8445"})
        row = resp.json()["running"][0]
        assert row["url"] == "http://192.0.2.77:8501/"

    def test_url_null_when_no_address_is_known(
        self, webapp_client, fake_psutil, monkeypatch
    ):
        client, app, _ = webapp_client
        from src import system_load

        monkeypatch.setattr(system_load, "private_ip", lambda: None)
        app.state.app_config.tailnet_host = ""
        inst = app_runtime.record_spawn("vt", "Voice Transcriber", "webapp", 100)
        child = FakeProc(200, listen_port=8501)
        _alive_proc(fake_psutil, inst, children=[child])

        resp = client.get("/api/apps/running", headers={"host": "127.0.0.1:8445"})
        row = resp.json()["running"][0]
        assert row["port"] == 8501
        assert row["url"] is None

    def test_prune_removes_dead_pid(self, webapp_client, fake_psutil):
        client, _, _ = webapp_client
        inst = app_runtime.record_spawn("vt", "Voice Transcriber", "webapp", 100)
        # PID no longer exists — register nothing / mark not-exists.
        fake_psutil.register(
            FakeProc(100, create_time=inst.started_at), exists=False
        )
        resp = client.get("/api/apps/running")
        assert resp.json() == {"running": []}

    def test_prune_removes_pid_reuse(self, webapp_client, fake_psutil):
        client, _, _ = webapp_client
        inst = app_runtime.record_spawn("vt", "Voice Transcriber", "webapp", 100)
        # PID exists but create_time is far from started_at → reused PID.
        fake_psutil.register(
            FakeProc(100, create_time=inst.started_at - 500.0)
        )
        resp = client.get("/api/apps/running")
        assert resp.json() == {"running": []}


# --------------------------------------------------------------- POST /stop


class TestStopAppInstance:
    def test_stop_tracked_instance(self, webapp_client, fake_psutil, monkeypatch):
        client, _, _ = webapp_client
        from app.webapp.routers.machine import apps as apps_router

        called: list[int] = []
        monkeypatch.setattr(
            apps_router, "kill_process_tree", lambda pid: called.append(pid)
        )
        app_runtime.record_spawn("vt", "Voice Transcriber", "webapp", 4242)

        resp = client.post("/api/apps/vt/instances/4242/stop")
        assert resp.status_code == 200
        assert resp.json() == {"stopped": 4242}
        assert called == [4242]
        assert not app_runtime.is_tracked("vt", 4242)

    def test_stop_untracked_returns_404(self, webapp_client, fake_psutil):
        client, _, _ = webapp_client
        resp = client.post("/api/apps/ghost/instances/9999/stop")
        assert resp.status_code == 404


# --------------------------------------------------------------- auth gate


class TestAuth:
    def test_running_requires_token(self, webapp_client, fake_psutil):
        client, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        assert client.get("/api/apps/running").status_code == 401
        ok = client.get(
            "/api/apps/running",
            headers={"Authorization": "Bearer secret-token"},
        )
        assert ok.status_code == 200

    def test_stop_requires_token(self, webapp_client, fake_psutil):
        client, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        resp = client.post("/api/apps/vt/instances/1/stop")
        assert resp.status_code == 401


# --------------------------------------------- diagnostics helper unit test


class TestListeningPortForPidTree:
    def test_finds_port_on_descendant(self, fake_psutil):
        child = FakeProc(200, listen_port=8502)
        root = FakeProc(100, children=[child])
        fake_psutil.register(root)
        assert listening_port_for_pid_tree(100) == 8502

    def test_none_when_nothing_listening(self, fake_psutil):
        root = FakeProc(100, children=[FakeProc(200)])
        fake_psutil.register(root)
        assert listening_port_for_pid_tree(100) is None

    def test_none_when_root_missing(self, fake_psutil):
        assert listening_port_for_pid_tree(404) is None


# --------------------------------------------- re-adoption across a restart


def _fresh_launcher(monkeypatch) -> None:
    """What a launcher restart does to the tracker: memory gone, file kept."""
    monkeypatch.setattr(app_runtime, "_instances", {})
    monkeypatch.setattr(app_runtime, "_loaded", False)


class TestReadoptAfterRestart:
    def test_still_running_app_is_readopted(self, fake_psutil, monkeypatch):
        inst = app_runtime.record_spawn("cm", "Content Manager", "webapp", 100)
        _alive_proc(fake_psutil, inst)
        _fresh_launcher(monkeypatch)

        app_runtime.adopt_previous()

        assert [(i.app_id, i.pid) for i in app_runtime.list_running()] == [("cm", 100)]
        assert app_runtime.is_tracked("cm", 100)

    def test_gone_app_is_named_in_a_warning_and_dropped(
        self, fake_psutil, monkeypatch, caplog
    ):
        alive = app_runtime.record_spawn("cm", "Content Manager", "webapp", 100)
        app_runtime.record_spawn("arch", "Archive Run", "streamlit", 200)
        _alive_proc(fake_psutil, alive)  # pid 200 is never registered: it died
        _fresh_launcher(monkeypatch)

        with caplog.at_level("WARNING", logger="src.app_runtime"):
            app_runtime.adopt_previous()

        warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1 and "'Archive Run'" in warnings[0] and "pid=200" in warnings[0]
        assert [i.pid for i in app_runtime.list_running()] == [100]
        saved = json.loads(app_runtime.STATE_FILE.read_text(encoding="utf-8"))
        assert [row["pid"] for row in saved] == [100]

    def test_stop_forgets_the_record_on_disk(self, webapp_client, fake_psutil):
        client, _, _ = webapp_client
        inst = app_runtime.record_spawn("cm", "Content Manager", "webapp", 100)
        _alive_proc(fake_psutil, inst)

        assert client.post("/api/apps/cm/instances/100/stop").status_code == 200

        assert json.loads(app_runtime.STATE_FILE.read_text(encoding="utf-8")) == []

    def test_unreadable_file_starts_empty(self, fake_psutil, monkeypatch):
        app_runtime.STATE_FILE.write_text("{not json", encoding="utf-8")
        _fresh_launcher(monkeypatch)

        app_runtime.adopt_previous()

        assert app_runtime.list_running() == []
