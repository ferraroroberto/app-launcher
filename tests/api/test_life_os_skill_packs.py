"""Life OS skill packs: a pack skill is read at its real path, with no links anywhere."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from app.webapp.routers.life_os_conversations import _conversation_path
from src.life_os.layout import LifeOsLayout
from tests.api._life_os_support import RESUMABLE_SID

CONVOS = ".claude/skills/journal-daily/conversations"


def _into_pack(engine: Path, pack: Path) -> None:
    """Move the fixture's one skill out of the engine into a pack folder, no link left behind."""
    (pack / ".claude" / "skills").mkdir(parents=True)
    (pack / "skill-pack.toml").write_text('name = "fictional-pack"\n', encoding="utf-8")
    shutil.move(str(engine / ".claude" / "skills" / "journal-daily"),
                str(pack / ".claude" / "skills" / "journal-daily"))


@pytest.fixture
def pack_client(life_os_client, tmp_path, monkeypatch):
    from src import middleware
    monkeypatch.setattr(middleware.trust, "LOOPBACK_HOSTS", frozenset({"testclient"}))
    client, app, overrides = life_os_client
    pack = tmp_path / "skill-pack"
    _into_pack(overrides["life_os_dir"], pack)
    app.state.webapp_config.life_os_packs = [str(pack)]
    assert not (overrides["life_os_dir"] / CONVOS).exists()
    return client, app, overrides["life_os_dir"], pack


def test_the_list_shows_the_pack_skill_and_its_last_use(pack_client):
    client, _, _, pack = pack_client
    body = client.get("/api/life-os/skills").json()
    skill = next(s for s in body["skills"] if s["id"] == "journal-daily")
    assert skill["has_conversations"] is True
    assert skill["skill_md"] == str(Path(".claude/skills/journal-daily/SKILL.md"))
    assert body["packs"] == [{"path": str(pack), "state": "ok", "reason": ""}]


