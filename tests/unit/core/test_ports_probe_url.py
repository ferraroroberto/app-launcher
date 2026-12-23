"""The port-listeners probe carries each listener's Open URL.

``GET /api/ports/probe`` builds that URL server side from the same helper a
running app's Open uses (``src/ports/app_links.py``), so it names an address the
caller can reach. The scheme probe can take seconds and the Apps tab polls the
route, so each answered (pid, port) is probed once. With no address at all there
is no URL, and nothing is probed.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.webapp.routers import misc
from app.webapp.routers.machine import apps as apps_router
from src import diagnostics, system_load
from src.diagnostics import PortOwner
from src.ports import app_links
from src.ports.listeners import ListenerSampler, _Snapshot
from src.ports_scan import Listener
from src.request_timing import TimedExecutor
from tests._fixture_auth import AUTH

PRIVATE = "192.0.2.10"
PHONE = "pc.example-tailnet.ts.net"
STALE = "other-pc.example-tailnet.ts.net"


def _owners():
    return [
        PortOwner(pid=11, port=8501, name="pythonw.exe"),
        PortOwner(pid=12, port=8443, name="python.exe"),
    ]


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    app_links.reset()
    monkeypatch.setattr(system_load, "private_ip", lambda: PRIVATE)
    yield
    app_links.reset()


def _probe_calls(monkeypatch):
    calls = []

    def fake_scheme(port):
        calls.append(port)
        return "https" if port == 8443 else "http"

    monkeypatch.setattr(app_links, "probe_scheme", fake_scheme)
    # The route reads the sampler's cache; a fresh scan landed just now.
    sampler = ListenerSampler(_owners)
    sampler._snapshot = _Snapshot(tuple(_owners()), sampler._clock())
    monkeypatch.setattr(misc, "SAMPLER", sampler)
    return calls


@pytest.mark.parametrize(("page", "host"), [("127.0.0.1:8445", PRIVATE), (f"{PHONE}:8445", PHONE)])
def test_listeners_carry_a_url_the_caller_can_reach(webapp_client, monkeypatch, page, host):
    client, app, _ = webapp_client
    calls = _probe_calls(monkeypatch)
    app.state.app_config = replace(app.state.app_config, tailnet_host=STALE)

    rows = client.get("/api/ports/probe", headers={"host": page}).json()["listeners"]
    urls = {r["port"]: r["url"] for r in rows}
    assert urls == {8501: f"http://{host}:8501/", 8443: f"https://{host}:8443/"}

    # A second poll reuses each answered scheme.
    client.get("/api/ports/probe", headers={"host": page})
    assert sorted(calls) == [8443, 8501], calls


def test_no_address_at_all_means_no_url_and_no_probe(webapp_client, monkeypatch):
    client, app, _ = webapp_client
    calls = _probe_calls(monkeypatch)
    monkeypatch.setattr(system_load, "private_ip", lambda: None)
    app.state.app_config = replace(app.state.app_config, tailnet_host="")

    rows = client.get("/api/ports/probe", headers={"host": "127.0.0.1"}).json()["listeners"]
    assert [r["url"] for r in rows] == [None, None]
    assert calls == []


def test_probe_never_runs_the_scan_itself(webapp_client, monkeypatch):
    """The scan takes seconds on a slow box. The route answers from the
    sampler's cache; a scan that has not landed reads unknown with its reason,
    never an empty list."""
    _, app, _ = webapp_client
    monkeypatch.setattr(app_links, "probe_scheme", lambda _port: "http")

    # Ordered by events, not a wall-clock budget: the scan holds until the test
    # releases it, so the route either answers while the scan is provably still
    # running or the test fails.
    scan_started = threading.Event()
    release = threading.Event()
    scan_finished = threading.Event()

    def slow_scan():
        scan_started.set()
        release.wait(5.0)
        scan_finished.set()
        return _owners()

    pool = TimedExecutor("test-probe-scan", max_workers=1)
    sampler = ListenerSampler(slow_scan, pool=pool)
    monkeypatch.setattr(misc, "SAMPLER", sampler)

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            probe = await client.get("/api/ports/probe")
            for _ in range(500):
                if scan_started.is_set():
                    break
                await asyncio.sleep(0.01)
            health = await client.get("/healthz")
            answered_mid_scan = scan_started.is_set() and not scan_finished.is_set()
            release.set()
            await sampler.tick_once()
            landed = await client.get("/api/ports/probe")
            return probe, health, answered_mid_scan, landed

    try:
        probe, health, answered_mid_scan, landed = asyncio.run(run())
    finally:
        release.set()
        pool.shutdown(wait=True, cancel_futures=True)
    assert health.status_code == 200
    assert answered_mid_scan, "the route waited for the scan instead of answering from the cache"
    body = probe.json()
    assert probe.status_code == 200
    assert (body["state"], body["reason"], body["listeners"]) == ("unknown", "warming", None)
    assert landed.json()["state"] == "ok"
    assert sorted(r["port"] for r in landed.json()["listeners"]) == [8443, 8501]


def test_stopping_a_port_marks_the_cached_list_dirty(monkeypatch):
    monkeypatch.setattr(misc, "listener_pids", lambda port: [4242])
    monkeypatch.setattr(misc, "kill_pids", lambda pids: (list(pids), []))
    sampler = ListenerSampler(_owners)
    sampler._snapshot = _Snapshot(tuple(_owners()), sampler._clock())
    monkeypatch.setattr(misc, "SAMPLER", sampler)

    assert asyncio.run(misc.kill_port(8501))["killed"] == [4242]

    assert sampler._snapshot.at <= sampler._dirty_at


_APP_PORT = 8377
_PHONE_CLIENT = "192.0.2.44"  # never one of this machine's own addresses


class _PyProc:
    def __init__(self, pid: int) -> None:
        self.pid = pid

    def name(self) -> str:
        return "python.exe"

    def exe(self) -> str:
        return "python.exe"

    def cwd(self) -> str:
        return f"C:/stub/{self.pid}"

    def cmdline(self) -> list:
        return ["python"]


def _fake_machine(monkeypatch, bound) -> None:
    """A socket table where ``_APP_PORT`` listens on each ``bound`` address, one pid each,
    read through both the Other ports list and the Running card."""
    table = [Listener(address, _APP_PORT, 11 + n) for n, address in enumerate(bound)]
    monkeypatch.setattr(
        diagnostics, "scan_listeners",
        lambda port=None: [item for item in table if port in (None, item.port)],
    )
    monkeypatch.setattr(diagnostics, "psutil", SimpleNamespace(
        AccessDenied=PermissionError, NoSuchProcess=LookupError, Process=_PyProc,
    ))
    monkeypatch.setattr(diagnostics, "_ppid_lookup", lambda: lambda _pid: None)
    owners = diagnostics.list_app_listeners()
    sampler = ListenerSampler(lambda: owners)
    sampler._snapshot = _Snapshot(tuple(owners), sampler._clock())
    monkeypatch.setattr(misc, "SAMPLER", sampler)

    instance = SimpleNamespace(app_id="usage", name="Usage", kind="webapp", pid=11, started_at=1000.0)
    monkeypatch.setattr(apps_router.app_runtime, "prune_dead", lambda: None)
    monkeypatch.setattr(apps_router.app_runtime, "list_running", lambda: [instance])
    monkeypatch.setattr(apps_router, "listening_port_for_pid_tree", lambda _pid: _APP_PORT)
    monkeypatch.setattr(apps_router, "detect_local_scheme", lambda _port: "http")
    monkeypatch.setattr(app_links, "probe_scheme", lambda _port: "http")


@pytest.mark.parametrize(("caller", "page", "bound", "url", "this_pc_only"), [
    pytest.param(_PHONE_CLIENT, PRIVATE, ["127.0.0.1"], None, True, id="loopback-app-from-a-phone"),
    pytest.param(_PHONE_CLIENT, PRIVATE, ["127.0.0.1", "[::1]"], None, True, id="both-loopbacks"),
    pytest.param("127.0.0.1", "127.0.0.1", ["127.0.0.1"], "http://127.0.0.1:8377/", False, id="from-this-pc"),
    pytest.param("127.0.0.1", "127.0.0.1", ["[::1]"], "http://[::1]:8377/", False, id="ipv6-from-this-pc"),
    pytest.param(_PHONE_CLIENT, PRIVATE, ["0.0.0.0"], f"http://{PRIVATE}:8377/", False, id="all-addresses"),
    pytest.param("127.0.0.1", "127.0.0.1", ["0.0.0.0"], f"http://{PRIVATE}:8377/", False, id="all-from-this-pc"),
    # A second process answering on the network (a proxy such as `tailscale serve`).
    pytest.param(_PHONE_CLIENT, PRIVATE, ["127.0.0.1", "100.64.0.5"], f"http://{PRIVATE}:8377/", False, id="proxied"),
])
def test_a_loopback_only_app_is_linked_only_for_this_pc(
    webapp_client, monkeypatch, caller, page, bound, url, this_pc_only,
):
    _, app, _ = webapp_client
    _fake_machine(monkeypatch, bound)
    client = TestClient(app, client=(caller, 50000), headers=AUTH)
    headers = {"host": f"{page}:8445"}

    rows = [
        client.get("/api/ports/probe", headers=headers).json()["listeners"][0],
        client.get("/api/apps/running", headers=headers).json()["running"][0],
    ]
    assert [(r["url"], r.get("this_pc_only", False)) for r in rows] == [(url, this_pc_only)] * 2


@pytest.mark.parametrize("session_host_port", [8446, 9123])
@pytest.mark.parametrize("caller", ["127.0.0.1", _PHONE_CLIENT])
def test_the_configured_session_host_port_reads_as_the_session_host_with_no_open(
    webapp_client, monkeypatch, caller, session_host_port,
):
    _, app, _ = webapp_client
    cfg = replace(app.state.webapp_config, session_host_port=session_host_port)
    app.state.webapp_config = cfg
    owners = [
        PortOwner(pid=21, port=8377, name="python.exe", addresses=("0.0.0.0",)),  # port-host-exempt: a wildcard bind
        # No parent listener, as for a detached host; loopback only, as it binds.
        PortOwner(pid=22, port=session_host_port, name="python.exe", addresses=("127.0.0.1",)),  # port-host-exempt: its loopback bind
    ]
    sampler = ListenerSampler(lambda: owners)
    sampler._snapshot = _Snapshot(tuple(owners), sampler._clock())
    monkeypatch.setattr(misc, "SAMPLER", sampler)
    monkeypatch.setattr(app_links, "probe_scheme", lambda _port: "http")
    client = TestClient(app, client=(caller, 50000), headers=AUTH)

    rows = {r["port"]: r for r in client.get("/api/ports/probe", headers={"host": f"{PRIVATE}:8445"}).json()["listeners"]}

    host = rows[session_host_port]
    assert (host["app"], host["service"], host["role"]) == ("Session host", "Session host", "session-host")
    assert host["url"] is None
    assert host["this_pc_only"] is False
    assert rows[8377]["role"] == ""
