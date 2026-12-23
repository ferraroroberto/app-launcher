"""The owner's standing notes store: limits, naming a note, the held
remember and forget, and an unreadable file read as an error, never as an
empty memory."""

from __future__ import annotations

import pytest

from src.voice_connector.answers import VoiceToolError
from src.voice_connector.guard.guards import Refused
from src.voice_connector.standing import memory


@pytest.fixture
def path(tmp_path):
    return tmp_path / "memory.json"


def test_no_file_is_no_notes_and_no_instructions(path):
    assert memory.notes(path) == []
    assert memory.instructions_section(path) == ""
    assert memory.recall(path)["notes"] == []


def test_a_note_is_cleaned_and_heard_in_order(path):
    memory.add("  chief   means the fleet's chief\n", path)
    memory.add("answer in short sentences", path)
    assert memory.recall(path)["notes"] == [
        {"number": 1, "text": "chief means the fleet's chief"},
        {"number": 2, "text": "answer in short sentences"},
    ]
    assert memory.instructions_section(path).endswith(
        "1. chief means the fleet's chief 2. answer in short sentences")


def test_limits_are_refused_not_cut(path):
    with pytest.raises(VoiceToolError, match="at most"):
        memory.add("x" * (memory.MAX_CHARS + 1), path)
    for i in range(memory.MAX_NOTES):
        memory.add(f"note {i}", path)
    with pytest.raises(VoiceToolError, match="limit"):
        memory.add("one more", path)
    with pytest.raises(VoiceToolError, match="limit"):
        memory.remember_hold("one more", path)
    assert len(memory.notes(path)) == memory.MAX_NOTES


def test_a_secret_is_refused(path):
    with pytest.raises(Refused):
        memory.add("the password is hunter22", path)
    assert memory.notes(path) == []


@pytest.mark.parametrize("raw", ["{not json", "[]", '{"notes": [{"text": "no id"}]}'])
def test_an_unreadable_file_is_an_error(path, raw):
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(memory.MemoryUnreadable):
        memory.notes(path)
    with pytest.raises(memory.MemoryUnreadable):
        memory.add("a note", path)
    assert "could not be read" in memory.instructions_section(path)
    assert path.read_text(encoding="utf-8") == raw


def test_a_note_is_named_by_number_id_or_its_own_words(path):
    first = memory.add("chief means the fleet's chief", path)
    memory.add("answer in short sentences", path)
    items = memory.notes(path)
    assert memory.find("1", items) == first
    assert memory.find(first["id"], items) == first
    assert memory.find("CHIEF means", items) == first
    with pytest.raises(VoiceToolError, match="More than one"):
        memory.find("e", items)
    with pytest.raises(VoiceToolError, match="No note"):
        memory.find("banana", items)


def test_held_remember_and_forget_change_nothing_until_carried_out(path):
    held = memory.remember_hold("chief means the fleet's chief", path)
    assert memory.notes(path) == []
    memory.carry_out(memory.REMEMBER, held["arguments"], path)
    held = memory.forget_hold("1", path)
    assert len(memory.notes(path)) == 1
    assert memory.carry_out(memory.FORGET, held["arguments"], path)["message"].startswith("Forgotten")
    assert memory.notes(path) == []
    # Forgotten elsewhere in the meantime: said, not a crash.
    with pytest.raises(VoiceToolError, match="no longer"):
        memory.carry_out(memory.FORGET, held["arguments"], path)
