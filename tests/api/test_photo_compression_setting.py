"""Settings > Photo compression: ``photo_compression`` defaults to light, saves
one of its fixed levels and refuses anything else."""

from __future__ import annotations

KEY = "photo_compression"


def test_the_setting_defaults_light_saves_a_level_and_refuses_the_rest(webapp_client):
    from src.webapp_config import load_webapp_config

    client, app, overrides = webapp_client
    assert client.get("/api/config").json()[KEY] == "light"
    assert client.post("/api/config", json={KEY: "off"}).status_code == 200
    assert client.get("/api/config").json()[KEY] == "off"
    assert load_webapp_config(overrides["tmp_webapp_cfg_path"]).photo_compression == "off"
    for bad in ("heavy", "Light", "", True, 0):
        assert client.post("/api/config", json={KEY: bad}).status_code == 400, bad
    assert getattr(app.state.webapp_config, KEY) == "off"
