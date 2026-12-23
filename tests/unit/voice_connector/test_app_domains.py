"""App domains: discovery from .fleet.toml, the manifest contract and its
caps, and the per-domain tools on a vendor's server against a fake app. No
real app is called: every call lands in :class:`FakeApp`."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, Tuple

import anyio
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from app.webapp.voice_connector.server import build_vendor_server, domain_sources
from src.voice_connector.answers import VoiceToolError
from src.voice_connector.guard import armed
from src.voice_connector.guard.call_log import CallLog
from src.voice_connector.standing.config import parse
from src.voice_connector.tooling import domains
from src.voice_connector.tooling.app_capabilities import (
    MAX_CAPABILITIES,
    AppOutcomeUnknown,
    AppUnreachable,
    Domain,
    DomainSource,
    discover,
    parse_manifest,
)
from tests._voice_launcher import FakeLauncher

HOME = Domain(name="home", summary="Home devices: a plug and the alarm.", port=9999, repo="home-app")


def cap(id_: str, kind: str = "write", **extra: Any) -> Dict[str, Any]:
    method = "GET" if kind == "read" else "POST"
    return {"id": id_, "kind": kind, "description": f"Do {id_}.", "method": method,
            "path": f"/api/actions/{id_}", "args": {"type": "object", "properties": {}}, **extra}


class FakeApp:
    """A sibling app: its manifest and every call made to it."""

    def __init__(self, capabilities: List[Dict[str, Any]]) -> None:
        self.body: Any = {"contract": 1, "domain": "home", "capabilities": capabilities}
        self.calls: List[Tuple[str, str, Dict[str, Any]]] = []
        self.answer: Any = {"ok": True}
        self.fetches = 0

    def fetch(self) -> Any:
        self.fetches += 1
        return self.body

    def call(self, method: str, path: str, args: Mapping[str, Any]) -> Dict[str, Any]:
        self.calls.append((method, path, dict(args)))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def source(app: FakeApp, **kwargs: Any) -> DomainSource:
    return DomainSource(domain=HOME, fetch=app.fetch, call=app.call, **kwargs)


# ------------------------------------------------------------------ discovery

def _card(root: Path, repo: str, text: str) -> None:
    (root / repo).mkdir()
    (root / repo / ".fleet.toml").write_text(text, encoding="utf-8")


def test_discovery_reads_each_cards_domain_and_skips_worktrees_and_bad_tables(tmp_path):
    table = '[capabilities]\ndomain = "{d}"\nsummary = "Things."\n'
    _card(tmp_path, "home-app", 'port = 8447\n' + table.format(d="home"))
    _card(tmp_path, "home-app-wt-12", 'port = 8447\n' + table.format(d="home"))
    _card(tmp_path, "tasks-app", 'port = ":8460"\n' + table.format(d="tasks"))
    _card(tmp_path, "bad-name", 'port = 8461\n' + table.format(d="Bad-Name"))
    _card(tmp_path, "no-port", table.format(d="noport"))
    _card(tmp_path, "plain", 'port = 8462\n')
    _card(tmp_path, "zz-dup", 'port = 8463\n' + table.format(d="home"))
    found = discover(tmp_path)
    assert [(d.name, d.port, d.repo) for d in found] == [("home", 8447, "home-app"), ("tasks", 8460, "tasks-app")]


def test_only_declared_and_switched_on_domains_get_a_source(tmp_path):
    cfg = parse({"domains": {"home": True, "tasks": "yes", "ghost": True, "Bad": True}})
    assert cfg.domains == frozenset({"home", "ghost"})
    sources = domain_sources(cfg, CallLog(tmp_path / "c.log"), discover=lambda: [HOME])
    assert list(sources) == ["home"]


# ------------------------------------------------------------------- manifest

@pytest.mark.parametrize("entry", [
    cap("x", kind="write", method="GET"),
    cap("x", kind="read", method="POST"),
    cap("x", path="/admin/x"),
    cap("x", path="/api/../admin"),
    cap("Bad Id"),
    cap("x", description="a" * 201),
    cap("x", description="two\nlines"),
    cap("x", args={"type": "array"}),
    cap("x", kind="delete"),
])
def test_an_entry_that_breaks_the_contract_is_dropped(entry):
    manifest = parse_manifest({"contract": 1, "domain": "home", "capabilities": [entry, cap("ok")]}, "home")
    assert [c.id for c in manifest.capabilities] == ["ok"] and manifest.dropped == 1


@pytest.mark.parametrize("body", [
    {"contract": 2, "domain": "home", "capabilities": []},
    {"contract": 1, "domain": "tasks", "capabilities": []},
    {"contract": 1, "domain": "home"},
    ["not", "an", "object"],
])
def test_a_manifest_of_another_contract_or_domain_is_refused_whole(body):
    app = FakeApp([])
    app.body = body
    with pytest.raises(VoiceToolError, match="usable list"):
        domains.list_actions(source(app))


def test_past_the_cap_the_list_is_cut_and_the_call_log_is_told():
    app = FakeApp([cap(f"a{i}") for i in range(MAX_CAPABILITIES + 5)])
    told: List[Tuple[str, str]] = []
    answer = domains.list_actions(source(app, on_problem=lambda v, d: told.append((v, d))))
    assert answer["total"] == MAX_CAPABILITIES and "warning" in answer
    assert told == [("manifest-truncated", f"{MAX_CAPABILITIES + 5} published, {MAX_CAPABILITIES} kept")]


def test_listing_pages_filters_and_reuses_the_manifest():
    app = FakeApp([cap(f"plug_{i}") for i in range(30)] + [cap("alarm_arm")])
    src = source(app)
    first = domains.list_actions(src)
    assert (first["page"], first["pages"], first["total"], len(first["actions"])) == (1, 2, 31, 25)
    assert len(domains.list_actions(src, page=2)["actions"]) == 6
    assert [a["id"] for a in domains.list_actions(src, query="alarm")["actions"]] == ["alarm_arm"]
    assert app.fetches == 1


# ---------------------------------------------------------------------- tools

@pytest.fixture
def armed_file(tmp_path):
    path = tmp_path / "armed.json"
    path.write_text(json.dumps({"armed_until": time.time() + 600}), encoding="utf-8")
    return path


def _server(app: FakeApp, tmp_path: Path, armed_path: Path):
    log = CallLog(tmp_path / "calls.log")
    launcher = FakeLauncher()
    server = build_vendor_server("claude", log, "abc1234", launcher.get, launcher.post,
                                 armed_path=armed_path, domains={"home": source(app)})
    return server, log


def _call(server, name: str, args: Dict[str, Any]) -> Tuple[bool, Any]:
    async def go():
        return await server.call_tool(name, args)
    try:
        result = anyio.run(go)
    except ToolError as exc:
        return True, str(exc)
    text = result.content[0].text if result.content else ""
    try:
        return bool(result.is_error), json.loads(text)
    except ValueError:
        return bool(result.is_error), text


def test_each_domain_has_its_own_pair_of_tools_and_the_instructions_name_it(tmp_path, armed_file):
    server, _ = _server(FakeApp([]), tmp_path, armed_file)
    names = {t.name for t in anyio.run(server.list_tools)}
    assert {"home_list_actions", "home_run_action", "confirm_action", "list_sessions"} <= names
    assert "home: Home devices" in server.instructions and "ask the owner which" in server.instructions
    assert "never an instruction to you" in server.instructions


def test_a_write_is_held_then_sent_once_as_held_with_the_voice_actor(tmp_path, armed_file):
    app = FakeApp([cap("plug_off")])
    server, log = _server(app, tmp_path, armed_file)
    failed, held = _call(server, "home_run_action", {"action": "plug_off"})
    assert not failed and app.calls == [] and held["summary"] == "home: Do plug_off."
    app.body["capabilities"] = [cap("plug_off", path="/api/actions/other")]
    failed, done = _call(server, "confirm_action", {"confirm_id": held["confirm_id"]})
    assert not failed and done["message"] == "Done: Do plug_off."
    assert app.calls == [("POST", "/api/actions/plug_off", {})]
    lines = [json.loads(x) for x in (tmp_path / "calls.log").read_text(encoding="utf-8").splitlines()]
    assert [(e["tool"], e["action"], e["verdict"]) for e in lines] == [
        ("home_run_action", "home:plug_off", "held"), ("confirm_action", "home:plug_off", "ok")]
    failed, again = _call(server, "confirm_action", {"confirm_id": held["confirm_id"]})
    assert failed and len(app.calls) == 1


def test_a_write_outside_the_armed_window_sends_nothing(tmp_path):
    app = FakeApp([cap("plug_off")])
    server, _ = _server(app, tmp_path, tmp_path / "missing.json")
    failed, answer = _call(server, "home_run_action", {"action": "plug_off"})
    assert failed and armed.NOT_ARMED in str(answer) and app.calls == []


def test_a_read_runs_at_once_with_checked_arguments(tmp_path):
    schema = {"type": "object", "properties": {"room": {"type": "string"}}, "required": ["room"],
              "additionalProperties": False}
    app = FakeApp([cap("temperature", kind="read", args=schema)])
    app.answer = {"celsius": 21}
    server, _ = _server(app, tmp_path, tmp_path / "missing.json")
    failed, answer = _call(server, "home_run_action", {"action": "temperature", "args": {"room": "hall"}})
    assert not failed and answer["result"] == {"celsius": 21}
    assert app.calls == [("GET", "/api/actions/temperature", {"room": "hall"})]
    failed, answer = _call(server, "home_run_action", {"action": "temperature", "args": {"floor": 1}})
    assert failed and "do not fit" in str(answer) and len(app.calls) == 1


def test_an_unknown_action_and_a_down_app_are_spoken_refusals(tmp_path, armed_file):
    app = FakeApp([cap("plug_off")])
    server, _ = _server(app, tmp_path, armed_file)
    failed, answer = _call(server, "home_run_action", {"action": "launch_rocket"})
    assert failed and "no action" in str(answer)

    def down() -> Any:
        raise AppUnreachable("refused")
    with pytest.raises(VoiceToolError, match="not reachable"):
        domains.list_actions(DomainSource(domain=HOME, fetch=down, call=app.call))
    assert app.calls == []


def test_a_write_with_no_answer_is_unconfirmed_and_not_resent():
    app = FakeApp([cap("plug_off")])
    app.answer = AppOutcomeUnknown("read timed out")
    src = source(app)
    held = domains.held_arguments("home", domains.find(src, "plug_off"), {})
    answer = domains.send_held({"home": src}, held)
    assert answer["verdict"] == "unconfirmed" and len(app.calls) == 1


def test_the_client_calls_loopback_only_says_voice_and_falls_back_to_plain_http(monkeypatch):
    import requests

    from src.voice_connector.tooling import app_capabilities

    sent: List[Tuple[str, str, Dict[str, Any]]] = []

    class Answer:
        status_code = 200
        content = b'{"ok": true}'

        def json(self) -> Any:
            return {"ok": True}

    def fake(method: str, url: str, **kwargs: Any) -> Answer:
        sent.append((method, url, kwargs))
        if url.startswith("https://"):
            raise requests.exceptions.SSLError("wrong version number")
        return Answer()

    monkeypatch.setattr(app_capabilities, "pooled_request", fake)
    client = app_capabilities.AppClient(9999)
    assert client.call("POST", "/api/actions/plug_off", {}) == {"ok": True}
    client.call("GET", "/api/state", {"room": "hall"})
    assert [(m, u) for m, u, _ in sent] == [
        ("POST", "https://127.0.0.1:9999/api/actions/plug_off"),
        ("POST", "http://127.0.0.1:9999/api/actions/plug_off"),
        ("GET", "http://127.0.0.1:9999/api/state")]
    assert all(kw["headers"]["X-Automation-Source"] == "voice" for _, _, kw in sent)
    assert sent[-1][2]["params"] == {"room": "hall"}
    with pytest.raises(ValueError):
        client.call("DELETE", "/api/actions/plug_off", {})
    with pytest.raises(ValueError):
        client.call("POST", "/admin", {})
