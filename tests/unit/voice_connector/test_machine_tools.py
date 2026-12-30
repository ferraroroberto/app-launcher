"""The machine report and guarded actions by voice, on a vendor's server
against a fake hub: every hub request lands in :class:`FakeHub`."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple

import anyio
import pytest
import requests
from mcp.server.mcpserver.exceptions import ToolError

from app.webapp.voice_connector.server import build_vendor_server
from src.clients.hub_machine import HubMachine
from src.voice_connector.guard import armed
from src.voice_connector.guard.call_log import CallLog
from src.voice_connector.tooling import machine
from tests._voice_launcher import FakeLauncher

HUB = "http://127.0.0.1:8000"
TAKES_DOWN = ["the Docker engine"] + [f"container web-{n}" for n in range(1, 13)]
HUB_CONFIRM = "hub-confirm-token"


class Response:
    def __init__(self, status: int, body: Any) -> None:
        self.status_code, self._body = status, body

    def json(self) -> Any:
        if self._body is None:
            raise ValueError("not JSON")
        return self._body


class FakeHub:
    """``answers`` maps a route's last segment to ``(status, body)`` or an
    exception to raise."""

    def __init__(self) -> None:
        self.calls: List[Tuple[str, str, Any]] = []
        self.answers: Dict[str, Any] = {
            "processes": (200, {"state": "ok", "processes": [
                {"pid": 41, "name": "python.exe", "entry": "loop.py", "started_at": 1000.5, "memory_mb": 900.0,
                 "cpu_percent": None, "owner": {"class": "unknown"}},
                {"pid": 42, "name": "node.exe", "entry": None, "started_at": 2000.0, "memory_mb": 50.0,
                 "cpu_percent": 80.0, "owner": {"class": "fleet-app"}},
            ]}),
            "dry-run": (200, {"host_id": "desk", "action": "docker-restart", "target": {},
                              "takes_down": TAKES_DOWN, "notes": ["A container comes back only if its policy says so"],
                              "confirm": HUB_CONFIRM, "expires_in_s": 120}),
            "run": (200, {"ok": True, "outcome": "confirmed", "detail": "The engine stopped and runs again"}),
        }

    def request(self, method: str, url: str, **kwargs: Any) -> Response:
        assert url.startswith(HUB + "/admin/api/machines/"), url
        assert kwargs["allow_redirects"] is False
        route = url.rsplit("/", 1)[1]
        self.calls.append((method, route, kwargs.get("json")))
        answer = self.answers[route]
        if isinstance(answer, BaseException):
            raise answer
        if callable(answer):
            answer = answer()
        return Response(*answer)

    def routes(self) -> List[str]:
        return [route for _, route, _ in self.calls]


def client(hub: FakeHub, *, enabled: bool = True) -> HubMachine:
    cfg = SimpleNamespace(llm_hub_enabled=enabled, llm_hub_url=HUB)
    return HubMachine(lambda: cfg, session=hub)


@pytest.fixture
def armed_file(tmp_path: Path) -> Path:
    path = tmp_path / "armed.json"
    armed.arm(path)
    return path


class Voice:
    def __init__(self, hub: FakeHub, tmp_path: Path, armed_path: Path, **kwargs: Any) -> None:
        self.log = tmp_path / "calls.log"
        launcher = FakeLauncher()
        self.server = build_vendor_server("claude", CallLog(self.log), "abc1234", launcher.get, launcher.post,
                                          armed_path=armed_path, hub=client(hub, **kwargs))

    def call(self, name: str, **args: Any) -> Tuple[bool, Any]:
        async def go():
            return await self.server.call_tool(name, args)
        try:
            result = anyio.run(go)
        except ToolError as exc:
            return True, str(exc)
        text = result.content[0].text if result.content else ""
        try:
            return False, json.loads(text)
        except ValueError:
            return False, text

    def held(self, **args: Any) -> Dict[str, Any]:
        failed, body = self.call("machine_action", **(args or {"action": "docker-restart"}))
        assert not failed, body
        return body

    def confirmed(self, **args: Any) -> Tuple[bool, Any]:
        return self.call("confirm_action", confirm_id=self.held(**args)["confirm_id"])

    def verdicts(self) -> List[str]:
        return [json.loads(line)["verdict"] for line in self.log.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def hub() -> FakeHub:
    return FakeHub()


@pytest.fixture
def voice(hub: FakeHub, tmp_path: Path, armed_file: Path) -> Voice:
    return Voice(hub, tmp_path, armed_file)


def test_outside_the_armed_window_no_hub_route_is_called(hub, tmp_path, armed_file):
    voice = Voice(hub, tmp_path, armed_file)
    held = voice.held(action="stop-process", pid=41)
    hub.calls.clear()
    armed.disarm(armed_file)
    for name, args in (("machine_action", {"action": "stop-process", "pid": 41}),
                       ("machine_action", {"action": "docker-restart"}),
                       ("confirm_action", {"confirm_id": held["confirm_id"]})):
        failed, words = voice.call(name, **args)
        assert failed and "not armed" in words.lower()
    assert hub.calls == []


def test_the_read_back_names_everything_and_confirm_sends_the_hubs_confirm_once(voice, hub):
    held = voice.held()
    assert all(item in held["summary"] for item in TAKES_DOWN)
    assert "policy says so" in held["summary"] and "desk" in held["summary"]
    assert hub.routes() == ["dry-run"]
    failed, done = voice.call("confirm_action", confirm_id=held["confirm_id"])
    assert not failed and done["outcome"] == "confirmed" and "confirmed" in done["message"]
    assert hub.calls[-1] == ("POST", "run", {"action": "docker-restart", "target": {}, "confirm": HUB_CONFIRM})
    again, words = voice.call("confirm_action", confirm_id=held["confirm_id"])
    assert again and "already used" in words
    assert hub.routes() == ["dry-run", "run"]


def test_stopping_a_process_sends_the_start_time_the_hub_listed(voice, hub):
    voice.held(action="stop-process", pid=41)
    assert hub.calls[-1][2] == {"action": "stop-process", "target": {"pid": 41, "started_at": 1000.5}}


@pytest.mark.parametrize("kind", ["confirm-expired", "confirm-unknown"])
def test_a_spent_hub_confirm_is_said_and_never_retried(voice, hub, kind):
    hub.answers["run"] = (409, {"detail": {"refused": kind, "reason": "Refused: no"}})
    failed, body = voice.confirmed()
    assert not failed and "expired or was already used" in body["message"] and body["outcome"] == "refused"
    assert hub.routes() == ["dry-run", "run"] and f"refused:{kind}" in voice.verdicts()


@pytest.mark.parametrize("answer, words", [
    ((200, {"outcome": "not confirmed", "detail": "still there"}), "Not confirmed: still there"),
    ((200, {"outcome": "unknown"}), "Not confirmed."),
    ((200, {"ok": True}), "Not confirmed."),
    ((200, None), "Not confirmed"),
    ((500, {"detail": "boom"}), "Not confirmed"),
    (requests.ReadTimeout("slow"), "Not confirmed"),
    (requests.ConnectionError("Connection aborted"), "Not confirmed"),
    ((200, {"outcome": "failed", "detail": "no access"}), "It failed: no access"),
    (requests.ConnectTimeout("off"), "nothing was done"),
])
def test_only_a_confirmed_outcome_is_said_as_done(voice, hub, answer, words):
    hub.answers["run"] = answer
    failed, body = voice.confirmed()
    assert not failed and words in body["message"] and "Done" not in body["message"]
    assert hub.routes() == ["dry-run", "run"]


def test_a_refused_dry_run_holds_nothing_and_speaks_the_hubs_reason(voice, hub):
    hub.answers["dry-run"] = (409, {"detail": {"refused": "app-launcher", "reason": "Refused: App Launcher is kept"}})
    failed, words = voice.call("machine_action", action="stop-process", pid=42)
    assert failed and "App Launcher is kept" in words and "confirm" not in words


@pytest.mark.parametrize("args", [
    {"action": "reboot"}, {"action": "stop-process"}, {"action": "stop-process", "pid": 999},
    {"action": "container-restart"}, {"action": "wsl-terminate", "distro": " "},
])
def test_an_action_without_its_target_asks_for_no_dry_run(voice, hub, args):
    failed, words = voice.call("machine_action", **args)
    assert failed and "Nothing was done" in words
    assert "dry-run" not in hub.routes()


def test_a_slow_action_is_not_confirmed_and_its_end_is_reported_late(hub):
    release, arrived, late = threading.Event(), threading.Event(), []

    def slow():
        assert release.wait(5)
        return 200, {"outcome": "confirmed", "detail": "done"}

    hub.answers["run"] = slow
    held = {"action": "docker-restart", "target": {}, "confirm": HUB_CONFIRM}

    def sink(result):
        late.append(result)
        arrived.set()

    now = machine.send_held(client(hub), held, sink, answer_s=0.05)
    assert now["verdict"] == "unconfirmed" and "not confirmed" in now["message"]
    release.set()
    assert arrived.wait(5) and late[0]["verdict"] == "ok" and hub.routes() == ["run"]


def test_the_reads_say_what_is_unknown(voice, hub):
    listed = voice.call("machine_processes", sort="cpu")[1]
    assert [p["pid"] for p in listed["processes"]] == [42, 41]
    assert listed["processes"][1]["cpu_percent"] == "unknown"
    hub.answers["flags"] = (200, {"state": "unknown", "reason": "not confirmed: no_progress", "flagged": [],
                                  "checks": {"no_progress": {"state": "unknown"}}})
    assert "not an all clear" in voice.call("machine_flags")[1]["message"]
    flagged = [{"pid": n, "name": "x.exe", "flags": [{"reason": "idle"}]} for n in range(20)]
    hub.answers["flags"] = (200, {"state": "ok", "flagged": flagged, "checks": {}})
    second = voice.call("machine_flags", page=2)[1]
    assert len(second["flagged"]) == 5 and second["total"] == 20 and "page 2 of 2" in second["message"]
    hub.answers["report"] = (200, {"verdict": "unknown", "ram": {"state": "unknown"}, "offenders": {"state": "unknown"}})
    said = voice.call("machine_report")[1]["message"]
    assert "verdict is unknown" in said and "RAM is unknown" in said and "drive space is unknown" in said
    hub.answers["processes"] = (200, {"state": "unknown", "reason": "no table", "processes": None})
    failed, words = voice.call("machine_processes")
    assert failed and "unknown" in words


@pytest.mark.parametrize("enabled, answer", [(False, None), (True, requests.ConnectionError("refused"))])
def test_a_hub_that_is_off_or_down_reads_as_not_reachable(tmp_path, armed_file, enabled, answer):
    hub = FakeHub()
    hub.answers["flags"] = hub.answers["dry-run"] = answer
    voice = Voice(hub, tmp_path, armed_file, enabled=enabled)
    for name, args in (("machine_flags", {}), ("machine_action", {"action": "wsl-shutdown"})):
        failed, words = voice.call(name, **args)
        assert failed and "not reachable" in words
    assert bool(hub.calls) is enabled
