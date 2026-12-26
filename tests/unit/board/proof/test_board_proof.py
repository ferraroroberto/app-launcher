"""Done lane actions: the per-repo .proof store, the closing-PR link, GET /api/board/proof and the proof judge."""

from __future__ import annotations

import base64
import json
import subprocess
from datetime import date
from pathlib import Path

import pytest

from src.board import view_refresh
from src.board.proof import proof_judge, proof_reports, proof_verdicts
from src.clients import github as github_client
from src.clients import llm
from tests._pc_trust import treat_testclient_as_pc

REPORT = "<!doctype html><html><body><h1>walkthrough</h1></body></html>"


@pytest.fixture
def _bypass_gate(monkeypatch):
    """The test client counts as the PC itself, as the outbox route tests do."""
    treat_testclient_as_pc(monkeypatch)


def _write_proof(projects, repo, pr, body=REPORT):
    """One PR's report and index row, as ``ui_proof build`` writes them."""
    root = projects / repo / ".proof"
    (root / str(pr)).mkdir(parents=True, exist_ok=True)
    (root / str(pr) / "index.html").write_text(body, encoding="utf-8")
    index_path = root / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
    index[str(pr)] = {"title": "t", "branch": "b"}
    index_path.write_text(json.dumps(index), encoding="utf-8")
    return root


@pytest.fixture
def store(tmp_path, webapp_client):
    """The configured projects dir, holding demo-app#21's report in its own .proof."""
    projects = tmp_path / "projects"
    _write_proof(projects, "demo-app", 21)
    _client, app, _overrides = webapp_client
    app.state.webapp_config.projects_dir = str(projects)
    return str(projects)


def _card(number, pr=None, visual_proof=None, repo="demo-app"):
    return {"kind": "issue", "repo": repo, "number": number, "pr": pr, "visual_proof": visual_proof}


def test_a_stored_report_marks_its_issue_available(store):
    (card,) = proof_reports.annotate([_card(5, pr=21)], store)
    assert (card["proof"], card["proof_pr"]) == ("available", 21)
    assert "visual_proof" not in card


def test_a_pr_that_owes_proof_and_has_none_is_missing(store):
    for owed in ("missing", "stale", "failing", "unknown"):
        (card,) = proof_reports.annotate([_card(6, pr=22, visual_proof=owed)], store)
        assert (card["proof"], card["proof_pr"]) == ("missing", 22), owed


def test_an_index_miss_alone_says_nothing_about_a_non_ui_pr(store):
    for pr, line in ((23, None), (23, "fresh"), (23, "n/a"), (None, "missing")):
        (card,) = proof_reports.annotate([_card(7, pr=pr, visual_proof=line)], store)
        assert "proof" not in card, (pr, line)


def test_the_stored_report_wins_over_a_missing_line(store):
    (card,) = proof_reports.annotate([_card(5, pr=21, visual_proof="missing")], store)
    assert card["proof"] == "available"


def test_an_index_row_without_its_file_is_not_available(store):
    (Path(store) / "demo-app" / ".proof" / "21" / "index.html").unlink()
    assert proof_reports.report_path("demo-app", 21, store) is None


def test_no_store_at_all_is_an_empty_index(tmp_path):
    projects = str(tmp_path / "absent")
    assert proof_reports.report_path("demo-app", 21, projects) is None
    assert proof_reports.report_path("demo-app", 21, "") is None
    (card,) = proof_reports.annotate([_card(5, pr=21, visual_proof="missing")], projects)
    assert card["proof"] == "missing"


def test_the_lookup_is_jailed_to_the_repos_proof_folder(store, tmp_path):
    (tmp_path / "secret.html").write_text("x", encoding="utf-8")
    for repo in ("..", "../x", "a/b", "a\b", "", ".", "demo-app/../.."):
        assert proof_reports.report_path(repo, 21, store) is None, repo
    assert proof_reports.report_path("demo-app", True, store) is None
    assert proof_reports.report_path("demo-app", -1, store) is None


