"""/api/package-sync: the list, a background run counted to its end, one run at a time, revert, the gate."""

from __future__ import annotations

import threading
import time

import pytest

from app.webapp.routers.machine import package_sync as router_mod
from src.middleware.routes import terminal_guard_level
from src.package_sync import listing as listing_mod
from src.package_sync import move as move_mod
from src.webapp_config import update_webapp_config
from tests._git_helper import GIT_HEAVY, git
from tests._package_sync_repos import (
    add_helpers,
    gate_line,
    isolate_git,
    make_repo,
    make_source,
    row_of,
)
from tests._pc_trust import treat_testclient_as_pc
from tests.e2e._autoboot_env import webapp_isolation_env

pytestmark = GIT_HEAVY


@pytest.fixture
def sync_env(webapp_client, tmp_path, monkeypatch):
    treat_testclient_as_pc(monkeypatch)
    isolate_git(tmp_path, monkeypatch)
    monkeypatch.setenv("APP_LAUNCHER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(move_mod, "_install", lambda row, spec, ctx: "")
    monkeypatch.setattr(router_mod, "_sessions", lambda cfg: [])
    monkeypatch.setattr(move_mod.preflight, "process_rows", lambda: [])
    listing_mod.clear_versions()
    src = make_source(tmp_path, ("1.0.0", "1.0.1"))
    make_repo(tmp_path, src, name="pins-it")
    (tmp_path / "projects" / "no-pin" / ".git").mkdir(parents=True)
    client, app, _ = webapp_client
    app.state.webapp_config = update_webapp_config(projects_dir=str(tmp_path / "projects"))
    yield client


def _wait(client, started_at):
    for _ in range(600):
        snap = client.get("/api/package-sync-progress").json()
        if snap["started_at"] == started_at and snap["finished_at"]:
            return snap
        time.sleep(0.1)
    raise AssertionError("the run did not end")


def test_the_list_names_each_pinning_repo_with_its_pin_and_the_latest(sync_env):
    body = sync_env.get("/api/package-sync").json()
    assert [(r["name"], r["pinned"], r["latest"]) for r in body["repos"]] == [("pins-it", "1.0.0", "1.0.1")]
    assert body["packages"] == [
        {"name": "fleet-helpers", "latest": None, "error": None, "repos": 0},
        {"name": "fleet-ratchets", "latest": "1.0.1", "error": None, "repos": 1}]


def test_a_run_goes_on_in_the_background_and_a_second_start_is_refused(sync_env, monkeypatch):
    release = threading.Event()
    real = move_mod.move

    def held(*args, **kwargs):
        release.wait(30)
        return real(*args, **kwargs)

    monkeypatch.setattr("src.package_sync.run.move", held)
    started = sync_env.post("/api/package-sync/run", json={})
    assert started.status_code == 200 and not started.json()["finished_at"]
    assert sync_env.post("/api/package-sync/run", json={}).status_code == 409
    release.set()
    snap = _wait(sync_env, started.json()["started_at"])
    assert [(r["name"], r["outcome"]) for r in snap["results"]] == [("pins-it", "merged")]
    row = sync_env.get("/api/package-sync").json()["repos"][0]
    assert (row["pinned"], row["revert_to"]) == ("1.0.1", "1.0.0")
    back = sync_env.post("/api/package-sync/revert/pins-it")
    assert back.status_code == 200
    assert _wait(sync_env, back.json()["started_at"])["results"][0]["to"] == "1.0.0"


def test_a_pair_moves_only_that_package_in_only_that_repo(sync_env, tmp_path, monkeypatch):
    src, url = tmp_path / "release-source", "/api/package-sync/run"
    repos = [tmp_path / "projects" / "pins-it", make_repo(tmp_path, src, name="left-alone")]
    for repo in repos:
        add_helpers(repo, src, gate=gate_line(0))

    def pins():
        return [row_of(r, p).pinned for r in repos for p in ("fleet-helpers", "fleet-ratchets")]

    monkeypatch.setattr(router_mod, "_RUN", router_mod.RunProgress())
    # A request that does not name listed pairs is refused, never widened to every repo.
    for bad, code in (([], 400), ("pins-it", 400), ([{"id": "pins-it"}], 400),
                      ([{"id": "pins-it", "package": "nothing"}], 404)):
        assert sync_env.post(url, json={"pairs": bad}).status_code == code
    release = threading.Event()
    real = move_mod.move
    monkeypatch.setattr("src.package_sync.run.move", lambda *a, **k: release.wait(30) and real(*a, **k))
    one = {"pairs": [{"id": "pins-it", "package": "fleet-helpers"}]}
    started = sync_env.post(url, json=one).json()
    refused = sync_env.post(url, json=one)
    assert (refused.status_code, refused.json()["detail"]) == (409, router_mod._BUSY)
    release.set()
    results = _wait(sync_env, started["started_at"])["results"]
    assert [(r["name"], r["package"], r["outcome"]) for r in results] == [("pins-it", "fleet-helpers", "merged")]
    assert pins() == ["1.0.1", "1.0.0", "1.0.0", "1.0.0"]


def test_starting_a_run_is_passkey_gated_and_the_reads_are_not():
    assert terminal_guard_level("/api/package-sync/run") == "passkey"
    assert terminal_guard_level("/api/package-sync/revert/x") == "passkey"
    assert terminal_guard_level("/api/package-sync/restart/x") == "passkey"
    assert terminal_guard_level("/api/package-sync") != "passkey"
    assert terminal_guard_level("/api/package-sync-progress") != "passkey"


def test_a_restart_runs_only_where_the_last_run_offered_one(sync_env, monkeypatch):
    calls = []
    monkeypatch.setattr(router_mod, "restart", lambda row, target, ctx: calls.append((row.name, target)))
    url = "/api/package-sync/restart/pins-it?package=fleet-ratchets"
    assert sync_env.post(url).status_code == 404
    offered = {"started_at": "s", "finished_at": "f", "results": [
        {"id": "pins-it", "package": "fleet-ratchets", "to": "1.0.1", "restart": "tray"}]}
    monkeypatch.setattr(router_mod, "_snapshot", lambda: offered)
    assert calls == []  # nothing restarts until asked
    assert sync_env.post(url).status_code == 200
    assert calls == [("pins-it", "1.0.1")]


def test_a_failed_move_is_filed_once_and_handed_to_the_chief(sync_env, monkeypatch):
    filed, told = [], []
    monkeypatch.setattr(router_mod.github_issues, "open_issue_titled",
                        lambda owner, repo, title: filed[0][3] if filed else None)

    def create(owner, repo, title, body, labels=()):
        filed.append((repo, title, body, f"https://example.invalid/{repo}/issues/7"))
        return filed[-1][3]

    monkeypatch.setattr(router_mod.github_client, "create_issue", create)
    monkeypatch.setattr(router_mod.fix_filed, "publish_fix_filed",
                        lambda inbox, repo, number, *a, **k: told.append((repo, number)) or "sent")
    monkeypatch.setattr(move_mod, "_install", lambda row, spec, ctx: "no matching distribution")
    url = "/api/package-sync/fix/pins-it?package=fleet-ratchets"
    assert sync_env.post(url).status_code == 404
    started = sync_env.post("/api/package-sync/run", json={}).json()["started_at"]
    result = _wait(sync_env, started)["results"][0]
    assert result["checks"] == ["install failed: no matching distribution"]
    first, second = sync_env.post(url).json(), sync_env.post(url).json()
    assert (first["existed"], first["number"], first["chief"], second["existed"]) == (False, 7, "sent", True)
    assert len(filed) == 1 and filed[0][2] == result["fix_prompt"] and told == [("pins-it", 7)] * 2
    assert terminal_guard_level("/api/package-sync/fix/pins-it") == "passkey"


def test_retry_skipped_runs_only_the_skipped_pairs_and_keeps_the_other_results(sync_env, tmp_path, monkeypatch):
    url = "/api/package-sync/retry-skipped"
    monkeypatch.setattr(router_mod, "_RUN", router_mod.RunProgress())
    assert sync_env.post(url).status_code == 404
    make_repo(tmp_path, tmp_path / "release-source", name="was-busy")
    live = [{"project_dir": str(tmp_path / "projects" / "was-busy"), "turn_status": "working"}]
    monkeypatch.setattr(router_mod, "_sessions", lambda cfg: live)
    started = sync_env.post("/api/package-sync/run", json={}).json()["started_at"]
    first = {r["name"]: r for r in _wait(sync_env, started)["results"]}
    assert {n: r["outcome"] for n, r in first.items()} == {"pins-it": "merged", "was-busy": "skipped"}
    live.clear()
    again = sync_env.post(url).json()
    assert again["total"] == 1 and again["results"] == [first["pins-it"]]
    assert [i["name"] for i in again["items"]] == ["was-busy"]
    last = {r["name"]: r for r in _wait(sync_env, again["started_at"])["results"]}
    assert last["was-busy"]["outcome"] == "merged" and last["pins-it"] == first["pins-it"]
    assert terminal_guard_level(url) == "passkey"


def test_the_disposable_webapps_env_refuses_every_write_and_moves_no_repo(sync_env, tmp_path, monkeypatch):
    env = webapp_isolation_env(session_host_port=1, config_path=tmp_path, startup_dir=tmp_path,
                               audit_dir=tmp_path, runtime_data_dir=tmp_path, host_state_dir=tmp_path)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    repo = tmp_path / "projects" / "pins-it"

    def state():
        return [git(repo, *args) for args in (("rev-parse", "HEAD"), ("for-each-ref",), ("status", "--porcelain"))]

    before = state()
    # The run first: it is the write that moves a repo.
    writes = sorted((r.path for r in router_mod.router.routes if "POST" in r.methods),
                    key=lambda path: path != "/api/package-sync/run")
    assert writes[0] == "/api/package-sync/run" and len(writes) > 1
    for path in writes:
        refused = sync_env.post(path.replace("{project_id}", "pins-it"), json={})
        assert refused.status_code == 403, path
    assert state() == before
    assert sync_env.get("/api/package-sync").json()["repos"][0]["pinned"] == "1.0.0"

