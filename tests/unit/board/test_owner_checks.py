"""Owner checks on the Board: the list cache, the marks, the answers and the route.

fleet-config's owner_check CLI is faked at ``owner_checks._run_cli``, so no
test reaches GitHub. The contract under test: a read that did not land is
unknown (never an empty "none"), a failed refresh keeps the older items, and
each answer does exactly its one write.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from src.board import owner_checks

NOW = datetime(2026, 11, 1, 9, 0, tzinfo=timezone.utc)

ITEMS = [
    {"repo": "demo", "number": 7, "ref": "demo#7", "title": "Pair a speaker", "url": "https://x/7",
     "state": "OPEN", "kind": "before-start", "block": True, "reason": "a real device",
     "try": "pair it", "proof": [], "since": "2026-10-30"},
    {"repo": "demo", "number": 9, "ref": "demo#9", "title": "New tab", "url": "https://x/9",
     "state": "CLOSED", "kind": "validate-after", "block": False, "reason": "", "try": "",
     "proof": [], "since": ""},
]


def _fake_cli(responses, calls):
    def run(_fleet, args, _timeout):
        calls.append(list(args))
        reply = responses[args[0]]
        if isinstance(reply, Exception):
            raise reply
        return reply
    return run


@pytest.fixture
def cli(monkeypatch):
    calls: list = []
    responses: dict = {"list": (0, json.dumps({"items": ITEMS, "unknown": []}))}
    monkeypatch.setattr(owner_checks, "_run_cli", _fake_cli(responses, calls))
    return responses, calls


def test_never_fetched_is_unknown_not_none():
    snap = owner_checks.snapshot(now=NOW)
    assert snap["available"] is False
    assert snap["items"] == []


def test_refresh_fills_the_cache_and_a_missing_block_stays_listed(cli):
    snap = owner_checks.refresh("fleet")
    assert snap["available"] is True and snap["error"] is None
    assert [it["ref"] for it in snap["items"]] == ["demo#7", "demo#9"]
    no_block = snap["items"][1]
    assert no_block["block"] is False and no_block["reason"] == ""


def test_the_exact_step_and_the_note_state_travel_with_the_item(cli):
    responses, _ = cli
    step = {"run": [{"where": "terminal", "text": "echo  'a  b'"}, {"where": "screen", "text": ""}, "junk"],
            "expect": "it prints a b", "note": "complete"}
    rows = [dict(ITEMS[0], **step), dict(ITEMS[1], note="unrepairable")]
    responses["list"] = (0, json.dumps({"items": rows, "unknown": []}))
    full, bare = owner_checks.refresh("fleet")["items"]
    # The command's own spacing is kept; a line with nothing to copy is dropped.
    assert full["run"] == [{"where": "terminal", "text": "echo  'a  b'"}]
    assert (full["expect"], full["note"]) == ("it prints a b", "complete")
    assert (bare["run"], bare["expect"], bare["note"]) == ([], "", "unrepairable")
    # A list without a note state reads it off the fields.
    responses["list"] = (0, json.dumps({"items": ITEMS, "unknown": []}))
    assert [it["note"] for it in owner_checks.refresh("fleet")["items"]] == ["no-run", "missing"]


def test_a_failed_refresh_keeps_the_older_items(cli):
    responses, _ = cli
    owner_checks.refresh("fleet")
    responses["list"] = owner_checks.OwnerCheckError("gh down")
    snap = owner_checks.refresh("fleet")
    assert snap["error"] == "gh down"
    assert len(snap["items"]) == 2


def test_an_unreadable_fleet_is_an_error_not_an_empty_list(cli):
    responses, _ = cli
    owner_checks.refresh("fleet")
    responses["list"] = (3, json.dumps({"items": [], "unknown": [{"repo": "*", "reason": "no projects.toml"}]}))
    snap = owner_checks.refresh("fleet")
    assert snap["error"] == "no projects.toml"
    assert len(snap["items"]) == 2


def test_unreadable_repos_ride_along_as_unknown(cli):
    responses, _ = cli
    responses["list"] = (3, json.dumps({"items": ITEMS[:1], "unknown": [{"repo": "other", "reason": "403"}]}))
    snap = owner_checks.refresh("fleet")
    assert snap["unknown"] == [{"repo": "other", "reason": "403"}]
    assert snap["error"] is None


def test_refresh_gate_runs_one_at_a_time_with_a_cooldown(monkeypatch):
    started = []
    monkeypatch.setattr(owner_checks.threading, "Thread", lambda **kw: type(
        "T", (), {"start": lambda self: started.append(kw["args"])})())
    assert owner_checks.start_refresh("fleet", now=100.0) is True
    assert owner_checks.start_refresh("fleet", now=101.0) is False  # in flight
    owner_checks._cache["refreshing"] = False
    assert owner_checks.start_refresh("fleet", now=110.0) is False  # cooldown
    assert owner_checks.start_refresh("fleet", now=100.0 + owner_checks.REFRESH_COOLDOWN_SECONDS) is True
    assert len(started) == 2


@pytest.mark.parametrize("raw, message", [
    ({"ref": "demo", "kind": "validate-after", "answer": "validated"}, "repo"),
    ({"ref": "demo#9", "kind": "nope", "answer": "validated"}, "kind"),
    ({"ref": "demo#7", "kind": "before-start", "answer": "validated"}, "cannot"),
    ({"ref": "demo#7", "kind": "before-start", "answer": "later"}, "cannot"),
    ({"ref": "demo#9", "kind": "validate-after", "answer": "pending"}, "cannot"),
    ({"ref": "demo#9", "kind": "validate-after", "answer": "close"}, "cannot"),
    ({"ref": "demo#9", "kind": "validate-after", "answer": "problem", "text": "  "}, "description"),
])
def test_malformed_answers_are_refused(raw, message):
    with pytest.raises(ValueError, match=message):
        owner_checks.validate_answer(raw)


def test_pending_snoozes_without_touching_github(cli):
    _, calls = cli
    owner_checks.refresh("fleet")
    ans = owner_checks.validate_answer({"ref": "demo#7", "kind": "before-start", "answer": "pending"})
    owner_checks.answer("fleet", ans, comment=lambda *a: pytest.fail("no comment"), now=NOW)
    assert calls == [["list", "--json"]]
    item = owner_checks.snapshot(now=NOW)["items"][0]
    assert item["mark"] == "later"
    # The snooze ends and the item waits again.
    later = NOW + timedelta(hours=owner_checks.SNOOZE_HOURS + 1)
    assert owner_checks.snapshot(now=later)["items"][0]["mark"] is None


@pytest.mark.parametrize("answer, mark", [("pause", "paused"), ("close", "closing")])
def test_pause_and_close_mark_the_item_without_touching_github(cli, answer, mark):
    _, calls = cli
    owner_checks.refresh("fleet")
    ans = owner_checks.validate_answer({"ref": "demo#7", "kind": "before-start", "answer": answer, "text": "why"})
    owner_checks.answer("fleet", ans, comment=lambda *a: pytest.fail("no comment"), now=NOW)
    assert calls == [["list", "--json"]]
    assert owner_checks.snapshot(now=NOW)["items"][0]["mark"] == mark
    # No expiry: the label waits for the chief, so the mark outlives a snooze.
    day_later = NOW + timedelta(hours=owner_checks.SNOOZE_HOURS + 1)
    assert owner_checks.snapshot(now=day_later)["items"][0]["mark"] == mark
    # A month without a result drops it.
    month_later = NOW + timedelta(days=owner_checks.PROBLEM_MARK_DAYS + 1)
    assert owner_checks.snapshot(now=month_later)["items"][0]["mark"] is None


def test_problem_posts_a_comment_and_keeps_the_label(cli):
    _, calls = cli
    owner_checks.refresh("fleet")
    posted = []
    ans = owner_checks.validate_answer(
        {"ref": "demo#9", "kind": "validate-after", "answer": "problem", "text": "the tab\nis blank"})
    owner_checks.answer("fleet", ans, comment=lambda *a: posted.append(a), now=NOW)
    assert posted == [("demo", 9, owner_checks.problem_comment("the tab is blank", "2026-11-01"))]
    assert all(c[0] != "clear" for c in calls)
    item = next(it for it in owner_checks.snapshot(now=NOW)["items"] if it["ref"] == "demo#9")
    assert item["mark"] == "problem"


def test_validated_clears_through_owner_check_and_hides_the_lagging_item(cli):
    responses, calls = cli
    responses["clear"] = (0, "CLEARED=demo#9 removed=needs-validation\n")
    owner_checks.refresh("fleet")
    ans = owner_checks.validate_answer({"ref": "demo#9", "kind": "validate-after", "answer": "validated"})
    owner_checks.answer("fleet", ans, comment=lambda *a: pytest.fail("no comment"), now=NOW)
    assert ["clear", "demo#9", "--answer", "validated by owner"] in calls
    # GitHub's label index lags: the next list still returns it, the Board doesn't.
    owner_checks.refresh("fleet")
    assert [it["ref"] for it in owner_checks.snapshot(now=NOW)["items"]] == ["demo#7"]


def test_a_clear_that_did_not_land_raises(cli):
    responses, _ = cli
    responses["clear"] = (3, "CLEARED=unknown reason=gh: 502\n")
    owner_checks.refresh("fleet")
    ans = owner_checks.validate_answer({"ref": "demo#7", "kind": "before-start", "answer": "done"})
    with pytest.raises(owner_checks.OwnerCheckError, match="did not land"):
        owner_checks.answer("fleet", ans, comment=lambda *a: None, now=NOW)
    assert [it["ref"] for it in owner_checks.snapshot(now=NOW)["items"]] == ["demo#7", "demo#9"]


def test_corrupt_marks_read_as_none(tmp_path):
    path = tmp_path / "marks.json"
    path.write_text("{not json", encoding="utf-8")
    assert owner_checks.read_marks(path) == {}


def test_no_fleet_config_is_its_own_error():
    with pytest.raises(owner_checks.OwnerCheckError, match="not set"):
        owner_checks._cli_argv("")


# ------------------------------------------------------------------ the route

@pytest.fixture
def _bypass_gate(monkeypatch):
    from src import middleware
    monkeypatch.setattr(
        middleware.trust, "LOOPBACK_HOSTS",
        frozenset({"testclient", "127.0.0.1", "::1", "localhost"}),
    )


def _key(n):
    return f"answer-key-{n:04d}"


def _landed(client, app, held):
    """Run the jobs the route held back to the end, then the Board poll's jobs."""
    import asyncio

    from app.webapp.routers import board_owner
    keys, held[:] = list(held), []
    asyncio.run(board_owner._run_jobs(app, keys))
    return {j["key"]: j for j in client.get("/api/board").json()["answer_jobs"]}


