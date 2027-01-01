"""The voice_connector config block: off by default, only literal true counts.
Its settings never change what ``tools/list`` tells a vendor, because a client
may ask for permission again when a definition changes."""

from __future__ import annotations

import json
import logging

import anyio
import uvicorn

from app.webapp.voice_connector import server as connector
from src.voice_connector.guard.call_log import CallLog
from src.voice_connector.standing.config import VENDORS, parse
from src.webapp_config import PROJECT_ROOT, load_webapp_config, save_webapp_config
from tests._voice_launcher import FakeLauncher

COMPLETE = {
    "enabled": True,
    "port": 9999,
    "vendors": {"claude": True, "grok": False},
    "access_team_domain": "https://example-team.cloudflareaccess.com/",
    "access_audience": "aud",
    "owner_email": "Owner@Example.test",
}


def test_absent_or_malformed_block_is_off():
    for block in (None, {}, [], "on", {"enabled": "true"}, {"enabled": 1}):
        cfg = parse(block)
        assert cfg.enabled is False and cfg.vendors == frozenset()


def test_complete_block_parses_and_normalises():
    cfg = parse(COMPLETE)
    assert cfg.enabled and cfg.port == 9999
    assert cfg.vendors == frozenset({"claude"})
    assert cfg.issuer == "https://example-team.cloudflareaccess.com"
    assert cfg.certs_url == "https://example-team.cloudflareaccess.com/cdn-cgi/access/certs"
    assert cfg.owner_email == "owner@example.test"
    assert cfg.problems() == []


def test_vendor_flag_must_be_literal_true():
    cfg = parse({**COMPLETE, "vendors": {v: "yes" for v in VENDORS}})
    assert cfg.vendors == frozenset()


def test_incomplete_enabled_block_names_each_gap():
    problems = parse({"enabled": True}).problems()
    assert len(problems) == 5
    assert any("port" in p for p in problems)
    assert any("access_audience" in p for p in problems)


def test_bad_port_reads_as_unset():
    for port in ("9999", True, 0, 70000):
        assert parse({**COMPLETE, "port": port}).port is None


def test_sample_ships_the_block_switched_off():
    sample = json.loads(
        (PROJECT_ROOT / "config" / "webapp_config.sample.json").read_text(encoding="utf-8")
    )
    block = sample["voice_connector"]
    assert block["enabled"] is False
    assert set(block["vendors"]) == set(VENDORS)
    assert not any(block["vendors"].values())
    assert parse(block).port is not None


def test_settings_save_keeps_the_block(tmp_path):
    path = tmp_path / "webapp_config.json"
    path.write_text(json.dumps({"voice_connector": COMPLETE}), encoding="utf-8")
    save_webapp_config(load_webapp_config(path), path)
    assert json.loads(path.read_text(encoding="utf-8"))["voice_connector"] == COMPLETE


def test_reply_timeout_and_retention_default_and_stay_in_bounds():
    cfg = parse(COMPLETE)
    assert (cfg.reply_timeout_s, cfg.log_retention_days) == (40, 30)
    assert parse({**COMPLETE, "reply_timeout_s": 1000, "log_retention_days": 0}).reply_timeout_s == 40
    assert parse({**COMPLETE, "log_retention_days": 0}).log_retention_days == 1
    assert parse({**COMPLETE, "reply_timeout_s": "90"}).reply_timeout_s == 40


def test_intermediate_steps_are_on_unless_switched_off():
    assert parse({}).show_steps is True and parse(COMPLETE).show_steps is True
    assert parse({**COMPLETE, "show_steps": True}).show_steps is True
    assert parse({**COMPLETE, "show_steps": False}).show_steps is False
    # Only the literal false turns them off: a typo keeps the default.
    assert parse({**COMPLETE, "show_steps": "no"}).show_steps is True


def _server(tmp_path, **settings):
    launcher = FakeLauncher()
    return connector.build_vendor_server(
        "claude", CallLog(tmp_path / "calls.log"), settings.pop("version", "aaaaaaa"),
        launcher.get, launcher.post, **settings)


def _definitions(server):
    return {tool.name: tool.model_dump_json(by_alias=True) for tool in anyio.run(server.list_tools)}


def test_tool_list_is_identical_across_settings_and_builds(tmp_path):
    first = _server(tmp_path, reply_timeout_s=40, show_steps=True)
    second = _server(tmp_path, reply_timeout_s=5, show_steps=False, version="bbbbbbb")

    assert "wait_for_reply" in _definitions(first)
    assert _definitions(first) == _definitions(second)
    assert anyio.run(connector.tool_list_hash, first) == anyio.run(connector.tool_list_hash, second)


def test_wait_settings_reach_the_assistant_in_the_instructions(tmp_path):
    on = _server(tmp_path, reply_timeout_s=25, show_steps=True).instructions
    off = _server(tmp_path, reply_timeout_s=25, show_steps=False).instructions

    assert "waits 25 s" in on and "waits 25 s" in off
    assert "steps lists every step" in on and "steps lists every step" not in off


def test_startup_line_carries_the_tool_list_hash(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(connector, "CallLog", lambda **_: CallLog(tmp_path / "calls.log"))
    monkeypatch.setattr(connector, "domain_sources", lambda cfg, call_log: {})
    monkeypatch.setattr("src.build_info.build_identity", lambda: {"git_sha": "c" * 40})
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: None)
    cfg = parse({
        "enabled": True, "port": 1, "vendors": {"claude": True},
        "access_team_domain": "https://example-team.cloudflareaccess.com", "access_audience": "aud",
        "owner_email": "owner@example.test",
    })

    with caplog.at_level(logging.INFO, logger=connector.logger.name):
        assert connector.run_voice_connector(cfg, webapp_port=1) == 0

    expected = anyio.run(connector.tool_list_hash, _server(tmp_path))
    assert f"tools: {expected}" in caplog.text
