"""The voice connector's waiting items against the answer sheet, both fed from
one plan fixture and one owner-check list: everything a sheet block shows is in
the connector's item, and every field the sheet draws reads the same there."""

from __future__ import annotations

import re

from playwright.sync_api import Locator

from src.voice_connector.tooling import sessions
from tests._voice_launcher import FakeLauncher

# A sheet block as plain values: what its nodes show, controls left out.
_READ_BLOCKS = """blocks => blocks.map(b => {
  const text = s => { const n = b.querySelector(s); return n ? n.textContent : null; };
  const all = s => Array.from(b.querySelectorAll(s));
  const ref = b.querySelector('.chief-answer-ref');
  return {
    question: text('.tr-ask-question'), detail: text('.chief-answer-detail'), rec: text('.chief-answer-rec'),
    ref: ref ? ref.textContent : null, url: ref && ref.href ? ref.href : null,
    repo: text('.chief-answer-repo'),
    several: all('.tr-ask-hint').some(n => n.textContent === 'Pick any number'),
    options: all('.tr-ask-opt').map(n => ({text: n.textContent, recommended: n.classList.contains('is-recommended')})),
    lines: all('.owner-answer-line').map(n => n.textContent),
    run: all('.board-owner-run').map(n => [n.querySelector('.md-block-lang').textContent, n.querySelector('code').textContent]),
    links: all('.board-owner-links a').map(n => n.href),
  };
})"""


def _assert_options(shown: list, item: dict) -> None:
    assert len(shown) == len(item["options"])
    for drawn, option in zip(shown, item["options"]):
        assert option["label"] in drawn["text"] and (option["description"] or "") in drawn["text"]
        assert drawn["recommended"] is option.get("recommended", False)
        # Nothing on the row beyond its number, label, mark and description.
        rest = drawn["text"].replace(option["description"] or "", "", 1).replace(option["label"], "", 1)
        assert re.fullmatch(r"\s*\d*\s*(\(Recommended\))?\s*", rest), drawn


def waiting_by_voice(plan: dict, payload: dict) -> dict:
    """What the connector answers for the plan and Board payload the page gets."""
    launcher = FakeLauncher()
    launcher.chief_plan, launcher.owner_items = plan, payload["owner_checks"]["items"]
    return sessions.list_pending_prompts(launcher.get)


def assert_chief_sheet_reads_as_voice(dialog: Locator, heard: dict) -> None:
    shown = dialog.locator(".chief-answer").evaluate_all(_READ_BLOCKS)
    for block, item in zip(shown, heard["chief_questions"], strict=True):
        drawn = [block[k] for k in ("question", "detail", "ref", "url", "repo", "several")]
        assert drawn == [item[k] for k in ("question", "detail", "ref", "url", "repo", "several_may_apply")]
        # The sheet draws the reason only when no option carries the mark.
        assert block["rec"] == (None if item["recommended"] or not item["recommend"]
                                else "Recommended: " + item["recommend"])
        _assert_options(block["options"], item)


def assert_owner_sheet_reads_as_voice(dialog: Locator, heard: dict, group: str) -> None:
    checks = {c["ref"]: c for c in heard["owner_checks"] if c["group"] == group}
    for block in dialog.locator(".owner-answer").evaluate_all(_READ_BLOCKS):
        _assert_owner_block(block, checks.pop(block["ref"]))
    assert not checks


def _assert_owner_block(block: dict, item: dict) -> None:
    assert (block["question"], block["url"]) == (item["title"], item["url"])
    assert block["links"] == [item["url"], *item["proof"]]
    if "note" in item:
        assert block["lines"] == [item["note"]]
    else:
        assert block["lines"] == [
            "Why: " + item["reason"], "Try: " + item["try"],
            *([] if item["run"] else ["No command recorded."]),
            "Expect: " + item["expect"] if item["expect"] else "No expected result recorded.",
        ]
        # The sheet joins consecutive steps of one place into one block.
        steps = [(where, line) for where, text in block["run"] for line in text.split("\n")]
        assert steps == [(s["where"], s["text"]) for s in item["run"] or []]
    _assert_options(block["options"], item)