def test_a_row_for_another_pr_never_serves_this_ones_page(store):
    root = Path(store) / "demo-app" / ".proof"
    index = json.loads((root / "index.json").read_text(encoding="utf-8"))
    index["30"] = {}
    (root / "index.json").write_text(json.dumps(index), encoding="utf-8")
    assert proof_reports.report_path("demo-app", 30, store) is None   # no 30/index.html


def test_a_page_that_resolves_outside_the_proof_folder_is_refused(store, tmp_path):
    root = Path(store) / "demo-app" / ".proof"
    outside = tmp_path / "elsewhere" / "40"   # named like the PR, so only the jail refuses it
    outside.mkdir(parents=True)
    (outside / "index.html").write_text("secret", encoding="utf-8")
    link = root / "40"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        import _winapi  # a junction needs no privilege; this branch only runs on Windows
        _winapi.CreateJunction(str(outside), str(link))
    index = json.loads((root / "index.json").read_text(encoding="utf-8"))
    index["40"] = {}
    (root / "index.json").write_text(json.dumps(index), encoding="utf-8")
    assert proof_reports.report_path("demo-app", 40, store) is None


def test_an_oversized_report_is_refused(store, monkeypatch):
    monkeypatch.setattr(proof_reports, "MAX_REPORT_BYTES", 5)
    assert proof_reports.report_path("demo-app", 21, store) is None


def test_the_index_is_reread_when_it_changes(store):
    assert proof_reports.report_path("demo-app", 22, store) is None
    _write_proof(Path(store), "demo-app", 22)
    assert proof_reports.report_path("demo-app", 22, store) is not None


def test_each_repo_reads_its_own_store(store):
    _write_proof(Path(store), "other-app", 21, body="<p>other</p>")
    mine = proof_reports.report_path("demo-app", 21, store)
    theirs = proof_reports.report_path("other-app", 21, store)
    assert mine != theirs and theirs.read_text(encoding="utf-8") == "<p>other</p>"


# --- the closing-PR link -----------------------------------------------------

def _pr(number, body, repo="demo-app"):
    return {"repository": {"nameWithOwner": f"o/{repo}"}, "number": number, "body": body,
            "url": f"https://github.com/o/{repo}/pull/{number}"}


def _issue(number, repo="demo-app"):
    return {"repository": {"nameWithOwner": f"o/{repo}"}, "number": number, "title": "t",
            "url": "u", "updatedAt": "2026-07-01T10:00:00Z", "closedAt": "2026-07-01T09:00:00Z",
            "labels": []}


def _gh_answering(monkeypatch, *, issues, prs):
    seen = []

    def fake_run(argv, **kwargs):
        seen.append(argv)
        rows = prs if "prs" in argv[:3] else issues
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(rows), stderr="")

    monkeypatch.setattr(github_client.subprocess, "run", fake_run)
    return seen


def test_closing_keywords_link_an_issue_to_its_pr(monkeypatch):
    _gh_answering(monkeypatch, issues=[], prs=[
        _pr(21, "Summary\n\nCloses #5\nVISUAL_PROOF=fresh"),
        _pr(22, "Fixes #6 and resolved #7. VISUAL_PROOF=missing (layout_lint not vendored)"),
        _pr(23, "Part of #8, progresses #9"),
        _pr(24, "closes #5"),
        _pr(25, "Closes #5", repo="other-app"),
    ])
    got = github_client.search_merged_on("o", date(2026, 7, 1))
    pull = "https://github.com/o/{}/pull/{}".format
    assert got[("demo-app", 5)] == {"pr": 24, "pr_url": pull("demo-app", 24), "visual_proof": None}  # the later PR wins
    assert got[("demo-app", 6)] == {"pr": 22, "pr_url": pull("demo-app", 22), "visual_proof": "missing"}
    assert got[("demo-app", 7)] == {"pr": 22, "pr_url": pull("demo-app", 22), "visual_proof": "missing"}
    assert got[("other-app", 5)] == {"pr": 25, "pr_url": pull("other-app", 25), "visual_proof": None}
    assert ("demo-app", 8) not in got and ("demo-app", 9) not in got


