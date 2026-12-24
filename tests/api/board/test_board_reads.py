"""The plain reads behind the voice connector's fleet tools: an issue, a
proof's detail and the design-review findings."""

from __future__ import annotations

import json

import pytest

from src.clients import github as github_client
from src.clients import github_issues
from tests._pc_trust import treat_testclient_as_pc

_ISSUE = {"repository": {"issue": {
    "number": 7, "title": "T", "body": "B", "state": "OPEN", "stateReason": None, "url": "u",
    "labels": {"nodes": [{"name": "bug"}]},
    "comments": {"totalCount": 1, "nodes": [{"author": {"login": "o"}, "createdAt": "c", "body": "hi"}]},
    "parent": None,
    "subIssues": {"totalCount": 1, "nodes": [
        {"number": 8, "title": "Stage", "state": "CLOSED", "repository": {"name": "demo-app"},
         "labels": {"nodes": []}}]},
}}}


@pytest.fixture
def client(webapp_client, monkeypatch):
    treat_testclient_as_pc(monkeypatch)
    return webapp_client[0]


def _gh(monkeypatch, data=None, error=None):
    def run(args, **_kwargs):
        if error:
            raise github_client.GhError(error)
        return json.dumps({"data": data})

    monkeypatch.setattr(github_client, "_run_gh", run)


def test_an_issue_reads_with_its_stages(client, monkeypatch):
    _gh(monkeypatch, _ISSUE)
    body = client.get("/api/board/issues/demo-app/7").json()
    assert body["state"] == "open" and body["labels"] == ["bug"] and body["comments"][0]["body"] == "hi"
    assert body["stages"] == [{"repo": "demo-app", "number": 8, "title": "Stage", "state": "closed", "labels": []}]


def test_an_unread_issue_is_an_error_and_a_missing_one_a_404(client, monkeypatch):
    _gh(monkeypatch, error="down")
    assert client.get("/api/board/issues/demo-app/7").status_code == 502
    _gh(monkeypatch, {"repository": {"issue": None}})
    assert client.get("/api/board/issues/demo-app/7").status_code == 404


def test_a_proof_detail_says_when_the_comments_are_unread(client, monkeypatch):
    _gh(monkeypatch, error="down")
    body = client.get("/api/board/proof/demo-app/9/detail").json()
    assert body["comment_notes"] == "unknown" and body["verdict"]["state"] == "not judged"


def test_design_findings_that_cannot_be_read_are_unavailable(client, monkeypatch):
    def fail(owner, label):
        raise github_client.GhError("down")

    monkeypatch.setattr(github_issues, "open_issues_labelled", fail)
    assert client.get("/api/board/design-review").json()["available"] is False


def test_design_findings_come_per_repo_with_the_latest_note(client, monkeypatch):
    _gh(monkeypatch, {"search": {"issueCount": 1, "nodes": [{
        "number": 3, "url": "u", "repository": {"name": "demo-app"},
        "body": "## Findings\n\n- [ ] **A-01** (P1, app) — Broken — 2 screens, worst x\n",
        "comments": {"nodes": [{"createdAt": "d", "body": "noted"}]},
    }]}})
    repo = client.get("/api/board/design-review").json()["repos"][0]
    assert repo["note"] == "noted" and repo["findings"][0]["rule"] == "A-01"
