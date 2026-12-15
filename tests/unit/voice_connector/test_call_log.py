"""The voice connector's call log: one line per call, never the text."""

from __future__ import annotations

import json

from src.voice_connector.call_log import CallLog
from src.voice_connector.tools import PING_SENTENCE, echo_note_reply, ping_reply


def test_one_line_per_call_with_the_fields(tmp_path):
    log = CallLog(tmp_path / "voice-connector.log")
    log.record(vendor="claude", tool="ping", verdict="ok", duration_ms=1.234)
    log.record(vendor="grok", tool="echo_note", verdict="ok", duration_ms=2, text_length=11)
    lines = [json.loads(line) for line in log.path.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2
    assert set(lines[0]) == {"time", "vendor", "tool", "verdict", "duration_ms", "text_length"}
    assert lines[1]["text_length"] == 11 and lines[1]["vendor"] == "grok"


def test_unwritable_log_does_not_raise(tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    CallLog(blocker / "voice-connector.log").record(
        vendor="claude", tool="ping", verdict="ok", duration_ms=1
    )


def test_replies_are_speakable_and_do_not_repeat_the_note():
    import datetime

    assert ping_reply("abc1234", datetime.datetime(2026, 1, 2, 9, 5)).startswith(PING_SENTENCE)
    assert "09:05" in ping_reply("abc1234", datetime.datetime(2026, 1, 2, 9, 5))
    reply = echo_note_reply("secret plan")
    assert "11 characters" in reply and "secret" not in reply
    assert "1 character." in echo_note_reply("x")
