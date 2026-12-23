"""Settings > Chief > How the chief works states what the runtime actually does (#2843)."""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

import pytest

from app.webapp import chief_doorbell, chief_explainer, chief_fallback
from app.webapp.routers.board import board_chief
from src.board.live import transcript
from src.chief import fleet_constants
from src.chief import pointer as chief_pointer
from src.webapp_config import WebappConfig


def _fleet(tmp_path: Path, fresh: str = "600", ttl: str = "24 * 3600") -> str:
    lib = tmp_path / "skills" / "_lib" / "chief"
    lib.mkdir(parents=True, exist_ok=True)
    (lib / "compact.py").write_text(f"COMPACT_FRESH_SECONDS = {fresh}\n", encoding="utf-8")
    (lib / "mailbox.py").write_text(f"INBOX_EVENT_TTL_SECONDS = {ttl}\n", encoding="utf-8")
    return str(tmp_path)


def _now(cfg: WebappConfig) -> dict:
    return {row["key"]: row for row in chief_explainer.right_now(cfg)}


def test_right_now_equals_the_settings_the_runtime_reads():
    cfg = WebappConfig(
        chief_worker_cap=4, chief_doorbell=True, chief_fallback_minutes=25,
        chief_auto_drain=False, chief_auto_compact_threshold=45,
        chief_rering_seconds=90, chief_reoffer_minutes=20,
        chief_hold_minutes=12, chief_stall_minutes=50,
    )
    rows = _now(cfg)
    assert {key: row["value"] for key, row in rows.items()} == {
        "chief_worker_cap": cfg.chief_worker_cap,
        "chief_doorbell": chief_doorbell.doorbell_on(cfg),
        "chief_fallback_minutes": chief_fallback.fallback_minutes(cfg),
        "chief_auto_drain": cfg.chief_auto_drain,
        "chief_auto_compact_threshold": cfg.chief_auto_compact_threshold,
        "chief_rering_seconds": chief_doorbell.rering_seconds(cfg),
        "chief_reoffer_minutes": chief_doorbell.claim_stale_ms(cfg) / 60_000,
        "chief_hold_minutes": cfg.chief_hold_minutes,
        "chief_stall_minutes": cfg.chief_stall_minutes,
    }
    assert [row["text"] for row in rows.values()] == [
        "Worker cap 4", "Doorbell on", "Fallback ring after 25 min", "Auto-drain off",
        "Compact at 45%", "Re-ring after 90 s", "Re-offer mail after 20 min",
        "Turn-end hold once per 12 min", "Stall watchdog 50 min",
    ]


def test_zero_reads_as_off_and_links_the_control_that_can_be_focused():
    rows = _now(WebappConfig(chief_fallback_minutes=0, chief_auto_compact_threshold=0))
    assert rows["chief_fallback_minutes"]["text"] == "Fallback ring off"
    assert rows["chief_auto_compact_threshold"]["text"] == "Compact off"
    assert rows["chief_auto_compact_threshold"]["setting"] == "chiefAutoCompactToggle"


def test_every_value_links_a_control_in_the_chief_sheet():
    sheet = (Path(__file__).parents[3] / "app/webapp/static/views/chief-sheet.html").read_text("utf-8")
    for row in chief_explainer.right_now(WebappConfig()):
        assert f'id="{row["setting"]}"' in sheet, row["key"]


def test_an_unreadable_settings_file_reads_unknown_never_a_default():
    cfg = WebappConfig()
    cfg.load_error = "webapp_config.json could not be read: not a JSON object"
    for row in chief_explainer.right_now(cfg):
        assert row["value"] is None, row["key"]
        assert row["text"].endswith(" unknown"), row["text"]


@pytest.mark.parametrize("module, name, value, phrase", [
    (chief_doorbell, "TICK_SECONDS", 7.0, "looks every 7 seconds"),
    (chief_doorbell, "DEBOUNCE_SECONDS", 9.0, "held for 9 seconds"),
    (chief_doorbell, "STALE_WORKING_SECONDS", 1200.0, "nothing for 20 minutes"),
    (chief_fallback, "TICK_SECONDS", 45.0, "fallback check looks every 45 seconds"),
    (board_chief, "CHIEF_STOP_WAIT_S", 11.0, "waits up to 11 seconds"),
    (chief_explainer, "MIN_CHIEF_WORKER_CAP", 1, "(1 to "),
    (chief_explainer, "MAX_CHIEF_WORKER_CAP", 12, " to 12)"),
    (transcript, "STALLED_DISPATCH_AFTER", timedelta(minutes=40), "after 40 minutes shows as stalled"),
    (chief_pointer, "POINTER_STALE_AFTER", timedelta(days=9), "up to 9 days old"),
])
def test_each_rule_number_follows_its_constant(monkeypatch, tmp_path, module, name, value, phrase):
    monkeypatch.setattr(module, name, value)
    assert phrase in " ".join(chief_explainer.fixed_rules(_fleet(tmp_path)))


def test_fleet_config_numbers_follow_its_source(tmp_path):
    rules = " ".join(chief_explainer.fixed_rules(_fleet(tmp_path, fresh="900", ttl="48 * 3600")))
    assert "written in the last 15 minutes" in rules
    assert "Mail older than 2 days is dropped." in rules


@pytest.mark.parametrize("source", [None, "soon", "'600'", "True"])
def test_a_fleet_config_number_that_cannot_be_read_is_unknown(tmp_path, source):
    folder = str(tmp_path) if source is None else _fleet(tmp_path, fresh=source, ttl=source)
    assert fleet_constants.compact_fresh_seconds(folder) is None
    assert fleet_constants.mail_ttl_seconds(folder) is None
    rules = " ".join(chief_explainer.fixed_rules(folder))
    assert "how recently: unknown" in rules
    assert "age limit: unknown" in rules
    assert "24 hours" not in rules


def test_the_doorbell_numbers_as_shipped():
    """A changed doorbell constant fails here, so the words around it get re-read."""
    first, second, third = chief_explainer.fixed_rules("")[:3]
    assert "every 3 seconds" in first and "held for 3 seconds" in first
    assert "nothing for 10 minutes" in second
    assert "every 30 seconds" in third


def test_the_words_carry_no_typed_number():
    """Steps, asks and never are prose; a number there would have no constant behind it."""
    words = [text for step in chief_explainer.STEPS for text in step[1:]]
    for line in [*words, *chief_explainer.ASKS, *chief_explainer.NEVER]:
        assert not re.search(r"\d", line), line