def test_answer_routes_are_passkey_gated(webapp_client):
    from src.middleware import _terminal_guard_level
    assert _terminal_guard_level("/api/board/answers") == "passkey"
    assert _terminal_guard_level(f"/api/board/answers/{_key(1)}/retry") == "passkey"
    client, _, _ = webapp_client
    resp = client.post("/api/board/answers", json={"owner": [
        {"key": _key(1), "ref": "demo#7", "kind": "before-start", "answer": "pending"}]})
    assert resp.status_code == 403


def test_answer_route_receives_at_once_and_each_answer_lands_on_its_own(
    webapp_client, _bypass_gate, cli, held_answer_jobs,
):
    responses, _ = cli
    responses["clear"] = (3, "CLEARED=unknown reason=gh: 502\n")
    owner_checks.refresh("fleet")
    client, app, _ = webapp_client
    resp = client.post("/api/board/answers", json={"owner": [
        {"key": _key(9), "ref": "demo#9", "kind": "validate-after", "answer": "validated"},
        {"key": _key(7), "ref": "demo#7", "kind": "before-start", "answer": "pending"},
    ]})
    assert resp.status_code == 200
    assert [(j["label"], j["state"]) for j in resp.json()["jobs"]] == [
        ("demo#9", "received"), ("demo#7", "received")]
    assert held_answer_jobs == [_key(9), _key(7)]
    jobs = _landed(client, app, held_answer_jobs)
    assert jobs[_key(9)]["state"] == "failed" and "502" in jobs[_key(9)]["reason"]
    assert jobs[_key(7)]["state"] == "done"
    assert "payload" not in jobs[_key(7)]
    marks = {it["ref"]: it["mark"] for it in client.get("/api/board").json()["owner_checks"]["items"]}
    assert marks == {"demo#7": "later", "demo#9": None}


