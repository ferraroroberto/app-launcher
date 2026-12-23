"""Settings' voice connector switches: what the sheet reads, how one switch
moves, the wait for the listener, and each vendor's URL from the tunnel
config (nothing in the repo names a hostname)."""

from __future__ import annotations

import pytest

from src.voice_connector.guard.call_log import CallLog
from src.voice_connector.standing import supervisor_status, switches

ON = {
    "enabled": True, "port": 9999, "vendors": {"claude": True},
    "access_team_domain": "team.example.test", "access_audience": "aud", "owner_email": "owner@example.test",
}


def test_describe_reads_switches_state_urls_and_calls(tmp_path):
    log = CallLog(tmp_path / "voice-connector.log")
    log.record(vendor="claude", tool="list_sessions", verdict="ok", duration_ms=12)
    state = switches.describe(ON, call_log=log, probe=lambda port: True,
                              host=lambda port: "voice.example.test")
    assert state["enabled"] is True and state["state"] == "on" and state["problems"] == []
    assert state["vendors"][0] == {"id": "claude", "label": "Claude", "on": True,
                                   "url": "https://voice.example.test/claude/mcp"}
    assert [v["on"] for v in state["vendors"]] == [True, False, False, False]
    assert state["calls"][0]["tool"] == "list_sessions" and state["calls_readable"] is True


def test_describe_shows_every_setting_and_no_call_text(tmp_path):
    log = CallLog(tmp_path / "voice-connector.log")
    log.record(vendor="claude", tool="send_message", verdict="delivered", duration_ms=5,
               request={"text": "private words"}, response={"reply": {"text": "private reply"}})
    state = switches.describe({**ON, "reply_timeout_s": 30, "log_retention_days": 7}, call_log=log,
                              probe=lambda port: True, host=lambda port: None)
    assert state["settings"] == {"port": 9999, "access_team_domain": "team.example.test", "access_audience": "aud",
                                 "owner_email": "owner@example.test", "reply_timeout_s": 30, "log_retention_days": 7,
                                 "show_steps": True, "reply_hold_s": 3, "update_gap_s": 20}
    assert state["limits"]["reply_timeout_s"] == {"min": 5, "max": 40}
    assert "private" not in str(state["calls"])


@pytest.mark.parametrize("key, value", [
    ("reply_timeout_s", 4), ("reply_timeout_s", 41), ("reply_timeout_s", "60"), ("reply_timeout_s", True),
    ("log_retention_days", 0), ("port", 80), ("owner_email", "nobody"), ("access_audience", 5),
    ("show_steps", "true"), ("show_steps", 1),
])
def test_an_out_of_bounds_setting_is_refused_not_clamped(key, value):
    with pytest.raises(switches.SwitchError) as caught:
        switches.edited(ON, key, value)
    assert caught.value.status == 422


def test_a_setting_saves_one_key_and_keeps_the_rest():
    saved = []
    out = switches.save_setting(ON, "reply_timeout_s", 30, saved.append)
    assert saved == [{**ON, "reply_timeout_s": 30}] and out["value"] == 30 and out["problems"] == []
    assert switches.edited(ON, "owner_email", "  someone@example.test ")["owner_email"] == "someone@example.test"
    assert switches.edited(ON, "show_steps", True)["show_steps"] is True
    with pytest.raises(switches.SwitchError) as caught:
        switches.edited(ON, "enabled", True)
    assert caught.value.status == 404


def test_describe_off_with_no_tunnel_hostname(tmp_path):
    state = switches.describe({}, call_log=CallLog(tmp_path / "x.log"), probe=lambda port: None,
                              host=lambda port: None)
    assert state["enabled"] is False and state["state"] == "off" and state["calls"] == []
    assert all(v["url"] is None for v in state["vendors"])


def test_an_enabled_but_incomplete_config_names_its_problems(tmp_path):
    state = switches.describe({"enabled": True}, call_log=CallLog(tmp_path / "x.log"),
                              probe=lambda port: None, host=lambda port: None)
    assert state["state"] == "unknown"
    assert "voice_connector.port is not set" in state["problems"]


def test_describe_carries_the_supervisors_last_state(tmp_path):
    status_file = tmp_path / "voice-connector-status.json"
    assert supervisor_status.read(status_file) is None  # nothing written yet
    supervisor_status.write(supervisor_status.EXITED, "voice connector exited on its own", status_file)
    state = switches.describe(ON, call_log=CallLog(tmp_path / "x.log"), probe=lambda port: False,
                              host=lambda port: None, supervisor=lambda: supervisor_status.read(status_file))
    assert state["state"] == "off"
    assert state["supervisor"]["state"] == "exited"
    assert "exited on its own" in state["supervisor"]["detail"]


