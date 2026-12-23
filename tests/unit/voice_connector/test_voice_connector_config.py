"""The voice_connector config block: off by default, only literal true counts."""

from __future__ import annotations

import json

from src.voice_connector.standing.config import VENDORS, parse
from src.webapp_config import PROJECT_ROOT, load_webapp_config, save_webapp_config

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
