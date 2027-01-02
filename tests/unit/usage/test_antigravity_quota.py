"""Antigravity's limits row from ``agy usage --output-format json``."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from src.usage import antigravity_quota as agy

# The suite's autouse fixture stubs the module attribute so no test spawns the
# CLI; the real poll function is kept from import time for these tests.
antigravity_quota_line = agy.antigravity_quota_line


def _bucket(window: str, remaining, reset: str) -> dict:
    return {"id": window, "name": window, "window": window,
            "remaining_fraction": remaining, "reset_time": reset}


def _output(gemini=None, other=None, *, status: str = "SUCCESS") -> str:
    groups = [
        {"name": "Gemini Models", "buckets": gemini if gemini is not None else [
            _bucket("weekly", 0.75, "2030-01-08T00:00:00Z"),
            _bucket("5h", 0.5, "2030-01-01T05:00:00Z"),
        ]},
        {"name": "Claude and GPT models", "buckets": other if other is not None else [
            _bucket("weekly", 0.99, "2030-01-09T00:00:00Z"),
            _bucket("5h", 1, "1970-01-01T00:00:00Z"),
        ]},
    ]
    return json.dumps({"status": status, "command": {"name": "usage", "data": {"groups": groups}}})


def test_parse_converts_remaining_to_used_for_the_gemini_headline():
    parsed = agy.parse_agy_usage(_output())
    assert parsed["gemini"]["weekly"] == {
        "used_percentage": 25.0, "resets_at": "2030-01-08T00:00:00Z", "duration_minutes": 10080,
    }
    assert parsed["gemini"]["five_hour"]["used_percentage"] == 50.0
    assert parsed["gemini"]["five_hour"]["duration_minutes"] == 300
    assert parsed["other"]["weekly"]["used_percentage"] == 1.0


def test_an_epoch_reset_time_is_no_reset_time():
    parsed = agy.parse_agy_usage(_output())
    assert parsed["other"]["five_hour"]["used_percentage"] == 0.0
    assert parsed["other"]["five_hour"]["resets_at"] is None


def test_unreadable_output_is_none_never_a_full_or_empty_bar():
    for text in (
        "", "not json", "[]", json.dumps({"status": "ERROR"}),
        json.dumps({"status": "SUCCESS", "command": {"data": {"groups": "x"}}}),
        _output(gemini=[]),
        _output(gemini=[_bucket("weekly", None, "2030-01-08T00:00:00Z")]),
        _output(gemini=[_bucket("weekly", 1.5, "2030-01-08T00:00:00Z")]),
        _output(gemini=[_bucket("weekly", True, "2030-01-08T00:00:00Z")]),
    ):
        assert agy.parse_agy_usage(text) is None, text


def test_one_unreadable_gemini_window_leaves_the_other_measured():
    parsed = agy.parse_agy_usage(_output(gemini=[
        _bucket("weekly", "n/a", "2030-01-08T00:00:00Z"),
        _bucket("5h", 0.9, "2030-01-01T05:00:00Z"),
    ]))
    assert parsed["gemini"]["weekly"] is None
    assert parsed["gemini"]["five_hour"]["used_percentage"] == 10.0


def test_read_line_states():
    line = agy.read_agy_line("agy", runner=lambda _exe: _output())
    assert (line["state"], line["harness"], line["stale"]) == ("available", "antigravity", False)
    assert line["weekly"]["used_percentage"] == 25.0
    assert line["claude_gpt"]["weekly"]["used_percentage"] == 1.0

    gone = agy.read_agy_line(None)
    assert (gone["state"], gone["reason"], gone["weekly"]) == ("unsupported", "agy_not_installed", None)

    broken = agy.read_agy_line("agy", runner=lambda _exe: None)
    assert (broken["state"], broken["five_hour"], broken["weekly"]) == ("unknown", None, None)
    garbled = agy.read_agy_line("agy", runner=lambda _exe: "{}")
    assert garbled["state"] == "unknown"


def test_a_failed_sweep_keeps_a_recent_good_reading_dimmed_then_lets_go():
    good = agy.read_agy_line("agy", runner=lambda _exe: _output())
    kept = agy.read_agy_line(
        "agy", runner=lambda _exe: None, previous=good, previous_age_seconds=60.0)
    assert (kept["state"], kept["stale"], kept["weekly"]) == ("stale", True, good["weekly"])
    old = agy.read_agy_line(
        "agy", runner=lambda _exe: None, previous=good,
        previous_age_seconds=agy.AGY_STALE_AFTER_SECONDS + 1)
    assert (old["state"], old["weekly"]) == ("unknown", None)


def test_the_poll_starts_one_background_sweep_and_never_waits(monkeypatch):
    monkeypatch.setattr(agy, "_cache", {})
    started = []
    first = antigravity_quota_line(now=0.0, start=started.append)
    assert (first["state"], first["reason"]) == ("unknown", "agy_usage_pending")
    assert len(started) == 1
    # A sweep is in flight: another poll must not start a second one.
    antigravity_quota_line(now=1.0, start=started.append)
    assert len(started) == 1


def test_a_landed_sweep_is_served_until_the_ttl(monkeypatch):
    monkeypatch.setattr(agy, "_cache", {})
    monkeypatch.setattr(agy.shutil, "which", lambda *_a, **_k: "agy")
    # The sweep takes the default runner, so feed the CLI's output through read_agy_line.
    real = agy.read_agy_line
    monkeypatch.setattr(agy, "read_agy_line", lambda exe, **kw: real(exe, runner=lambda _e: _output(), **kw))
    antigravity_quota_line(now=0.0, start=lambda fn: fn())
    served = antigravity_quota_line(now=1.0, start=lambda fn: (_ for _ in ()).throw(AssertionError))
    assert served["state"] == "available"
    assert served["weekly"]["used_percentage"] == 25.0
    # Past the TTL a new sweep is started.
    started = []
    antigravity_quota_line(now=agy._cache["at"] + agy.AGY_USAGE_TTL_SECONDS + 1, start=started.append)
    assert len(started) == 1


_NOW = datetime(2030, 1, 5, 12, 0, tzinfo=timezone.utc)
# A window nobody has used resets a full window from now.
_UNUSED_WEEKLY = "2030-01-12T12:00:00Z"
_RUNNING_WEEKLY = "2030-01-08T00:00:00Z"


def _weekly(remaining, reset: str) -> dict:
    parsed = agy.parse_agy_usage(
        _output(gemini=[_bucket("weekly", remaining, reset)]), now=_NOW)
    return parsed["gemini"]["weekly"]


def test_small_real_use_never_rounds_down_to_zero():
    assert _weekly(0.9996995, _RUNNING_WEEKLY)["used_percentage"] == 0.1


def test_a_running_window_that_reports_no_use_is_unknown_with_a_reason():
    window = _weekly(1, _RUNNING_WEEKLY)
    assert window["used_percentage"] is None
    assert window["reason"] == "running_window_reports_no_use"
    # An unused window is a true 0%, not an unknown.
    unused = _weekly(1, _UNUSED_WEEKLY)
    assert unused["used_percentage"] == 0.0
    assert "reason" not in unused