def test_search_done_on_carries_each_issues_pr(monkeypatch):
    seen = _gh_answering(monkeypatch, issues=[_issue(5), _issue(6)],
                         prs=[_pr(21, "Closes #5\nVISUAL_PROOF=missing")])
    done = github_client.search_done_on("o", date(2026, 7, 1))
    by_number = {c["number"]: c for c in done}
    assert (by_number[5]["pr"], by_number[5]["visual_proof"]) == (21, "missing")
    assert by_number[5]["pr_url"] == "https://github.com/o/demo-app/pull/21"
    assert (by_number[6]["pr"], by_number[6]["visual_proof"], by_number[6]["pr_url"]) == (None, None, "")
    assert len(seen) == 3          # an issues search, a PR search, one batched lookup for the unpaired


def test_a_failed_pr_search_keeps_done_and_claims_no_proof_state(monkeypatch):
    def fake_run(argv, **kwargs):
        if "prs" in argv[:3]:
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="rate limited")
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps([_issue(5)]), stderr="")

    monkeypatch.setattr(github_client.subprocess, "run", fake_run)
    (card,) = github_client.search_done_on("o", date(2026, 7, 1))
    assert (card["number"], card["pr"], card["visual_proof"]) == (5, None, None)


# --- the routes --------------------------------------------------------------

def test_the_report_is_served_with_a_scriptless_policy(webapp_client, _bypass_gate, store):
    client, _app, _overrides = webapp_client
    res = client.get("/api/board/proof/demo-app/21")
    assert res.status_code == 200 and res.text == REPORT
    assert res.headers["content-type"].startswith("text/html")
    assert res.headers["cache-control"] == "no-store"
    assert res.headers["x-content-type-options"] == "nosniff"
    csp = res.headers["content-security-policy"]
    assert csp.startswith("sandbox;") and "default-src 'none'" in csp


def test_a_missing_report_is_a_404(webapp_client, _bypass_gate, store):
    client, _app, _overrides = webapp_client
    assert client.get("/api/board/proof/demo-app/99").status_code == 404
    assert client.get("/api/board/proof/..%2F/21").status_code == 404
    assert client.get("/api/board/proof/demo-app/notanumber").status_code == 422


def test_off_the_tailnet_the_report_is_not_reachable(webapp_client, store):
    client, _app, _overrides = webapp_client
    assert client.get("/api/board/proof/demo-app/21").status_code == 403


def test_the_report_route_is_a_passkey_route():
    from src import middleware
    assert middleware._terminal_guard_level("/api/board/proof/demo-app/21") == "passkey"


def test_api_done_annotates_the_days_cards(webapp_client, store, monkeypatch):
    client, _app, _overrides = webapp_client
    _gh_answering(monkeypatch, issues=[_issue(5), _issue(6), _issue(7)], prs=[
        _pr(21, "Closes #5"), _pr(22, "Closes #6\nVISUAL_PROOF=missing"), _pr(23, "Closes #7")])
    items = client.get("/api/board/done?days_back=2").json()["items"]
    assert {i["number"]: i.get("proof") for i in items} == {5: "available", 6: "missing", 7: None}
    assert {i["number"]: i.get("proof_pr") for i in items}[5] == 21


# --- Part-of, earlier-day merges and not-planned closes ------------------------

def _timeline(*prs, reason="COMPLETED"):
    nodes = [{"source": {"number": n, "url": f"https://github.com/o/{repo}/pull/{n}", "merged": merged,
                         "mergedAt": at, "body": body, "repository": {"name": repo}}}
             for n, repo, merged, at, body in prs]
    return {"stateReason": reason, "timelineItems": {"nodes": nodes}}


def _gh_with_lookup(monkeypatch, *, issues, graphql):
    seen = []

    def fake_run(argv, **kwargs):
        seen.append(argv)
        if argv[:2] == ["gh", "api"]:
            if graphql is None:
                return subprocess.CompletedProcess(argv, 1, stdout="", stderr="boom")
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"data": graphql}), stderr="")
        rows = [] if "prs" in argv[:3] else issues
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(rows), stderr="")

    monkeypatch.setattr(github_client.subprocess, "run", fake_run)
    return seen


