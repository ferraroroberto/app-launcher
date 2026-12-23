"""Playbook storage: the lane-brief ledger, saving, renaming, editing and deleting."""

from __future__ import annotations

import pytest

from src.chief.lanes import dispatch_brief, playbooks


@pytest.fixture
def briefs_dir(tmp_path, monkeypatch):
    d = tmp_path / "briefs"
    monkeypatch.setattr(dispatch_brief, "BRIEFS_DIR", d)
    return d


def _saved(name="Docs sweep", repo="Repo", number=7, text="scope: docs only"):
    playbooks.record_lane_brief(repo, number, text)
    return playbooks.save_from_lane(repo, number, name)


def test_a_lane_brief_is_keyed_case_insensitively_and_listed(briefs_dir):
    playbooks.record_lane_brief("Repo", 7, "scope A")
    playbooks.record_lane_brief("repo", 7, "scope B")
    assert playbooks.lane_brief_keys() == ["repo#7"]
    assert playbooks.save_from_lane("REPO", 7, "x")["source"] == "repo#7"
    assert playbooks.get_playbook(playbooks.list_playbooks()[0]["id"])["text"] == "scope B"


def test_the_lane_ledger_keeps_only_the_newest(briefs_dir, monkeypatch):
    monkeypatch.setattr(playbooks, "MAX_LANE_BRIEFS", 3)
    for n in range(1, 6):
        playbooks.record_lane_brief("r", n, f"b{n}", now=float(n))
    assert playbooks.lane_brief_keys() == ["r#3", "r#4", "r#5"]


def test_saving_a_lane_without_a_brief_is_a_404(briefs_dir):
    with pytest.raises(playbooks.PlaybookError) as exc:
        playbooks.save_from_lane("r", 1, "name")
    assert exc.value.status == 404


@pytest.mark.parametrize("name,status", [("", 400), ("   ", 400), (5, 400), ("x" * 61, 400)])
def test_a_bad_name_is_refused(briefs_dir, name, status):
    playbooks.record_lane_brief("r", 1, "b")
    with pytest.raises(playbooks.PlaybookError) as exc:
        playbooks.save_from_lane("r", 1, name)
    assert exc.value.status == status
    assert playbooks.list_playbooks() == []


def test_names_are_unique_ignoring_case_and_spacing(briefs_dir):
    _saved("Docs  sweep")
    playbooks.record_lane_brief("r", 2, "b")
    with pytest.raises(playbooks.PlaybookError) as exc:
        playbooks.save_from_lane("r", 2, "docs sweep")
    assert exc.value.status == 409


def test_rename_edit_and_delete(briefs_dir):
    pid = _saved()["id"]
    renamed = playbooks.update_playbook(pid, name="  Docs pass ")
    assert renamed["name"] == "Docs pass"
    playbooks.update_playbook(pid, text="new scope")
    assert playbooks.get_playbook(pid)["text"] == "new scope"
    with pytest.raises(playbooks.PlaybookError) as exc:
        playbooks.update_playbook(pid, text="  ")
    assert exc.value.status == 400
    assert playbooks.delete_playbook(pid) is True
    assert playbooks.delete_playbook(pid) is False
    assert playbooks.get_playbook(pid) is None


def test_renaming_onto_another_name_is_refused_and_changes_nothing(briefs_dir):
    first = _saved("One", number=1)["id"]
    _saved("Two", number=2)
    with pytest.raises(playbooks.PlaybookError) as exc:
        playbooks.update_playbook(first, name="two")
    assert exc.value.status == 409
    assert playbooks.get_playbook(first)["name"] == "One"


def test_listing_orders_by_last_use_then_save_and_carries_no_text(briefs_dir):
    a = _saved("A", number=1)["id"]
    b = _saved("B", number=2)["id"]
    playbooks.mark_used(a, now=4_000_000_000.0)
    rows = playbooks.list_playbooks()
    assert [r["id"] for r in rows] == [a, b]
    assert rows[0]["last_used"] == 4_000_000_000.0
    assert all("text" not in r for r in rows)


def test_a_damaged_store_reads_as_empty(briefs_dir):
    briefs_dir.mkdir()
    (briefs_dir / "playbooks.json").write_text("{not json", encoding="utf-8")
    (briefs_dir / "lane-briefs.json").write_text("[]", encoding="utf-8")
    assert playbooks.list_playbooks() == []
    assert playbooks.lane_brief_keys() == []
