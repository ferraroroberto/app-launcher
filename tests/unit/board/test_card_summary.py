"""A Board card's own summary line, owner need, issue and PR (#2868)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.board.cards import card_summary
from src.board.live.transcript import _ExchangeTail


def _prompt(text: str) -> dict:
    return {"type": "user", "message": {"role": "user", "content": text}}


def _reply(text: str, **extra) -> dict:
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}, **extra}


def _pr(number: int) -> dict:
    return {"type": "pr-link", "prNumber": number,
            "prUrl": f"https://github.com/o/r/pull/{number}"}


def _tail(tmp_path: Path, objects: list) -> _ExchangeTail:
    path = tmp_path / "t.jsonl"
    path.write_text("\n".join(json.dumps(o) for o in objects) + "\n", encoding="utf-8")
    return _ExchangeTail(path)


@pytest.fixture(autouse=True)
def _empty_cache():
    card_summary._CACHE.clear()
    yield
    card_summary._CACHE.clear()


def test_line_is_this_turns_newest_reply_and_pr_is_newest_link():
    objects = [
        _prompt("old"), _reply("Old turn line."), _pr(1),
        _prompt("new"), _reply("## Report\n\n**Stopped:** needs an e2e suite."), _pr(7),
        _reply("sub-agent chatter", isSidechain=True),
    ]
    assert card_summary.scan_tail(objects) == (
        "Stopped: needs an e2e suite.", {"number": 7, "url": "https://github.com/o/r/pull/7"},
    )


def test_a_turn_that_has_written_nothing_has_no_line():
    """Never an earlier turn's line presented as current."""
    line, pr = card_summary.scan_tail([_reply("Finished the last task."), _prompt("next one")])
    assert line is None and pr is None


def test_harness_user_lines_do_not_end_the_turn():
    objects = [_prompt("go"), _reply("Drafting the report, 3 of 5 sections."),
               _prompt("<system-reminder>x</system-reminder>")]
    assert card_summary.scan_tail(objects)[0] == "Drafting the report, 3 of 5 sections."


def test_summary_line_skips_fences_and_caps_length():
    assert card_summary.summary_line("```\ncode\n```\n- first point") == "first point"
    assert card_summary.summary_line("# Only a heading") == "Only a heading"
    long = card_summary.summary_line("word " * 80)
    assert long.endswith("…") and len(long) <= card_summary._LINE_CAP + 1


def test_card_summary_for_a_question_names_it(tmp_path: Path):
    call = {"type": "tool_use", "id": "q1", "name": "AskUserQuestion",
            "input": {"questions": [{"question": "Ship to both repos?"}]}}
    tail = _tail(tmp_path, [_prompt("go"), _reply("Need one decision."),
                            {"type": "assistant", "message": {"content": [call]}}])
    out = card_summary.card_summary("awaiting-decision", "question", tail, "claude")
    assert out == {"kind": "stopped", "text": "Need one decision.",
                   "needs": "An answer: Ship to both repos?", "pr": None}


def test_working_card_needs_nobody_and_unknown_or_unreadable_has_no_line(tmp_path: Path):
    tail = _tail(tmp_path, [_prompt("go"), _reply("Reading the code.")])
    assert card_summary.card_summary("working", None, tail, None)["needs"] is None
    assert card_summary.card_summary("unknown", None, tail, "claude")["text"] is None
    missing = _ExchangeTail(tmp_path / "gone.jsonl")
    assert card_summary.card_summary("idle", None, missing, "claude")["text"] is None


def test_an_unreadable_agent_keeps_todays_row(tmp_path: Path):
    assert card_summary.card_summary("working", None, _tail(tmp_path, []), "codex") is None


def test_doing_phase_rereads_only_after_the_refresh_window(tmp_path: Path):
    tail = _tail(tmp_path, [_prompt("go"), _reply("Step one.")])
    assert card_summary.cached_scan(tail, "doing", now=100.0)[0] == "Step one."
    Path(tail.path).write_text(
        "\n".join(json.dumps(o) for o in [_prompt("go"), _reply("Step two now.")]), encoding="utf-8")
    assert card_summary.cached_scan(_ExchangeTail(tail.path), "doing", now=105.0)[0] == "Step one."
    assert card_summary.cached_scan(_ExchangeTail(tail.path), "doing", now=130.0)[0] == "Step two now."
    # A change of phase never reuses the other phase's line.
    assert card_summary.cached_scan(_ExchangeTail(tail.path), "stopped", now=131.0)[0] == "Step two now."


def test_lane_issues_maps_owner_sessions_and_drops_dead_claims():
    rows = {
        "app#5": {"repo": "app", "number": 5, "owner_session_id": "s1"},
        "app#6": {"repo": "app", "number": 6, "owner_session_id": "s2"},
        "app#7": {"repo": "app", "number": 7},
    }
    assert card_summary.lane_issues(rows, {"app#6": "dead"}) == {"s1": "app#5"}
