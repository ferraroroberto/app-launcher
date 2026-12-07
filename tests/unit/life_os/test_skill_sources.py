"""Skill sources beside Life OS: the resolver and the launch arguments' rules."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.life_os.skill_sources import (
    MAX_ARGS_LENGTH,
    ArgsError,
    SourceError,
    checked_skill_sources,
    life_os_source,
    load_skill_sources,
    other_sources,
    validate_args,
)


def _cfg(rows, life_os_dir="L"):
    return SimpleNamespace(skill_sources=rows, life_os_dir=life_os_dir)


def test_no_saved_source_leaves_life_os_alone():
    cfg = _cfg([])
    assert other_sources(cfg) == []
    only = life_os_source(cfg)
    assert (only.id, only.skills_dir, only.cwd) == ("life_os", "L", "L")


def test_a_saved_row_taking_life_os_id_or_a_repeated_id_is_ignored():
    rows = [
        {"id": "life_os", "label": "Mine", "skills_dir": "a", "cwd": "a"},
        {"id": "one", "label": "One", "skills_dir": "b", "cwd": "c"},
        {"id": "one", "label": "Again", "skills_dir": "d", "cwd": "d"},
        {"id": "Bad Id", "label": "Bad", "skills_dir": "e", "cwd": "e"},
    ]
    assert [s.id for s in other_sources(_cfg(rows))] == ["one"]


def test_load_drops_a_row_missing_a_field_but_keeps_a_moved_folder():
    kept = {"id": "one", "label": "One", "skills_dir": "gone", "cwd": "gone"}
    assert load_skill_sources({"skill_sources": [kept, {"id": "x"}, "text"]}) == [kept]
    assert load_skill_sources({}) == []


@pytest.mark.parametrize("raw, expected", [(None, ""), ("  ", ""), (" topic a-b ", "topic a-b")])
def test_args_that_are_fine(raw, expected):
    assert validate_args(raw) == expected


@pytest.mark.parametrize("raw, message", [
    (5, "must be text"),
    ("a\nb", "one line"),
    ("x" * (MAX_ARGS_LENGTH + 1), "at most"),
    ("a & b", "'&'"),
    ("a | b", "'|'"),
    ("a; b", "';'"),
    ("a > b", "'>'"),
    ("50%", "'%'"),
    ("$HOME", "'$'"),
    ("`id`", "'`'"),
    ("it's", "\"'\""),
    ('say "hi"', "'\"'"),
    ("a\tb", "control character"),
    ("a+b", "'+'"),
    ("a\\b", "'\\\\'"),
])
def test_args_refused_each_with_its_own_message(raw, message):
    with pytest.raises(ArgsError) as info:
        validate_args(raw)
    assert message in str(info.value)


def test_a_write_needs_existing_folders_and_a_new_id_and_label(tmp_path):
    good = {"label": "Data kit", "skills_dir": str(tmp_path), "cwd": str(tmp_path)}
    (row,) = checked_skill_sources([good])
    assert row["id"] == "data-kit"
    for bad, text in [
        ({**good, "cwd": str(tmp_path / "nope")}, "does not exist"),
        ({**good, "label": ""}, "needs a label"),
        ({**good, "id": "life_os"}, "already used"),
        ({**good, "label": "life os"}, "already used"),
    ]:
        with pytest.raises(SourceError, match=text):
            checked_skill_sources([bad])
    with pytest.raises(SourceError, match="already used"):
        checked_skill_sources([good, {**good, "id": "data-kit", "label": "Other"}])
