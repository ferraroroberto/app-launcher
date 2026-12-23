"""Voice connector time (src/usage/voice_time.py) and its sheet route.

Synthetic call log lines in ``tmp_path``; the real call log is never read.
Pinned: a refused request is not use, a line from before ``start``/``end``
existed still counts, calls closer than the idle gap join one stretch, a long
wait counts once, vendors are counted apart and the total is their union,
time splits at local midnight, and the route answers minutes, never text.
"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.webapp.routers.machine import screen_time
from src.usage import export as usage_export
from src.usage import voice_time

DAY = date(2026, 3, 12)


def _local(day: date, hh: int, mm: int, ss: int = 0) -> datetime:
    return datetime.combine(day, time(hh, mm, ss)).astimezone()


def line(day: date, start: tuple, end: tuple, vendor: str = "claude", tool: str = "send_message") -> dict:
    """One call log line as the connector writes it, with text in it."""
    a, b = _local(day, *start), _local(day, *end)
    return {"time": b.isoformat(timespec="seconds"), "surface": "voice-connector",
            "start": a.isoformat(timespec="milliseconds"), "end": b.isoformat(timespec="milliseconds"),
            "vendor": vendor, "tool": tool, "verdict": "ok",
            "duration_ms": (b - a).total_seconds() * 1000,
            "request": {"text": "a private prompt"}, "response": {"reply": "a private reply"}}


def write_log(path: Path, lines: list) -> Path:
    path.write_text("".join(json.dumps(x) + "\n" for x in lines) + "not json\n", encoding="utf-8")
    return path


def test_a_refused_request_is_not_use_and_an_old_line_still_counts() -> None:
    refused = {**line(DAY, (9, 0), (9, 1)), "tool": "-"}
    assert voice_time.parse_call(refused) is None
    legacy = {"time": _local(DAY, 9, 5).isoformat(timespec="seconds"), "vendor": "grok",
              "tool": "status", "duration_ms": 30000}
    call = voice_time.parse_call(legacy)
    assert call is not None and call.vendor == "grok"
    assert call.end - call.start == timedelta(seconds=30)


def test_calls_within_the_idle_gap_join_and_a_long_wait_counts_once(tmp_path: Path) -> None:
    calls = voice_time.read_calls(write_log(tmp_path / "v.log", [
        line(DAY, (10, 0), (10, 4)),            # a four-minute wait for a reply
        line(DAY, (10, 1), (10, 2), tool="status"),  # inside the wait
        line(DAY, (10, 7), (10, 8)),            # 3 min later: same stretch
        line(DAY, (10, 20), (10, 21)),          # 12 min later: a new one
    ]))
    spans = voice_time.stretches(calls)
    assert [(b - a) for a, b in spans] == [timedelta(minutes=8), timedelta(minutes=1)]


def test_vendors_count_apart_the_total_is_their_union_and_midnight_splits() -> None:
    nxt = DAY + timedelta(days=1)
    calls = [voice_time.parse_call(x) for x in (
        line(DAY, (10, 0), (10, 10)),
        line(DAY, (10, 5), (10, 15), vendor="grok"),
        line(DAY, (23, 50), (23, 59, 59), vendor="grok"),
    )]
    calls.append(voice_time.Call(_local(DAY, 23, 59, 59).astimezone(timezone.utc),
                                 _local(nxt, 0, 10).astimezone(timezone.utc), "grok"))
    report = voice_time.voice_time(calls, [DAY, nxt])
    first, second = report["days_series"]
    assert first["minutes"] == 25.0          # 10:00-10:15 once, plus 23:50-24:00
    assert first["by_vendor"] == {"grok": 20.0, "claude": 10.0}
    assert second == {"day": nxt.isoformat(), "minutes": 10.0, "by_vendor": {"grok": 10.0}}
    assert report["total_minutes"] == 35.0
    assert report["by_vendor"] == {"grok": 30.0, "claude": 10.0}


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(screen_time.router)
    return TestClient(app)


def test_the_route_answers_minutes_never_the_text(monkeypatch, tmp_path: Path) -> None:
    today = date.today()
    path = write_log(tmp_path / "v.log", [line(today, (0, 0), (0, 0, 30))])
    monkeypatch.setattr(usage_export, "default_voice_log_path", lambda: path)
    body = _client().get("/api/usage/voice-time?days=7").json()
    assert body["log_exists"] is True and body["days"] == 7
    assert body["total_minutes"] == 0.5 and body["by_vendor"] == {"claude": 0.5}
    assert len(body["days_series"]) == 7 and body["days_series"][-1]["day"] == today.isoformat()
    assert "private" not in json.dumps(body)


def test_the_route_without_a_log_and_with_an_unreadable_one(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(usage_export, "default_voice_log_path", lambda: tmp_path / "absent.log")
    body = _client().get("/api/usage/voice-time?days=1").json()
    assert body["log_exists"] is False and body["total_minutes"] == 0
    monkeypatch.setattr(usage_export, "default_voice_log_path", lambda: tmp_path)  # a folder
    assert _client().get("/api/usage/voice-time?days=1").status_code == 503
