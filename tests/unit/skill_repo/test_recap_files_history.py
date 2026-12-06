"""The recap status, the file listing and rename rules, and the history registry."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from src.skill_repo import files, history, recap
from src.skill_repo.roots import CLAUDE_SKILLS, SkillRepo

GITHUB_SKILLS = (".github", "skills")


@pytest.mark.parametrize(
    "age, expected",
    [(None, "never"), (0.0, "fresh"), (7.0, "fresh"), (7.01, "due"), (14.0, "due"), (14.01, "overdue")],
)
def test_staleness_bands(age, expected) -> None:
    assert recap.staleness(age) == expected


def _ledger(root: Path, sub: tuple, age_days: float) -> Path:
    ledger = root.joinpath(*sub, "_recap", "memory", "ledger.json")
    ledger.parent.mkdir(parents=True)
    ledger.write_text("{}", encoding="utf-8")
    then = time.time() - age_days * 86400
    os.utime(ledger, (then, then))
    return ledger


def test_recap_status_reads_the_ledger_age_and_the_newest_draft(tmp_path: Path) -> None:
    _ledger(tmp_path, CLAUDE_SKILLS, 9)
    proposals = tmp_path.joinpath(*CLAUDE_SKILLS, "_recap", "proposals")
    proposals.mkdir()
    (proposals / "2026-01-01.md").write_text("a", encoding="utf-8")
    (proposals / "2026-02-01.md").write_text("b", encoding="utf-8")
    status = recap.recap_status(SkillRepo(engine=tmp_path))
    assert status["available"] and status["ledger_exists"]
    assert status["staleness"] == "due" and 8.9 < status["age_days"] < 9.1
    assert status["proposal_pending"] and status["proposal_name"] == "2026-02-01.md"


def test_recap_status_without_a_skills_folder_is_unavailable_and_never(tmp_path: Path) -> None:
    status = recap.recap_status(SkillRepo(engine=tmp_path))
    assert status["available"] is False and status["staleness"] == "never"
    assert status["proposal_pending"] is False


def test_the_recap_folder_comes_from_the_highest_precedence_root_that_has_one(tmp_path: Path) -> None:
    _ledger(tmp_path, CLAUDE_SKILLS, 1)
    repo = SkillRepo(engine=tmp_path, skill_subdirs=(GITHUB_SKILLS, CLAUDE_SKILLS))
    assert recap.recap_dir(repo) == tmp_path.joinpath(*CLAUDE_SKILLS, "_recap")
    _ledger(tmp_path, GITHUB_SKILLS, 20)
    assert recap.recap_dir(repo) == tmp_path.joinpath(*GITHUB_SKILLS, "_recap")
    assert recap.recap_status(repo)["staleness"] == "overdue"


def test_a_slug_can_only_become_dashed_alphanumerics() -> None:
    assert files.sanitize_slug("  Héllo/../World!! ") == "h-llo-world"
    assert files.sanitize_slug("../..") == ""


def test_a_rename_keeps_the_date_prefix_and_extension() -> None:
    assert files.renamed("2026-01-02-0304-old-name.md", "new-name") == "2026-01-02-0304-new-name.md"
    assert files.renamed("plain.md", "new") == "new.md"


def test_the_listing_groups_by_first_folder_and_shows_conversations_newest_first(tmp_path: Path) -> None:
    skill = tmp_path.joinpath(*CLAUDE_SKILLS, "s")
    for rel in ("SKILL.md", "memory/m.md", "conversations/2026-01-01-0101-a.md",
                "conversations/2026-01-02-0101-b.md", "scripts/run.py", ".git/config"):
        path = skill / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
    rows = files.walk_files(skill, SkillRepo(engine=tmp_path), None)
    assert [(r["category"], r["name"]) for r in rows] == [
        ("conversations", "2026-01-02-0101-b.md"),
        ("conversations", "2026-01-01-0101-a.md"),
        ("memory", "m.md"),
        ("skill", "SKILL.md"),
    ]
    assert rows[2]["path"] == str(Path(*CLAUDE_SKILLS, "s", "memory", "m.md"))


def test_an_identity_row_reached_through_a_link_is_not_listed(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("s", encoding="utf-8")
    identity = tmp_path / "engine" / "identity"
    identity.mkdir(parents=True)
    (identity / "who.md").write_text("w", encoding="utf-8")
    try:
        (identity / "leak.md").symlink_to(outside / "secret.md")
    except OSError:
        pytest.skip("this account cannot create symlinks")
    rows = files.walk_files(identity, SkillRepo(engine=tmp_path / "engine"), "identity")
    assert [r["name"] for r in rows] == ["who.md"]


def test_a_registered_history_source_opens_with_its_config_and_an_unknown_one_names_the_known() -> None:
    class Fixed:
        def __init__(self, folder: str) -> None:
            self.folder = folder

        def read(self, paths, refusals=None):
            return [{"folder": self.folder} for _ in paths]

    history.register_source("fixture-source", Fixed)
    assert history.open_source("fixture-source", folder="f").read([None]) == [{"folder": "f"}]
    with pytest.raises(KeyError, match="fixture-source"):
        history.open_source("no-such-source")