def test_part_of_and_earlier_merges_link_and_not_planned_is_marked(monkeypatch):
    seen = _gh_with_lookup(monkeypatch, issues=[_issue(5), _issue(6), _issue(7), _issue(8)], graphql={
        "i0": {"issue": _timeline((50, "demo-app", True, "2026-06-01T00:00:00Z", "Part of #5"))},
        "i1": {"issue": _timeline(
            (60, "demo-app", True, "2026-05-01T00:00:00Z", "Progresses #6"),
            (61, "demo-app", True, "2026-06-01T00:00:00Z", "Closes #6"),
            (62, "demo-app", False, "2026-07-01T00:00:00Z", "Part of #6"),      # unmerged
            (63, "other", True, "2026-07-02T00:00:00Z", "Part of #6"),          # another repo
            (64, "demo-app", True, "2026-07-03T00:00:00Z", "mentions #6 only"))},  # no reference
        "i2": {"issue": _timeline(reason="NOT_PLANNED")},
        "i3": {"issue": _timeline()},
    })
    by = {c["number"]: c for c in github_client.search_done_on("o", date(2026, 7, 1))}
    assert (by[5]["pr"], by[5]["pr_url"]) == (50, "https://github.com/o/demo-app/pull/50")
    assert by[6]["pr"] == 61                                  # latest merged, real reference, same repo
    assert (by[7]["pr"], by[7]["not_planned"]) == (None, True)
    assert (by[8]["pr"], by[8]["not_planned"]) == (None, False)
    assert sum(a[:2] == ["gh", "api"] for a in seen) == 1     # one call for the page, not per card


def test_same_day_closer_is_unchanged_and_skips_the_lookup(monkeypatch):
    seen = _gh_answering(monkeypatch, issues=[_issue(5)], prs=[_pr(21, "Closes #5")])
    (card,) = github_client.search_done_on("o", date(2026, 7, 1))
    assert (card["pr"], card["not_planned"]) == (21, False)
    assert not any(a[:2] == ["gh", "api"] for a in seen)


def test_a_failed_lookup_leaves_the_pr_slot_empty(monkeypatch):
    _gh_with_lookup(monkeypatch, issues=[_issue(5)], graphql=None)
    (card,) = github_client.search_done_on("o", date(2026, 7, 1))
    assert (card["pr"], card["pr_url"], card["not_planned"]) == (None, "", False)


# --- The proof judge and its verdicts -----------------------------------------

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()
JUDGED_ISSUE = "## What\n\n- [ ] not a criterion\n\n## Acceptance criteria\n\n- [ ] Toast shows\n- [x] Row has a button\n"


def _page(legs=("phone · light", "desktop · dark")):
    """A report shaped like fleet-config's ui_proof page: one criterion section, before/after per leg."""
    pairs = "".join(
        f'<h3>{leg}</h3><div class="pair"><figure><img alt="before" src="data:image/png;base64,{PNG}">'
        f'</figure><figure><img alt="after" src="data:image/png;base64,{PNG}"></figure></div>'
        for leg in legs)
    return (f"<!doctype html><html><body><main><h1>Toast change</h1><p class=\"ok\">Layout lint: clean</p>"
            f"<section><h2>The toast shows</h2>{pairs}</section></main></body></html>")


@pytest.fixture
def judged_store(store, monkeypatch):
    """demo-app#21 holds a two-leg report; gh answers the PR and the issue."""
    _write_proof(Path(store), "demo-app", 21, _page())
    monkeypatch.setattr(github_client, "pr_facts", lambda owner, repo, pr: {
        "additions": 188, "deletions": 4, "body": "x\n`GATE-RESULT: PASS`\nCloses #5"})
    monkeypatch.setattr(github_client, "issue_body", lambda owner, repo, n: JUDGED_ISSUE)
    return store


def _ask(reply):
    calls = []

    def ask(*args, **kwargs):
        calls.append((args, kwargs))
        if isinstance(reply, Exception):
            raise reply
        return reply
    return ask, calls


def _judge(store, ask):
    return proof_judge.judge("me", store, "http://hub", "demo-app", 5, 21, ask=ask)


