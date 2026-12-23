"""The voice connector's call log: one line per call with its full exchange,
kept for the retention days."""

from __future__ import annotations

import datetime
import json

from src.voice_connector.guard.call_log import CallLog, summary
from src.voice_connector.tooling.tools import PING_SENTENCE, echo_note_reply, ping_reply


def test_one_line_per_call_with_the_fields(tmp_path):
    log = CallLog(tmp_path / "voice-connector.log")
    log.record(vendor="claude", tool="ping", verdict="ok", duration_ms=1.234)
    log.record(vendor="grok", tool="read_output", verdict="ok", duration_ms=2, text_length=11,
               session="1a2b3c4d")
    lines = [json.loads(line) for line in log.path.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2
    assert set(lines[0]) == {"time", "surface", "start", "end", "vendor", "tool", "action", "verdict",
                             "duration_ms", "text_length", "session", "request", "response"}
    assert lines[0]["session"] == "-"
    assert lines[0]["surface"] == "voice-connector"
    start, end = (datetime.datetime.fromisoformat(lines[1][k]) for k in ("start", "end"))
    assert (end - start) == datetime.timedelta(milliseconds=2)
    assert lines[1]["text_length"] == 11 and lines[1]["vendor"] == "grok"
    assert lines[1]["session"] == "1a2b3c4d"


def test_the_full_prompt_and_reply_are_logged_and_summary_leaves_them_out(tmp_path):
    log = CallLog(tmp_path / "voice-connector.log")
    log.record(vendor="claude", tool="send_message", verdict="delivered", duration_ms=5,
               request={"session": "lane", "text": "ship the fix"},
               response={"delivery": "delivered", "reply": {"text": "Shipped: the fix is merged."}})
    (line,) = log.recent()
    assert line["request"]["text"] == "ship the fix"
    assert line["response"]["reply"]["text"] == "Shipped: the fix is merged."
    assert "request" not in summary(line) and "response" not in summary(line)


def test_prune_drops_only_lines_past_the_retention(tmp_path):
    log = CallLog(tmp_path / "voice-connector.log", retention_days=30)
    now = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.timezone.utc)
    lines = [{"time": (now - datetime.timedelta(days=d)).isoformat(), "tool": f"d{d}"} for d in (40, 31, 29, 1)]
    log.path.write_text("".join(json.dumps(x) + "\n" for x in lines) + "not json\n", encoding="utf-8")
    assert log.prune(now) == 2
    assert [r.get("tool") for r in log.recent()] == ["d1", "d29"]
    assert "not json" in log.path.read_text(encoding="utf-8")


def test_recent_is_newest_first_and_capped(tmp_path):
    log = CallLog(tmp_path / "voice-connector.log")
    assert log.recent() == []
    for n in range(25):
        log.record(vendor="claude", tool=f"t{n}", verdict="ok", duration_ms=1)
    recent = log.recent(20)
    assert len(recent) == 20 and recent[0]["tool"] == "t24" and recent[-1]["tool"] == "t5"


def test_recent_reads_only_the_tail_of_a_long_log(tmp_path):
    log = CallLog(tmp_path / "voice-connector.log")
    with open(log.path, "w", encoding="utf-8") as handle:
        for n in range(2000):
            handle.write(json.dumps({"tool": f"t{n}", "pad": "x" * 60}) + "\n")
    recent = log.recent(3)
    assert [r["tool"] for r in recent] == ["t1999", "t1998", "t1997"]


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