def test_conversations_open_and_rename_in_the_pack(pack_client):
    client, _, _, pack = pack_client
    body = client.get("/api/life-os/skills/journal-daily/conversations").json()
    assert body["available"] is True and len(body["conversations"]) == 3
    ferry = next(r for r in body["conversations"] if r["sid"] == RESUMABLE_SID)
    assert ferry["path"] == str(Path(CONVOS, "2026-08-01-0900-ferry-booking.md"))

    opened = client.get(f"/api/life-os/file?path={ferry['path']}")
    assert opened.status_code == 200 and "ferry log" in opened.json()["content"]

    renamed = client.post("/api/life-os/file/rename", json={"path": f"{CONVOS}/2026-06-01-1917-trial.md",
                                                            "slug": "renamed"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["to"] == str(Path(CONVOS, "2026-06-01-1917-renamed.md"))
    assert (pack / CONVOS / "2026-06-01-1917-renamed.md").is_file()


def test_a_pack_conversation_resumes(pack_client, monkeypatch):
    from app.webapp.routers import life_os_spawn
    client, _, engine, _ = pack_client
    captured = {}
    monkeypatch.setattr(life_os_spawn, "spawn_claude_session",
                        lambda project_dir, name, flags, port, kind, agent, *_, **__: (
                            captured.update(cwd=str(project_dir), flags=flags)
                            or {"session_id": "s1", "kind": kind}))
    resp = client.post("/api/life-os/skills/journal-daily/launch",
                       json={"mode": "pty", "resume_sid": RESUMABLE_SID})
    assert resp.status_code == 200, resp.text
    assert f"--resume {RESUMABLE_SID}" in captured["flags"]
    assert captured["cwd"] == str(engine)


def test_an_archived_pack_capture_resolves(pack_client):
    _, app, _, pack = pack_client
    (pack / CONVOS / "archive").mkdir()
    (pack / CONVOS / "archive" / "2026-01-01-0900-old.md").write_text("x", encoding="utf-8")
    layout = LifeOsLayout.from_config(app.state.webapp_config)
    got = _conversation_path(layout, layout.skill("journal-daily"),
                             f"{CONVOS}/archive/2026-01-01-0900-old.md")
    assert got == (pack / CONVOS / "archive" / "2026-01-01-0900-old.md").resolve()


def test_a_pack_skill_wins_over_an_engine_folder_of_the_same_id(pack_client):
    client, _, engine, pack = pack_client
    (engine / ".claude" / "skills" / "journal-daily").mkdir()
    (engine / ".claude" / "skills" / "journal-daily" / "SKILL.md").write_text("engine", encoding="utf-8")
    body = client.get("/api/life-os/skills/journal-daily/conversations").json()
    assert body["available"] is True and len(body["conversations"]) == 3


@pytest.mark.parametrize("rel", [
    f"{CONVOS}/../../../../secret.md",
    "../skill-pack/.claude/skills/journal-daily/SKILL.md",
    "../elsewhere/secret.md",
])
def test_paths_outside_the_engine_and_packs_are_refused(pack_client, tmp_path, rel):
    client, *_ = pack_client
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "secret.md").write_text("no", encoding="utf-8")
    (tmp_path / "secret.md").write_text("no", encoding="utf-8")
    assert client.get(f"/api/life-os/file?path={rel}").status_code == 400


def test_an_absolute_pack_path_is_refused(pack_client):
    client, _, _, pack = pack_client
    absolute = (pack / CONVOS / "2026-08-01-0900-ferry-booking.md").as_posix()
    assert client.get(f"/api/life-os/file?path={absolute}").status_code == 400


def test_an_unusable_pack_is_reported_unknown_with_its_reason(pack_client, tmp_path):
    client, app, _, _ = pack_client
    unmarked = tmp_path / "unmarked"
    unmarked.mkdir()
    app.state.webapp_config.life_os_packs = [str(tmp_path / "missing"), str(unmarked)]
    body = client.get("/api/life-os/skills").json()
    assert body["packs"] == [
        {"path": str(tmp_path / "missing"), "state": "unknown", "reason": "folder not found"},
        {"path": str(unmarked), "state": "unknown", "reason": "no skill-pack.toml in the folder"},
    ]
    assert "journal-daily" not in {s["id"] for s in body["skills"]}


# ------------------------------------------------------------- identity/


def _link_folder(link: Path, target: Path) -> None:
    """A folder link: a junction on Windows (no privilege needed), else a symlink."""
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def _identity_into_pack(engine: Path, pack: Path) -> None:
    """Move the engine's shared ``identity/`` into the pack, no link left behind."""
    shutil.move(str(engine / "identity"), str(pack / "identity"))


def _identity_rows(client) -> list:
    body = client.get("/api/life-os/skills/journal-daily/files").json()
    return [f for f in body["files"] if f["category"] == "identity"]


def test_pack_identity_is_listed_and_opens(pack_client):
    client, _, engine, pack = pack_client
    _identity_into_pack(engine, pack)
    assert _identity_rows(client) == [
        {"path": str(Path("identity/who-i-am.md")), "name": "who-i-am.md", "category": "identity"}
    ]
    opened = client.get("/api/life-os/file?path=identity/who-i-am.md")
    assert opened.status_code == 200, opened.text
    assert "me" in opened.json()["content"]


def test_the_pack_identity_wins_over_the_engine_one(pack_client):
    client, _, engine, pack = pack_client
    (pack / "identity").mkdir()
    (pack / "identity" / "who-i-am.md").write_text("from the pack", encoding="utf-8")
    (engine / "identity" / "engine-only.md").write_text("engine", encoding="utf-8")
    assert [r["name"] for r in _identity_rows(client)] == ["who-i-am.md"]
    opened = client.get("/api/life-os/file?path=identity/who-i-am.md")
    assert opened.json()["content"] == "from the pack"
    assert client.get("/api/life-os/file?path=identity/engine-only.md").status_code == 404


@pytest.mark.parametrize("kind", ["folder", "inside"])
def test_a_linked_identity_is_never_read(pack_client, tmp_path, kind):
    """A link kept by the engine, or one inside the folder, is neither listed nor opened."""
    client, app, engine, _ = pack_client
    target = engine / "elsewhere"
    shutil.move(str(engine / "identity"), str(target))
    if kind == "folder":
        link, rel = engine / "identity", "identity/who-i-am.md"
    else:
        (engine / "identity").mkdir()
        link, rel = engine / "identity" / "linked", "identity/linked/who-i-am.md"
    _link_folder(link, target)
    assert _identity_rows(client) == []
    for path in (rel, rel.replace("identity", "Identity", 1)):
        assert client.get(f"/api/life-os/file?path={path}").status_code in (400, 404)