def test_a_hub_without_the_image_model_leaves_the_card_not_judged(judged_store):
    ask, _ = _ask(llm.LlmSkipped("the hub serves no model for it"))
    out = _judge(judged_store, ask)
    assert out["state"] != "ok"
    assert "no model for it" in out["reason"]


def test_the_report_parser_reads_screenshots_and_their_legs():
    report = proof_judge.parse_report(_page())
    assert report.title == "Toast change"
    assert [(s.phase, s.leg) for s in report.shots] == [
        ("before", "phone light"), ("after", "phone light"),
        ("before", "desktop dark"), ("after", "desktop dark")]
    assert {s.section for s in report.shots} == {"The toast shows"}
    assert proof_judge.matrix(report.shots) == "phone and desktop, light and dark"


def test_criteria_come_from_the_acceptance_checklist_and_gate_from_the_pr_body():
    assert proof_judge.acceptance_criteria(JUDGED_ISSUE) == ["Toast shows", "Row has a button"]
    assert proof_judge.acceptance_criteria("- [ ] only one") == ["only one"]
    assert proof_judge.gate_result("GATE-RESULT: fail") == "FAIL"
    assert proof_judge.gate_result("no line") is None


def test_a_clean_reply_is_ok_with_the_facts_read(judged_store):
    ask, calls = _ask('```json\n{"criteria": [{"criterion": "Toast shows", "met": true},'
                      ' {"criterion": "docs", "met": null}], "doubts": [], "summary": "Matches."}\n```')
    verdict = _judge(judged_store, ask)
    assert verdict["state"] == "ok"
    assert (verdict["criteria_met"], verdict["criteria_total"], verdict["summary"]) == (1, 1, "Matches.")
    assert (verdict["shots"], verdict["gate"], verdict["additions"], verdict["deletions"]) == (4, "PASS", 188, 4)
    (args, kwargs), = calls
    # Only the after screenshots go to the model, through the image-capable route.
    assert args[1] == proof_judge.JUDGE_MODEL and args[4] == [PNG, PNG]
    assert "- Toast shows" in args[3] and "not a criterion" not in args[3]


def test_a_doubt_or_an_unmet_criterion_is_a_doubt(judged_store):
    ask, _ = _ask('{"criteria": [{"criterion": "Toast shows", "met": false, "note": "absent"}],'
                  ' "doubts": ["Faint fragment on the phone shot"], "summary": "s"}')
    verdict = _judge(judged_store, ask)
    assert verdict["state"] == "doubt"
    assert verdict["doubts"] == ["Faint fragment on the phone shot", "Not met: Toast shows (absent)"]


@pytest.mark.parametrize("reply, reason", [
    (llm.LlmError("local-llm-hub unreachable", status=503), "the model hub did not answer (unreachable)"),
    ("I think it looks great!", "the model's reply was not a verdict"),
])
def test_a_judge_that_cannot_judge_is_not_judged(judged_store, reply, reason):
    verdict = _judge(judged_store, _ask(reply)[0])
    assert verdict["state"] == "not_judged" and verdict["reason"].startswith(reason)
    assert verdict["shots"] == 4


def test_no_report_no_screenshots_or_no_github_is_not_judged(judged_store, monkeypatch):
    ask, calls = _ask("{}")
    assert proof_judge.judge("me", judged_store, "h", "demo-app", 5, 99, ask=ask)["reason"] == (
        "the proof report could not be found")
    _write_proof(Path(judged_store), "demo-app", 21, "<html><h1>no shots</h1></html>")
    assert _judge(judged_store, ask)["reason"] == "the proof report holds no after screenshots"

    def gh_down(*_a):
        raise github_client.GhError("offline")
    monkeypatch.setattr(github_client, "issue_body", gh_down)
    assert _judge(judged_store, ask)["reason"].startswith("GitHub could not be read")
    assert calls == []


@pytest.fixture
def inline_worker(monkeypatch):
    """The judge's worker runs each pass in the calling thread."""
    monkeypatch.setattr(proof_judge, "_worker", proof_judge._Worker(spawn=lambda target: target()))