def test_a_retry_runs_only_a_failed_answer(webapp_client, _bypass_gate, cli, monkeypatch, held_answer_jobs):
    owner_checks.refresh("fleet")
    posted: list = []
    monkeypatch.setattr(
        "app.webapp.routers.board_owner.github_client.comment_issue",
        lambda owner, repo, number, body: posted.append(body),
    )
    client, app, _ = webapp_client
    problem = {"key": _key(3), "ref": "demo#9", "kind": "validate-after", "answer": "problem", "text": "blank"}
    client.post("/api/board/answers", json={"owner": [problem]})
    assert _landed(client, app, held_answer_jobs)[_key(3)]["state"] == "done"
    # A Retry, or the same Done sent again, of a landed answer posts nothing more.
    assert client.post(f"/api/board/answers/{_key(3)}/retry").json()["job"]["state"] == "done"
    client.post("/api/board/answers", json={"owner": [problem]})
    assert held_answer_jobs == [] and len(posted) == 1
    assert client.post(f"/api/board/answers/{_key(99)}/retry").status_code == 404


def test_a_slow_runner_leaves_no_answer_half_run(
    webapp_client, _bypass_gate, cli, monkeypatch, held_answer_jobs,
):
    import asyncio
    import threading

    from fastapi.testclient import TestClient

    from app.webapp.routers import board_owner

    entered, release = threading.Event(), threading.Event()
    real_apply = board_owner._apply

    def slow_apply(cfg, ans):
        entered.set()
        assert release.wait(10)
        return real_apply(cfg, ans)

    monkeypatch.setattr(board_owner, "_apply", slow_apply)
    monkeypatch.setattr(board_owner, "_TASKS", set())
    owner_checks.refresh("fleet")
    client, app, _ = webapp_client

    async def slow_to_close(scope, receive, send):
        # The request's loop outlives the reply until any task the route started
        # is inside its write, the worst moment for that loop to end.
        await app(scope, receive, send)
        while board_owner._TASKS and not entered.is_set():
            await asyncio.sleep(0.001)

    resp = TestClient(slow_to_close).post("/api/board/answers", json={"owner": [
        {"key": _key(7), "ref": "demo#7", "kind": "before-start", "answer": "pending"}]})
    assert resp.status_code == 200
    release.set()
    assert _landed(client, app, held_answer_jobs)[_key(7)]["state"] == "done"