def test_an_unknown_supervisor_state_is_not_trusted(tmp_path):
    status_file = tmp_path / "voice-connector-status.json"
    status_file.write_text('{"state": "bogus"}', encoding="utf-8")
    assert supervisor_status.read(status_file) is None
    status_file.write_text('{"state": "runn', encoding="utf-8")  # a torn write reads as nothing
    assert supervisor_status.read(status_file) is None


def test_a_switch_moves_one_key_and_keeps_the_rest():
    off = switches.switched(ON, "master", False)
    assert off["enabled"] is False and off["owner_email"] == ON["owner_email"]
    grok = switches.switched(ON, "grok", True)
    assert grok["vendors"] == {"claude": True, "grok": True} and ON["vendors"] == {"claude": True}
    with pytest.raises(switches.SwitchError) as raised:
        switches.switched(ON, "siri", True)
    assert raised.value.status == 404


def test_apply_saves_and_waits_only_for_the_master_switch():
    saved, waited = [], []
    result = switches.apply(ON, "master", False, saved.append, wait=lambda b: waited.append(b) or True)
    assert saved[0]["enabled"] is False and waited and result["confirmed"] is True
    result = switches.apply(ON, "gemini", True, saved.append, wait=lambda b: waited.append(b) or True)
    assert result["confirmed"] is None and len(waited) == 1


def test_confirm_waits_for_the_port_then_gives_up():
    seen = iter([True, True, False])
    clock = {"now": 0.0}

    def sleep(s):
        clock["now"] += s

    assert switches.confirm({**ON, "enabled": False}, probe=lambda p: next(seen), sleep=sleep,
                            clock=lambda: clock["now"]) is True
    assert clock["now"] == 2 * switches.CONFIRM_POLL_SECONDS
    clock["now"] = 0.0
    assert switches.confirm(ON, probe=lambda p: False, sleep=sleep, clock=lambda: clock["now"]) is False
    assert clock["now"] >= switches.CONFIRM_SECONDS


def test_public_host_is_the_ingress_routed_to_the_port(tmp_path):
    cfg = tmp_path / "cloudflared.yml"
    cfg.write_text(
        "ingress:\n"
        "  - hostname: launcher.example.test\n    service: https://localhost:8445\n"
        "  - hostname: voice.example.test\n    service: http://localhost:9999\n"
        "  - service: http_status:404\n",
        encoding="utf-8",
    )
    assert switches.public_host(9999, cfg) == "voice.example.test"
    assert switches.public_host(1234, cfg) is None
    assert switches.public_host(9999, tmp_path / "missing.yml") is None
    assert switches.public_host(None, cfg) is None


def test_a_domain_switch_writes_only_that_domain_and_lists_declared_apps(tmp_path):
    from src.voice_connector.tooling.app_capabilities import Domain
    block = {"enabled": True, "domains": {"tasks": True}}
    patched = switches.switched(block, "domain:home", True)
    assert patched["domains"] == {"tasks": True, "home": True} and block["domains"] == {"tasks": True}
    with pytest.raises(switches.SwitchError):
        switches.switched(block, "domain:Bad Name", True)
    home = Domain(name="home", summary="Home devices.", port=9999, repo="home-app")
    state = switches.describe(patched, call_log=CallLog(tmp_path / "x.log"), probe=lambda port: None,
                              host=lambda port: None, discover=lambda: [home])
    assert state["domains"] == [{"id": "home", "summary": "Home devices.", "app": "home-app", "on": True}]


def test_an_update_switch_writes_only_that_kind_and_every_kind_reads_off_by_default(tmp_path):
    block = {"enabled": True, "notify": {"message": True}}
    patched = switches.switched(block, "notify:turn_ended", True)
    assert patched["notify"] == {"message": True, "turn_ended": True} and block["notify"] == {"message": True}
    with pytest.raises(switches.SwitchError):
        switches.switched(block, "notify:steps", True)
    state = switches.describe({}, call_log=CallLog(tmp_path / "x.log"), probe=lambda port: None,
                              host=lambda port: None, discover=lambda: [])
    assert [(n["id"], n["on"]) for n in state["notify"]] == [("turn_ended", False), ("message", False), ("action", False)]


@pytest.mark.parametrize("address, masked", [
    ("owner@example.test", "o***@example.test"),
    ("", ""),
    ("no-at-sign", "***"),
    ("@example.test", "***"),
])
def test_an_owner_account_is_masked_to_its_first_letter_and_domain(address, masked) -> None:
    assert switches.mask_email(address) == masked


def test_a_secret_is_masked_only_when_set() -> None:
    assert switches.mask_secret("tag") == "***" and switches.mask_secret("") == ""