def test_judging_writes_nothing_under_the_proof_folder(judged_store, inline_worker, monkeypatch):
    monkeypatch.setattr(llm, "ask_with_images", _ask('{"criteria": [], "doubts": ["d"]}')[0])
    folder = Path(judged_store) / "demo-app" / ".proof"
    before = {p: p.stat().st_mtime_ns for p in folder.rglob("*")}
    proof_judge.start(_cfg(judged_store), [_card(5, pr=21)])
    assert proof_verdicts.get("demo-app", 21)["state"] == "doubt"
    assert {p: p.stat().st_mtime_ns for p in folder.rglob("*")} == before


def _cfg(projects):
    return type("Cfg", (), {"projects_dir": projects, "github_owner": "me", "llm_hub_url": "http://hub"})()


def test_start_judges_each_stored_proof_once(judged_store, inline_worker, monkeypatch):
    ask, calls = _ask('{"criteria": [], "doubts": [], "summary": "fine"}')
    monkeypatch.setattr(llm, "ask_with_images", ask)
    cards = [_card(5, pr=21), _card(6, pr=22), _card(7)]
    proof_judge.start(_cfg(judged_store), cards)
    assert proof_verdicts.get("demo-app", 21)["state"] == "ok"
    assert proof_verdicts.get("demo-app", 22) is None
    proof_judge.start(_cfg(judged_store), cards)
    assert len(calls) == 1


def test_cards_handed_in_while_the_worker_runs_wait_for_its_next_pass():
    spawned, passes = [], []
    worker = proof_judge._Worker(spawn=spawned.append)
    assert worker.submit([_card(5, pr=21)], passes.append) is True
    assert worker.submit([_card(5, pr=21), _card(6, pr=22)], passes.append) is False
    spawned[0]()
    assert [[c["pr"] for c in batch] for batch in passes] == [[21, 22]]


def test_a_not_judged_verdict_is_retried_after_an_hour_at_most_three_times():
    row = {"state": "not_judged", "attempts": 1, "judged_ts": 1000.0}
    assert not proof_verdicts.is_due(row, now=1000.0 + proof_verdicts.RETRY_AFTER_S - 1)
    assert proof_verdicts.is_due(row, now=1000.0 + proof_verdicts.RETRY_AFTER_S)
    assert not proof_verdicts.is_due({**row, "attempts": 3}, now=1e12)
    assert not proof_verdicts.is_due({"state": "ok"}) and proof_verdicts.is_due(None)


def test_the_refresh_starts_the_judge_with_todays_done(monkeypatch):
    seen = []
    monkeypatch.setattr(view_refresh, "start_side_sweeps", lambda cfg: None)
    monkeypatch.setattr(view_refresh, "_wait_for_side_sweeps", lambda: None)
    monkeypatch.setattr(github_client, "refresh", lambda owner: {"done": [_card(5, pr=21)]})
    monkeypatch.setattr(proof_judge, "start", lambda cfg, cards: seen.append(cards))
    view_refresh.refresh_all(_cfg("p"))
    assert seen == [[_card(5, pr=21)]]


def test_the_board_poll_shows_verdicts_and_never_starts_a_judge(webapp_client, store, monkeypatch):
    client, _app, _overrides = webapp_client
    proof_verdicts.put("demo-app", 21, {"state": "doubt", "doubts": ["d"], "shots": 8})
    started = []
    monkeypatch.setattr(proof_judge, "start", lambda *a: started.append(a))
    monkeypatch.setitem(github_client._cache, "done", [{**_card(5, pr=21), "title": "t", "url": "u"}])
    done = client.get("/api/board").json()["columns"]["done"]
    assert done[0]["verdict"] == {"state": "doubt", "doubts": ["d"], "shots": 8}
    assert started == []


def test_looks_fine_is_remembered_and_only_on_a_doubt(webapp_client, _bypass_gate, store):
    client, _app, _overrides = webapp_client
    assert client.post("/api/board/proof/demo-app/21/accept").status_code == 404
    proof_verdicts.put("demo-app", 21, {"state": "doubt", "doubts": ["d"]})
    res = client.post("/api/board/proof/demo-app/21/accept")
    assert res.status_code == 200 and res.json()["verdict"]["accepted_at"]
    assert proof_verdicts.get("demo-app", 21)["accepted_at"] == res.json()["verdict"]["accepted_at"]
    proof_verdicts.put("demo-app", 22, {"state": "ok"})
    assert client.post("/api/board/proof/demo-app/22/accept").status_code == 404