def test_answer_route_refuses_a_malformed_batch_before_anything_is_stored(webapp_client, _bypass_gate, cli):
    from src.board import answer_jobs
    _, calls = cli
    client, _, _ = webapp_client
    for owner in (
        [{"key": _key(1), "ref": "demo#7", "kind": "before-start", "answer": "pending"},
         {"key": _key(2), "ref": "demo#7", "kind": "before-start", "answer": "validated"}],
        [{"key": "short", "ref": "demo#7", "kind": "before-start", "answer": "pending"}],
        [{"key": _key(1), "ref": "demo#7", "kind": "before-start", "answer": "pending"},
         {"key": _key(1), "ref": "demo#9", "kind": "validate-after", "answer": "validated"}],
    ):
        assert client.post("/api/board/answers", json={"owner": owner}).status_code == 400
    assert client.post("/api/board/answers", json={"owner": []}).status_code == 400
    assert calls == []
    assert not owner_checks.MARKS_FILE.exists()
    assert not answer_jobs.ANSWER_JOBS_FILE.exists()


def test_board_payload_carries_the_owner_section(webapp_client):
    client, _, _ = webapp_client
    section = client.get("/api/board").json()["owner_checks"]
    assert section["available"] is False
    assert section["items"] == []


def test_board_payload_carries_the_fleet_root_only_when_it_is_confirmed(webapp_client, tmp_path):
    client, app, _ = webapp_client
    for configured, expected in ((str(tmp_path), str(tmp_path)), (str(tmp_path / "gone"), None), ("", None)):
        app.state.webapp_config.projects_dir = configured
        assert client.get("/api/board").json()["fleet_root"] == expected, configured


def test_fill_root_node_pin():
    assert "ok" in _run_node_pin("board/fill_root.test.mjs")


def test_needs_count_is_unknown_before_a_list_lands_and_skips_marked_items():
    assert owner_checks.needs_count() is None
    snap = {"available": True, "items": [
        {"ref": "demo#7", "mark": None}, {"ref": "demo#9", "mark": "later"},
        {"ref": "demo#11", "mark": "problem"}, {"ref": "demo#13", "mark": None},
        {"ref": "demo#15", "mark": "paused"}, {"ref": "demo#17", "mark": "closing"},
    ]}
    assert owner_checks.needs_count(snap) == 2
    assert owner_checks.needs_count({"available": True, "items": []}) == 0


