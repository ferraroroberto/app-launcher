"""The startup update check's wiring: the app's target, the setting, the gate.

The vendored ``src/self_restart.py`` owns the check and the pull (pinned in the
scaffold). What this app decides, and what these tests pin: the toast restarts
the **app** target and never the session-host, the setting is off until it is
turned on, turning it on takes the same gate as a restart, and the router's
startup handler is kept for the lifespan, which does not run it by itself.
Nothing here fetches or pulls: the handlers are replaced or never started.
"""

from __future__ import annotations

import shutil

import pytest

from app.webapp import restart_targets
from src.middleware import trust
from src.runtime_data import runtime_data_dir

ORIGIN = {"Origin": "http://testserver"}


@pytest.fixture(autouse=True)
def _fresh_setting():
    """The setting lives in the session-wide test data dir: start each test without one."""
    shutil.rmtree(runtime_data_dir("app-launcher") / "restart", ignore_errors=True)
    yield
    shutil.rmtree(runtime_data_dir("app-launcher") / "restart", ignore_errors=True)


def test_the_toast_restarts_the_app_never_the_session_host(webapp_client):
    client, _app, _ = webapp_client
    body = client.get("/api/restart/startup-check").json()
    assert body["target"] == "app"
    ids = [t["id"] for t in client.get("/api/restart").json()["targets"]]
    assert body["target"] in ids and body["target"] != restart_targets.SESSION_HOST_TARGET_ID


def test_a_check_that_was_never_started_is_not_up_to_date(webapp_client):
    """No lifespan ran under the test client: the answer is its own state."""
    client, _app, _ = webapp_client
    assert client.get("/api/restart/startup-check").json()["state"] == "not-started"


def test_the_answer_needs_the_apps_bearer_token(webapp_client):
    client, app, _ = webapp_client
    app.state.webapp_config.auth_token = "secret"
    assert client.get("/api/restart/startup-check").status_code == 401
    assert client.get("/api/restart/auto-update").status_code == 401


def test_update_automatically_is_off_by_default(webapp_client):
    client, _app, _ = webapp_client
    assert client.get("/api/restart/auto-update").json() == {"enabled": False}


def test_turning_it_on_needs_the_passkey_like_a_restart(webapp_client):
    client, _app, _ = webapp_client
    res = client.post("/api/restart/auto-update", json={"enabled": True}, headers=ORIGIN)
    assert res.status_code in (401, 403)
    assert client.get("/api/restart/auto-update").json() == {"enabled": False}


def test_the_pc_itself_can_turn_it_on_and_off(webapp_client, monkeypatch):
    client, _app, _ = webapp_client
    monkeypatch.setattr(trust, "LOOPBACK_HOSTS", frozenset({"testclient", "127.0.0.1", "::1"}))
    on = client.post("/api/restart/auto-update", json={"enabled": True}, headers=ORIGIN)
    assert (on.status_code, on.json()) == (200, {"enabled": True})
    assert client.get("/api/restart/auto-update").json() == {"enabled": True}
    off = client.post("/api/restart/auto-update", json={"enabled": False}, headers=ORIGIN)
    assert off.json() == {"enabled": False}


def test_the_router_keeps_its_startup_handler_for_the_lifespan(webapp_client):
    _client, app, _ = webapp_client
    assert len(app.state.restart_startup_handlers) == 1


def test_start_startup_check_runs_each_kept_handler(webapp_client):
    _client, app, _ = webapp_client
    calls: list = []
    app.state.restart_startup_handlers = (lambda: calls.append(1),)
    assert restart_targets.start_startup_check(app) == 1
    assert calls == [1]
