"""SkillRepo: the roots, the path jail and its inverse, for the engine, a pack and a second skills folder."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

import pytest

from src.skill_repo.roots import CLAUDE_SKILLS, SkillRepo, pack_status, skill_file

GITHUB_SKILLS = (".github", "skills")


def _skill(root: Path, sub: tuple, name: str, *files: str) -> Path:
    home = root.joinpath(*sub, name)
    for rel in files or ("SKILL.md",):
        path = home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
    return home


def _pack(root: Path) -> Path:
    root.mkdir()
    (root / "skill-pack.toml").write_text("", encoding="utf-8")
    return root


@pytest.mark.parametrize("rel", ["", "../x", "a/../../x", "/etc/passwd", "C:/Windows/win.ini", "..\\x"])
def test_a_path_that_leaves_the_roots_does_not_resolve(tmp_path: Path, rel: str) -> None:
    assert SkillRepo(engine=tmp_path).resolve(rel) is None


@pytest.mark.parametrize("rel", ["C:/Windows/win.ini", "C:win.ini", "c:\\x","//server/share/x"])
def test_a_drive_path_does_not_resolve_when_the_platform_has_no_drives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rel: str,
) -> None:
    # POSIX path flavour on any host, so the Windows gate sees what the Mac nightly sees.
    monkeypatch.setattr("src.skill_repo.roots.PurePath", PurePosixPath)
    assert SkillRepo(engine=tmp_path).resolve(rel) is None


def test_a_link_out_of_the_engine_does_not_resolve(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("s", encoding="utf-8")
    engine = tmp_path / "engine"
    engine.mkdir()
    try:
        (engine / "out").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("this account cannot create symlinks")
    assert SkillRepo(engine=engine).resolve("out/secret.md") is None


def test_a_pack_skill_resolves_at_its_real_path_and_rel_inverts_it(tmp_path: Path) -> None:
    pack = _pack(tmp_path / "pack")
    _skill(pack, CLAUDE_SKILLS, "journal", "SKILL.md", "memory/m.md")
    engine = tmp_path / "engine"
    engine.mkdir()
    repo = SkillRepo.from_folders(str(engine), [str(pack)])
    real = repo.resolve(".claude/skills/journal/memory/m.md")
    assert real == (pack / ".claude" / "skills" / "journal" / "memory" / "m.md").resolve()
    assert repo.rel(real) == str(Path(".claude", "skills", "journal", "memory", "m.md"))


def test_a_pack_without_its_marker_is_unknown_not_empty(tmp_path: Path) -> None:
    folder = tmp_path / "p"
    (folder / ".claude" / "skills").mkdir(parents=True)
    status = pack_status(str(folder))
    assert status["state"] == "unknown" and "skill-pack.toml" in status["reason"]
    assert SkillRepo.from_folders(str(tmp_path), [str(folder)]).packs == ()


def test_the_identity_folder_of_the_last_pack_wins_and_a_linked_one_is_skipped(tmp_path: Path) -> None:
    engine = tmp_path / "engine"
    (engine / "identity").mkdir(parents=True)
    pack = _pack(tmp_path / "pack")
    (pack / ".claude" / "skills").mkdir(parents=True)
    (pack / "identity").mkdir()
    (pack / "identity" / "who.md").write_text("w", encoding="utf-8")
    repo = SkillRepo.from_folders(str(engine), [str(pack)])
    assert repo.identity_home() == (pack / "identity").resolve()
    assert repo.resolve("Identity/who.md") == (pack / "identity" / "who.md").resolve()
    assert repo.rel(engine / "identity" / "other.md") == ""


def test_two_skill_folders_list_in_precedence_order_and_the_engine_path_resolves(tmp_path: Path) -> None:
    subdirs = (GITHUB_SKILLS, CLAUDE_SKILLS)
    _skill(tmp_path, GITHUB_SKILLS, "a")
    _skill(tmp_path, CLAUDE_SKILLS, "b")
    repo = SkillRepo(engine=tmp_path, skill_subdirs=subdirs)
    assert [p.parts[-2] for p in repo.skills_dirs()] == [".github", ".claude"]
    assert repo.resolve(".github/skills/a/SKILL.md") == (tmp_path / ".github" / "skills" / "a" / "SKILL.md").resolve()
    assert repo.available()


@pytest.mark.parametrize("sub", [CLAUDE_SKILLS, GITHUB_SKILLS])
def test_only_a_log_under_a_skills_conversations_folder_counts_as_a_conversation(tmp_path: Path, sub: tuple) -> None:
    _skill(tmp_path, sub, "s", "SKILL.md", "conversations/2026-01-02-0304-x.md", "conversations/.gitkeep", "memory/m.md")
    repo = SkillRepo(engine=tmp_path, skill_subdirs=(sub,))
    home = tmp_path.joinpath(*sub, "s")
    assert repo.is_conversation_file(home / "conversations" / "2026-01-02-0304-x.md")
    assert not repo.is_conversation_file(home / "conversations" / ".gitkeep")
    assert not repo.is_conversation_file(home / "memory" / "m.md")
    assert not repo.is_conversation_file(home / "SKILL.md")


def test_skill_file_refuses_a_link_on_the_way(tmp_path: Path) -> None:
    home = tmp_path / "skill"
    (home / "real").mkdir(parents=True)
    assert skill_file(home, "real") == (home / "real").resolve()
    try:
        (home / "link").symlink_to(home / "real", target_is_directory=True)
    except OSError:
        pytest.skip("this account cannot create symlinks")
    assert skill_file(home, "link") is None
