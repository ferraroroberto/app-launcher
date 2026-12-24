"""One PR's or issue's proof as values: the stored verdict, the owner's
answers, the report's words and capped screenshots."""

from __future__ import annotations

import base64
import json

from src.board.proof import proof_detail, proof_judge, proof_verdicts

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()
PAGE = ('<!doctype html><html><head><style>p{}</style></head><body><h1>Toast change</h1><section>'
        f'<h2>The toast shows</h2><h3>phone · light</h3><img alt="before" src="data:image/png;base64,{PNG}">'
        f'<img alt="after" src="data:image/png;base64,{PNG}"></section></body></html>')


def _store(tmp_path, issue=5, pr=21):
    root = tmp_path / "demo-app" / ".proof"
    (root / str(pr)).mkdir(parents=True)
    (root / str(pr) / "index.html").write_text(PAGE, encoding="utf-8")
    (root / "index.json").write_text(json.dumps({str(pr): {"issue": issue}}), encoding="utf-8")
    return str(tmp_path)


def test_an_issue_number_finds_its_pr_with_verdict_notes_and_proof(tmp_path):
    projects = _store(tmp_path)
    proof_verdicts.put("demo-app", 21, {"issue": 5, **proof_judge.verdict_from(
        {"criteria": [{"criterion": "Toast shows", "met": False, "note": "absent"}], "doubts": ["Clipped"]})})
    proof_verdicts.accept("demo-app", 21)

    detail = proof_detail.build("demo-app", 5, projects)

    assert detail["pr"] == 21
    assert detail["verdict"]["state"] == "doubt" and len(detail["verdict"]["doubts"]) == 2
    assert detail["verdict"]["criteria"] == [{"criterion": "Toast shows", "met": False, "note": "absent"}]
    assert [n["note"] for n in detail["owner_notes"]] == ["Looks fine"]
    assert detail["proof"]["title"] == "Toast change" and "The toast shows" in detail["proof"]["text"]
    assert "p{}" not in detail["proof"]["text"]
    assert len(detail["proof"]["shots"]) == 1 and "before" in detail["proof"]["note"]


def test_an_old_verdict_leaves_its_criteria_unknown(tmp_path):
    projects = _store(tmp_path)
    proof_verdicts.put("demo-app", 21, {"state": "ok", "issue": 5, "criteria_met": 1, "criteria_total": 1})
    assert proof_detail.build("demo-app", 21, projects)["verdict"]["criteria"] == "unknown"


def test_no_verdict_and_no_proof_are_said(tmp_path):
    (tmp_path / "demo-app").mkdir()
    detail = proof_detail.build("demo-app", 9, str(tmp_path))
    assert detail["verdict"]["state"] == "not judged" and detail["proof"] == {"state": "no proof"}


def test_a_proof_folder_that_cannot_be_read_is_unknown(tmp_path):
    assert proof_detail.build("demo-app", 9, str(tmp_path / "gone"))["proof"]["state"] == "unknown"


def test_screenshots_past_the_cap_are_counted():
    shots = [proof_judge.Shot("after", "phone", "s", PNG) for _ in range(proof_detail.MAX_SHOTS + 3)]
    kept, note = proof_detail.pick_shots(shots)
    assert len(kept) == proof_detail.MAX_SHOTS and note.startswith("3 of 11 screenshots left out")


def test_only_the_owners_answers_are_taken_from_comments():
    notes = proof_detail.comment_notes([
        {"created_at": "1", "body": "<!-- owner-check v1 -->\n**Cleared**\n\n- answer: validated by owner: fine"},
        {"created_at": "2", "body": "**Owner validation found a problem** (2026-10-01)\n\nStill clipped"},
        {"created_at": "3", "body": "An ordinary comment"},
    ])
    assert [n["at"] for n in notes] == ["1", "2"]
    assert notes[0]["note"] == "validated by owner: fine"