def test_sessions_poll_carries_the_owner_check_count(webapp_client, cli):
    client, _, overrides = webapp_client
    overrides["session"].list_sessions.return_value = []
    # No list yet: unknown, never zero.
    assert client.get("/api/claude-code/sessions").json()["owner_checks"] is None
    owner_checks.refresh("fleet")
    body = client.get("/api/claude-code/sessions").json()
    assert body["owner_checks"] == 2
    # A Problem report leaves the count, as it leaves the Board's head line.
    now = datetime.now(timezone.utc)
    owner_checks._write_mark("demo#9", {"mark": "problem", "at": owner_checks._now_iso(now)}, None, now)
    assert client.get("/api/claude-code/sessions").json()["owner_checks"] == 1


def test_validated_with_a_typed_note_keeps_it_in_the_clear(cli):
    responses, calls = cli
    responses["clear"] = (0, "CLEARED=demo#9 removed=needs-validation\n")
    owner_checks.refresh("fleet")
    ans = owner_checks.validate_answer(
        {"ref": "demo#9", "kind": "validate-after", "answer": "validated", "text": "works  fine"})
    owner_checks.answer("fleet", ans, comment=lambda *a: pytest.fail("no comment"), now=NOW)
    assert ["clear", "demo#9", "--answer", "validated by owner: works fine"] in calls


def test_answer_route_logs_each_request_and_each_landing(
    webapp_client, _bypass_gate, cli, caplog, held_answer_jobs,
):
    owner_checks.refresh("fleet")
    client, app, _ = webapp_client
    with caplog.at_level("INFO", logger="app.webapp.routers.board_owner"):
        resp = client.post("/api/board/answers", json={"owner": [
            {"key": _key(7), "ref": "demo#7", "kind": "before-start", "answer": "pending"},
        ]})
        _landed(client, app, held_answer_jobs)
    assert resp.status_code == 200
    assert "Board answers received: 1 owner checks (pending 1), chief message no; 1 new" in caplog.text
    assert "Board answer demo#7 (answer-k): done" in caplog.text


def test_answer_route_refuses_and_logs_a_request_over_its_cap(webapp_client, _bypass_gate, cli, caplog):
    from app.webapp.routers.board_owner import _MAX_ANSWERS
    _, calls = cli
    client, _, _ = webapp_client
    over = [{"key": _key(n), "ref": f"demo#{n}", "kind": "before-start", "answer": "pending"}
            for n in range(_MAX_ANSWERS + 1)]
    with caplog.at_level("WARNING", logger="app.webapp.routers.board_owner"):
        resp = client.post("/api/board/answers", json={"owner": over})
    assert resp.status_code == 400
    assert calls == []
    assert f"{_MAX_ANSWERS + 1} owner answers, the cap is {_MAX_ANSWERS}" in caplog.text



def test_the_sheet_sends_fewer_answers_per_request_than_the_route_accepts():
    import re
    from pathlib import Path

    from app.webapp.routers.board_owner import _MAX_ANSWERS
    src = (Path(__file__).resolve().parents[3] / "app/webapp/static/board/board-answers.js").read_text(encoding="utf-8")
    per = int(re.search(r"ANSWERS_PER_REQUEST = (\d+);", src).group(1))
    assert 0 < per <= _MAX_ANSWERS

# --- files on an owner answer: a count goes to GitHub, never a path -----------

_PATHLIKE = "C:/tmp/demo/shot.png"


@pytest.mark.parametrize("bad", [-1, owner_checks.ATTACHMENTS_MAX + 1, 10**9, "2", 1.5, True, [1]])
def test_a_bad_attachment_count_is_refused(bad):
    with pytest.raises(ValueError, match="attachments"):
        owner_checks.validate_answer(
            {"ref": "demo#9", "kind": "validate-after", "answer": "validated", "attachments": bad})


def test_the_attachment_count_defaults_to_zero_and_every_answer_carries_its_own():
    base = {"ref": "demo#9", "kind": "validate-after"}
    assert owner_checks.validate_answer({**base, "answer": "validated"})["attachments"] == 0
    pending = {"ref": "demo#7", "kind": "before-start", "answer": "pending", "attachments": 3}
    assert owner_checks.validate_answer(pending)["attachments"] == 3