@pytest.mark.parametrize("record, state, merge_record", [
    (None, "doubt", None),                                     # no lane judged it
    (["doubt"], "doubt", None),                                # still inside the cap
    (["doubt", "not_judged", "doubt", "doubt"], "doubt-unresolved", None),
    (["doubt", "doubt", "doubt", "disputed"], "doubt", None),  # the lane's evidence
    ("{", "doubt", "unknown"),
])
def test_a_doubt_the_lane_merged_over_is_shown_as_unresolved(store, record, state, merge_record):
    if record is not None:
        text = record if isinstance(record, str) else json.dumps({"rounds": [{"state": s} for s in record]})
        (Path(store) / "demo-app" / ".proof" / "21" / "judge.json").write_text(text, encoding="utf-8")
    proof_verdicts.put("demo-app", 21, {"state": "doubt", "doubts": ["d"]})
    (card,) = proof_judge.annotate([_card(5, pr=21)], store)
    assert (card["verdict"]["state"], card["verdict"].get("merge_record")) == (state, merge_record)
    assert proof_verdicts.get("demo-app", 21)["state"] == "doubt"    # so Looks fine still answers it


def test_looks_fine_is_a_passkey_route():
    from src import middleware
    assert middleware._terminal_guard_level("/api/board/proof/demo-app/21/accept") == "passkey"


@pytest.mark.parametrize("reply, state, field", [
    ('{"criteria": [], "doubts": [], "summary": "fine"}', "ok", None),
    ('{"criteria": [], "doubts": ["Clipped label on the phone shot"]}', "doubt", "doubts"),
    ("not json", "not_judged", "reason"),
])
def test_the_judge_route_judges_before_merge_and_stores_it(
        webapp_client, _bypass_gate, judged_store, monkeypatch, reply, state, field):
    client, _app, _overrides = webapp_client
    monkeypatch.setattr(llm, "ask_with_images", _ask(reply)[0])
    res = client.post("/api/board/proof/demo-app/21/judge", json={"issue": 5})
    assert res.status_code == 200 and res.json()["state"] == state
    if field:
        assert res.json()["verdict"][field]
    assert proof_verdicts.get("demo-app", 21)["state"] == state


def test_a_verdict_judged_before_merge_is_not_judged_again_on_done(
        webapp_client, _bypass_gate, judged_store, inline_worker, monkeypatch):
    client, _app, _overrides = webapp_client
    ask, calls = _ask('{"criteria": [], "doubts": ["d"]}')
    monkeypatch.setattr(llm, "ask_with_images", ask)
    assert client.post("/api/board/proof/demo-app/21/judge", json={"issue": 5}).json()["state"] == "doubt"
    proof_judge.start(_cfg(judged_store), [_card(5, pr=21)])
    assert len(calls) == 1


def test_the_judge_route_is_loopback_only_and_wants_an_issue(webapp_client, _bypass_gate, store):
    client, _app, _overrides = webapp_client
    assert client.post("/api/board/proof/demo-app/21/judge", json={}).status_code == 400
    assert client.post("/api/board/proof/demo-app/21/judge",
                       headers={"X-Forwarded-For": "203.0.113.9"}, json={"issue": 5}).status_code == 403


def test_a_refused_read_of_the_verdicts_is_not_remembered(tmp_path, monkeypatch):
    """A read refused once must not blank every verdict until the next one is written."""
    path = tmp_path / "verdicts.json"
    path.write_text(json.dumps({"demo-app#21": {"state": "ok"}}), encoding="utf-8")
    real = proof_verdicts.read_json_or
    monkeypatch.setattr(proof_verdicts, "read_json_or", lambda _path, default, *_a, **_k: default)
    assert proof_verdicts.read_all(path) == {}
    monkeypatch.setattr(proof_verdicts, "read_json_or", real)
    assert proof_verdicts.read_all(path) == {"demo-app#21": {"state": "ok"}}
