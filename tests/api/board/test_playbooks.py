"""Board playbooks over HTTP: save a lane's brief, list, rename, delete, pre-fill a start."""

from __future__ import annotations

import pytest

from tests.api.board.test_drawer_issue_start import TestIssueStart


@pytest.fixture(autouse=True)
def _briefs_dir(tmp_path, monkeypatch):
    from src.chief.lanes import dispatch_brief
    d = tmp_path / "briefs"
    monkeypatch.setattr(dispatch_brief, "BRIEFS_DIR", d)
    return d


class TestPlaybookRoutes:
    _spawn = TestIssueStart._spawn

    def _start(self, client, overrides, **extra):
        (overrides["tmp_projects_dir"] / "myrepo").mkdir(exist_ok=True)
        return client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 42, "mode": "start", **extra},
        )

    def _save(self, client, name="Docs sweep"):
        return client.post(
            "/api/board/playbooks/save", json={"repo": "myrepo", "number": 42, "name": name})

    def test_a_started_lane_brief_can_be_saved_listed_renamed_and_deleted(
        self, webapp_client, _bypass_gate, _spawn
    ):
        client, _, overrides = webapp_client
        assert self._start(client, overrides, brief="scope: docs only").status_code == 200
        listing = client.get("/api/board/playbooks").json()
        assert listing == {"playbooks": [], "lane_briefs": ["myrepo#42"]}

        saved = self._save(client)
        assert saved.status_code == 200
        pid = saved.json()["id"]
        assert saved.json()["source"] == "myrepo#42"
        assert client.get("/api/board/playbooks").json()["playbooks"][0]["name"] == "Docs sweep"
        assert client.get(f"/api/board/playbooks/{pid}").json()["text"] == "scope: docs only"

        renamed = client.patch(f"/api/board/playbooks/{pid}", json={"name": "Docs pass"})
        assert renamed.json()["name"] == "Docs pass"
        assert client.delete(f"/api/board/playbooks/{pid}").json() == {"deleted": True, "id": pid}
        assert client.delete(f"/api/board/playbooks/{pid}").status_code == 404
        assert client.get(f"/api/board/playbooks/{pid}").status_code == 404

    def test_saving_a_lane_that_had_no_brief_is_a_404(self, webapp_client, _bypass_gate):
        client, _, _ = webapp_client
        assert self._save(client).status_code == 404

    def test_bad_requests_are_400s(self, webapp_client, _bypass_gate, _spawn):
        client, _, overrides = webapp_client
        self._start(client, overrides, brief="b")
        assert client.post("/api/board/playbooks/save", json={"repo": "", "number": 1}).status_code == 400
        assert client.post(
            "/api/board/playbooks/save", json={"repo": "r", "number": True, "name": "n"}
        ).status_code == 400
        assert self._save(client, name="  ").status_code == 400
        pid = self._save(client).json()["id"]
        assert client.patch(f"/api/board/playbooks/{pid}", json={}).status_code == 400
        assert self._save(client).status_code == 409

    def test_a_playbook_pre_fills_the_brief_and_is_marked_used(
        self, webapp_client, _bypass_gate, _spawn, _briefs_dir
    ):
        client, _, overrides = webapp_client
        self._start(client, overrides, brief="scope: docs only")
        pid = self._save(client).json()["id"]
        assert client.get("/api/board/playbooks").json()["playbooks"][0]["last_used"] is None

        resp = self._start(client, overrides, playbook=pid)
        assert resp.status_code == 200
        assert " --brief " in resp.json()["launched"]
        newest = max(_briefs_dir.glob("*.md"), key=lambda p: p.stat().st_mtime_ns)
        assert newest.read_text(encoding="utf-8") == "scope: docs only"
        assert client.get("/api/board/playbooks").json()["playbooks"][0]["last_used"] is not None

    def test_an_edited_brief_beside_the_playbook_wins(
        self, webapp_client, _bypass_gate, _spawn, _briefs_dir
    ):
        client, _, overrides = webapp_client
        self._start(client, overrides, brief="scope: docs only")
        pid = self._save(client).json()["id"]
        self._start(client, overrides, playbook=pid, brief="scope: docs only, plus #43")
        texts = {p.read_text(encoding="utf-8") for p in _briefs_dir.glob("*.md")}
        assert "scope: docs only, plus #43" in texts

    def test_an_unknown_playbook_is_a_404_and_spawns_nothing(
        self, webapp_client, _bypass_gate, _spawn
    ):
        client, _, overrides = webapp_client
        assert self._start(client, overrides, playbook="nope").status_code == 404
        assert not _spawn