def test_validated_with_files_adds_only_the_fixed_line_to_the_clear(cli):
    responses, calls = cli
    responses["clear"] = (0, "CLEARED=demo#9 removed=needs-validation\n")
    owner_checks.refresh("fleet")
    ans = owner_checks.validate_answer(
        {"ref": "demo#9", "kind": "validate-after", "answer": "validated", "text": "works", "attachments": 2})
    owner_checks.answer("fleet", ans, comment=lambda *a: pytest.fail("no comment"), now=NOW)
    assert ["clear", "demo#9", "--answer", "validated by owner: works (2 attachments kept locally)"] in calls


def test_the_route_writes_a_fixed_line_even_when_the_body_carries_paths(
    webapp_client, _bypass_gate, cli, monkeypatch, held_answer_jobs,
):
    owner_checks.refresh("fleet")
    posted: list = []
    monkeypatch.setattr(
        "app.webapp.routers.board_owner.github_client.comment_issue",
        lambda owner, repo, number, body: posted.append(body),
    )
    client, app, _ = webapp_client
    resp = client.post("/api/board/answers", json={"owner": [{
        "key": _key(9), "ref": "demo#9", "kind": "validate-after", "answer": "problem", "text": "blank tab",
        "attachments": 1, "files": [_PATHLIKE], "paths": [_PATHLIKE], "attached": _PATHLIKE,
    }]})
    assert resp.status_code == 200
    assert _landed(client, app, held_answer_jobs)[_key(9)]["state"] == "done"
    assert len(posted) == 1 and posted[0].endswith("\nblank tab\n\n1 attachment kept locally\n")
    assert "tmp" not in posted[0] and "png" not in posted[0]


def _run_node_pin(script):
    import shutil
    import subprocess
    from pathlib import Path

    from src.subprocess_flags import NO_WINDOW
    if shutil.which("node") is None:
        pytest.skip("Node.js is required")
    root = Path(__file__).resolve().parents[3]
    result = subprocess.run(
        ["node", str(root / "tests" / "js" / script)],
        cwd=root, capture_output=True, text=True, timeout=30, creationflags=NO_WINDOW,
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    return result.stdout


def test_answer_files_node_pin():
    assert "OK" in _run_node_pin("answer_files.test.mjs")


def test_owner_answer_lines_node_pin():
    assert "OK owner answer lines" in _run_node_pin("owner_answer_lines.test.mjs")


def test_owner_checks_newest_first_node_pin():
    assert "ok" in _run_node_pin("owner_checks_order.test.mjs")


def test_answer_text_node_pin():
    assert "OK answer text limit" in _run_node_pin("answer_text_limit.test.mjs")


def test_answer_picks_node_pin():
    assert "OK answer picks" in _run_node_pin("board/answer_picks.test.mjs")


def test_answer_jobs_node_pin():
    assert "OK answer jobs" in _run_node_pin("board/answer_jobs.test.mjs")


def test_a_long_dictated_problem_reaches_github_whole(cli):
    owner_checks.refresh("fleet")
    long = " ".join(f"w{i % 10}{i % 10}{i % 10}" for i in range(1100))[:5000].rstrip()
    posted = []
    ans = owner_checks.validate_answer(
        {"ref": "demo#9", "kind": "validate-after", "answer": "problem", "text": long})
    assert ans["text"] == long
    owner_checks.answer("fleet", ans, comment=lambda *a: posted.append(a), now=NOW)
    assert long in posted[0][2]


def test_an_answer_over_the_limit_is_refused_not_cut():
    ref = {"ref": "demo#9", "kind": "validate-after", "answer": "problem"}
    at_limit = owner_checks.validate_answer({**ref, "text": "x" * owner_checks.ANSWER_TEXT_MAX})
    assert len(at_limit["text"]) == owner_checks.ANSWER_TEXT_MAX
    with pytest.raises(ValueError, match="the limit is"):
        owner_checks.validate_answer({**ref, "text": "x" * (owner_checks.ANSWER_TEXT_MAX + 1)})


def test_the_field_limit_and_the_route_limit_are_one_number():
    import re
    from pathlib import Path
    src = (Path(__file__).resolve().parents[3] / "app" / "webapp" / "static" / "board" / "answer-item.js")
    found = re.search(r"export const ANSWER_TEXT_MAX = (\d+);", src.read_text(encoding="utf-8"))
    assert found and int(found.group(1)) == owner_checks.ANSWER_TEXT_MAX
