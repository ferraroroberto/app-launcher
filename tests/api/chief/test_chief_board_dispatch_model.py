"""``board_dispatch_model``: the Board's saved "Start with" model."""

from __future__ import annotations

import json

import pytest

from app.webapp.routers.board import board_spawn
from src.webapp_config import WebappConfig, load_webapp_config
from src.webapp_settings.values import VALID_BOARD_DISPATCH_MODELS


def test_saved_pick_reads_back_where_the_board_and_the_chief_look(webapp_client, _bypass_gate):
    client, _, _ = webapp_client
    assert client.get("/api/config").json()["board_dispatch_model"] == ""

    resp = client.post("/api/config", json={"board_dispatch_model": "agy:gemini-4-neon"})
    assert resp.status_code == 200, resp.text

    assert client.get("/api/config").json()["board_dispatch_model"] == "agy:gemini-4-neon"
    chief = client.get("/api/board/chief/settings").json()["settings"]
    assert chief["board_dispatch_model"] == "agy:gemini-4-neon"


@pytest.mark.parametrize("bad", ["sonnet", "claude:haiku", "agy:", "pi:claude-opus-5", 5])
def test_a_value_a_board_start_cannot_take_is_refused_by_name(webapp_client, bad):
    client, app, _ = webapp_client
    resp = client.post("/api/config", json={"board_dispatch_model": bad})
    assert resp.status_code == 400
    assert "board_dispatch_model" in resp.json()["detail"]
    assert app.state.webapp_config.board_dispatch_model == ""


def test_a_bad_saved_value_fails_the_load_and_a_renamed_one_is_carried(tmp_path):
    path = tmp_path / "webapp_config.json"
    path.write_text(json.dumps({"board_dispatch_model": "codex:nope"}), encoding="utf-8")
    with pytest.raises(ValueError, match="board_dispatch_model"):
        load_webapp_config(path)

    path.write_text(json.dumps({"board_dispatch_model": "codex:gpt-5.6-luna"}), encoding="utf-8")
    assert load_webapp_config(path).board_dispatch_model == "codex:gpt-6-luna"


@pytest.mark.parametrize("model", VALID_BOARD_DISPATCH_MODELS)
def test_every_saveable_value_is_one_a_board_start_accepts(monkeypatch, model):
    monkeypatch.setattr(board_spawn, "_require_installed", lambda agent: None)
    agent, _flags = board_spawn._agent_and_flags(WebappConfig(), model)
    assert agent == model.split(":", 1)[0]
