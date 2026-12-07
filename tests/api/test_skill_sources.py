"""Skill sources beside Life OS: the list, a launch in the source's folder, its arguments."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.webapp.routers import life_os_spawn

API = "/api/skill-sources"


@pytest.fixture
def source_client(life_os_client, tmp_path, monkeypatch):
    from src import middleware
    monkeypatch.setattr(middleware.trust, "LOOPBACK_HOSTS", frozenset({"testclient"}))
    client, app, overrides = life_os_client
    skills = tmp_path / "second-skills"
    for name in ("alpha-check", "beta-report"):
        folder = skills / ".claude" / "skills" / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Fictional {name}.\n---\nBody.\n", encoding="utf-8"
        )
    cwd = tmp_path / "second-work"
    cwd.mkdir()
    app.state.webapp_config.skill_sources = [
        {"id": "second", "label": "Second", "skills_dir": str(skills), "cwd": str(cwd)},
    ]
    captured = {}

    def fake_spawn(project_dir, name, flags, port, kind, agent, *_, **__):
        captured.update(cwd=Path(project_dir), flags=flags, name=name, agent=agent)
        return {"session_id": "s1", "kind": kind}

    monkeypatch.setattr(life_os_spawn, "spawn_claude_session", fake_spawn)
    return client, app, captured, cwd, overrides["life_os_dir"]


def test_the_list_names_each_source_and_its_skills(source_client):
    client, *_ = source_client
    (source,) = client.get(API).json()["sources"]
    assert (source["id"], source["label"], source["available"]) == ("second", "Second", True)
    assert [s["id"] for s in source["skills"]] == ["alpha-check", "beta-report"]


def test_no_saved_source_lists_nothing_and_life_os_is_unchanged(source_client):
    client, app, _, _, _ = source_client
    app.state.webapp_config.skill_sources = []
    assert client.get(API).json() == {"sources": []}
    life = client.get("/api/life-os/skills").json()  # term-app-exempt: the Life OS API path
    assert life["available"] is True and "journal-daily" in {s["id"] for s in life["skills"]}


def test_a_launch_starts_in_the_sources_folder_with_the_arguments(source_client):
    client, _, captured, cwd, _ = source_client
    resp = client.post(f"{API}/second/skills/alpha-check/launch",
                       json={"mode": "pty", "args": "model orders --depth 2"})
    assert resp.status_code == 200, resp.text
    assert captured["cwd"] == cwd
    assert captured["flags"].endswith(' "/alpha-check model orders --depth 2"')
    assert resp.json()["source"] == "second"


def test_a_launch_without_arguments_sends_the_bare_command(source_client):
    client, _, captured, _, _ = source_client
    assert client.post(f"{API}/second/skills/beta-report/launch", json={}).status_code == 200
    assert captured["flags"].endswith(" /beta-report")


def test_a_bad_arguments_value_is_a_400_with_its_own_message(source_client):
    client, _, captured, _, _ = source_client
    resp = client.post(f"{API}/second/skills/alpha-check/launch", json={"args": "a; rm b"})
    assert resp.status_code == 400
    assert "';'" in resp.json()["detail"]
    assert captured == {}


def test_an_unknown_source_or_skill_is_a_404_and_life_os_is_not_a_source_here(source_client):
    client, *_ = source_client
    for path in ("nope/skills/alpha-check", "second/skills/nope", "life_os/skills/journal-daily"):
        assert client.post(f"{API}/{path}/launch", json={}).status_code == 404


def test_life_os_launch_still_runs_in_life_os_with_a_bare_command(source_client):
    client, _, captured, _, life_os = source_client
    resp = client.post("/api/life-os/skills/journal-daily/launch", json={})  # term-app-exempt: the Life OS API path
    assert resp.status_code == 200
    assert captured["cwd"] == life_os
    assert captured["flags"].endswith(" /journal-daily")


def test_settings_saves_the_list_and_refuses_a_missing_folder(source_client, tmp_path, monkeypatch):
    from app.webapp.routers import config as config_router
    client, app, *_ = source_client
    saved = {}
    monkeypatch.setattr(config_router, "update_webapp_config",
                        lambda **kw: saved.update(kw) or app.state.webapp_config)
    folder = tmp_path / "second-work"
    ok = client.post("/api/config", json={"skill_sources": [
        {"label": "Third", "skills_dir": str(folder), "cwd": str(folder)}]})
    assert ok.status_code == 200, ok.text
    assert saved["skill_sources"][0]["id"] == "third"
    bad = client.post("/api/config", json={"skill_sources": [
        {"label": "Gone", "skills_dir": str(folder / "x"), "cwd": str(folder)}]})
    assert bad.status_code == 400 and "does not exist" in bad.json()["detail"]
