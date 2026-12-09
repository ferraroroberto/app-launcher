"""``src.skill_repo.skills.scan_skills``: the one skill scan both launchers read."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.skill_repo.roots import CLAUDE_SKILLS
from src.skill_repo.skills import scan_skills

GITHUB_SKILLS = (".github", "skills")


def _make_skill(
    checkout: Path,
    folder: str,
    *,
    name: str | None = None,
    description: str | None = None,
    desc_md: str | None = None,
    skill_md: bool = True,
    root: tuple = CLAUDE_SKILLS,
) -> Path:
    """Create a skill folder with an optional frontmatter'd SKILL.md."""
    skill_dir = checkout.joinpath(*root) / folder
    skill_dir.mkdir(parents=True, exist_ok=True)
    if skill_md:
        fm = ["---"]
        if name is not None:
            fm.append(f"name: {name}")
        if description is not None:
            fm.append(f"description: {description}")
        fm.append("---")
        fm.append("")
        fm.append(f"# {folder}")
        (skill_dir / "SKILL.md").write_text("\n".join(fm), encoding="utf-8")
    if desc_md is not None:
        (skill_dir / "description.md").write_text(desc_md, encoding="utf-8")
    return skill_dir


class TestScanSkills:
    def test_lists_skill_dirs_sorted(self, tmp_path: Path):
        _make_skill(tmp_path, "sparring-work", name="sparring-work")
        _make_skill(tmp_path, "journal-daily", name="journal-daily")
        found = scan_skills(tmp_path)
        assert [s.id for s in found] == ["journal-daily", "sparring-work"]

    def test_excludes_underscore_prefixed(self, tmp_path: Path):
        _make_skill(tmp_path, "_template", name="template")
        _make_skill(tmp_path, "_recap", name="recap")
        _make_skill(tmp_path, "alt-text", name="alt-text")
        found = scan_skills(tmp_path)
        assert [s.id for s in found] == ["alt-text"]

    def test_frontmatter_name_and_description(self, tmp_path: Path):
        _make_skill(
            tmp_path, "journal-daily",
            name="journal-daily", description="Turns a transcript into a journal.",
        )
        found = scan_skills(tmp_path)
        assert found[0].name == "journal-daily"
        assert found[0].command == "journal-daily"
        assert found[0].description == "Turns a transcript into a journal."

    def test_falls_back_to_description_md(self, tmp_path: Path):
        _make_skill(
            tmp_path, "ip-check", name="ip-check",
            desc_md="# heading\n\nChecks IP reputation thoroughly.\n",
        )
        found = scan_skills(tmp_path)
        # description.md's first non-heading paragraph wins when frontmatter
        # has no description.
        assert found[0].description == "Checks IP reputation thoroughly."

    def test_missing_skill_md_uses_folder_name(self, tmp_path: Path):
        _make_skill(tmp_path, "roast-posts", skill_md=False)
        found = scan_skills(tmp_path)
        assert found[0].id == "roast-posts"
        assert found[0].name == "roast-posts"
        assert found[0].command == "roast-posts"

    def test_unsafe_frontmatter_name_falls_back_to_folder(self, tmp_path: Path):
        # A frontmatter name with spaces / shell metachars is rejected as a
        # slash-command; the safe folder name is used instead.
        _make_skill(tmp_path, "meeting-prep", name="rm -rf /")
        found = scan_skills(tmp_path)
        assert found[0].command == "meeting-prep"

    def test_missing_skills_dir_returns_empty(self, tmp_path: Path):
        assert scan_skills(tmp_path / "no-checkout") == []

    def test_a_missing_root_is_logged_and_lists_nothing(self, tmp_path: Path, caplog):
        with caplog.at_level("WARNING"):
            assert scan_skills(tmp_path, (GITHUB_SKILLS, CLAUDE_SKILLS)) == []
        assert "no skills dir" in caplog.text

    def test_the_default_root_is_claude_skills_only(self, tmp_path: Path):
        _make_skill(tmp_path, "from-github", root=GITHUB_SKILLS)
        assert scan_skills(tmp_path) == []

    def test_two_roots_merge_the_first_winning_a_shared_folder(self, tmp_path: Path):
        _make_skill(tmp_path, "journal-daily", description="github", root=GITHUB_SKILLS)
        _make_skill(tmp_path, "journal-daily", description="claude")
        _make_skill(tmp_path, "alt-text")
        found = scan_skills(tmp_path, (GITHUB_SKILLS, CLAUDE_SKILLS))
        assert [(s.id, s.description) for s in found] == [("alt-text", ""), ("journal-daily", "github")]

    def test_a_shared_command_is_one_skill_whatever_its_case(self, tmp_path: Path):
        _make_skill(tmp_path, "plan-new", name="plan", root=GITHUB_SKILLS)
        _make_skill(tmp_path, "plan-old", name="Plan")
        found = scan_skills(tmp_path, (GITHUB_SKILLS, CLAUDE_SKILLS))
        assert [s.id for s in found] == ["plan-new"]

    def test_a_command_repeated_inside_one_root_lists_both(self, tmp_path: Path):
        _make_skill(tmp_path, "plan-a", name="plan")
        _make_skill(tmp_path, "plan-b", name="plan")
        assert [s.id for s in scan_skills(tmp_path)] == ["plan-a", "plan-b"]

    def test_the_order_does_not_follow_the_directory_listing(self, tmp_path: Path, monkeypatch):
        for folder in ("plan-a", "plan-b", "alpha", "zeta"):
            _make_skill(tmp_path, folder, name="plan" if folder.startswith("plan") else folder)
        real_iterdir = Path.iterdir
        monkeypatch.setattr(Path, "iterdir", lambda self: iter(reversed(list(real_iterdir(self)))))
        assert [s.id for s in scan_skills(tmp_path)] == ["alpha", "plan-a", "plan-b", "zeta"]

    def test_icon_is_kept_only_when_it_is_a_glyph_name(self, tmp_path: Path):
        for folder, icon in (("good", "Calendar-Check"), ("bad", "not a glyph")):
            skill = _make_skill(tmp_path, folder, name=folder)
            skill.joinpath("SKILL.md").write_text(f"---\nname: {folder}\nicon: {icon}\n---\n", encoding="utf-8")
        assert {s.id: s.icon for s in scan_skills(tmp_path)} == {"good": "calendar-check", "bad": ""}

    def test_a_linked_skill_folder_is_not_read(self, tmp_path: Path):
        real = tmp_path / "pack" / "real-skill"
        real.mkdir(parents=True)
        (real / "SKILL.md").write_text("---\nname: real-skill\n---\n", encoding="utf-8")
        _make_skill(tmp_path, "plain")
        root = tmp_path.joinpath(*CLAUDE_SKILLS)
        link = root / "real-skill"
        try:
            link.symlink_to(real, target_is_directory=True)
        except OSError:
            pytest.skip("this account cannot create symlinks")
        assert [s.id for s in scan_skills(tmp_path)] == ["plain"]
