"""Finding one Claude conversation by id (the ``#resume/<id>`` link), pairing a
running Claude process with its launcher session, and checking one
conversation is resumable without listing the project."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from src.registry import AppEntry
from src.scanner import KIND_CLAUDE_CODE
from src.session_view.conversation import conversation_link
from src.session_view.files.directory_names import normalize_dir
from src.session_view.reading import transcript_locate
from src.session_view.screen import resume_picker

CID = "11111111-2222-3333-4444-555555555555"


def _entry(app_id: str, project_dir: Path) -> AppEntry:
    return AppEntry(id=app_id, name=app_id, kind=KIND_CLAUDE_CODE, project_dir=str(project_dir))


def _folder(root: Path, project_dir: Path) -> Path:
    return root / transcript_locate._CLAUDE_SLUG_RE.sub("-", normalize_dir(project_dir))


def _transcript(folder: Path, cid: str, cwd: object, entrypoint: str = "cli") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{cid}.jsonl"
    record = {"type": "user", "sessionId": cid, "entrypoint": entrypoint,
              "message": {"role": "user", "content": "Plan the release"}}
    if cwd is not None:
        record["cwd"] = str(cwd)
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def projects(tmp_path, monkeypatch):
    root = tmp_path / "claude-projects"
    root.mkdir()
    monkeypatch.setattr(transcript_locate, "_CLAUDE_PROJECTS_DIR", root)
    return root


def test_normalize_id_lowercases_and_refuses_what_is_not_an_id():
    assert conversation_link.normalize_id(f"  {CID.upper()} ") == CID
    assert conversation_link.normalize_id("../etc") is None
    assert conversation_link.normalize_id(None) is None


def test_locate_finds_the_project_the_conversation_ran_in(projects, tmp_path):
    repo, other = tmp_path / "repo", tmp_path / "other"
    _transcript(_folder(projects, repo), CID, repo)
    found = conversation_link.locate(CID, [_entry("other", other), _entry("repo", repo)])
    assert found.entry.id == "repo" and found.cwd == normalize_dir(repo)


def test_locate_falls_back_to_the_folder_slug_with_no_cwd(projects, tmp_path):
    repo = tmp_path / "repo"
    _transcript(_folder(projects, repo), CID, None)
    assert conversation_link.locate(CID, [_entry("repo", repo)]).entry.id == "repo"


def test_a_folder_that_is_no_coding_project_has_no_entry(projects, tmp_path):
    _transcript(projects / "C--elsewhere", CID, tmp_path / "elsewhere")
    found = conversation_link.locate(CID, [_entry("repo", tmp_path / "repo")])
    assert found is not None and found.entry is None


def test_an_unknown_id_or_hint_answers_none_never_an_error(projects, tmp_path):
    assert conversation_link.locate(CID, [], hint="nope") is None


def test_no_projects_folder_is_no_conversation_but_an_unreadable_one_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(transcript_locate, "_CLAUDE_PROJECTS_DIR", tmp_path / "missing")
    assert conversation_link.locate(CID, []) is None
    not_a_folder = tmp_path / "file"
    not_a_folder.write_text("", encoding="utf-8")
    monkeypatch.setattr(transcript_locate, "_CLAUDE_PROJECTS_DIR", not_a_folder)
    with pytest.raises(OSError):
        conversation_link.locate(CID, [])


def _session(sid: str, project: Path, started: float) -> dict:
    return {"session_id": sid, "project_dir": str(project), "started_at": started}


def _holder(cid: str, project: Path, started: float) -> dict:
    return {"sessionId": cid, "cwd": str(project), "startedAt": int(started * 1000), "pid": 1}


def test_a_process_pairs_with_the_one_session_started_with_it(tmp_path):
    repo, now = tmp_path / "repo", time.time()
    holder = _holder(CID, repo, now + 3)
    sessions = [_session("mine", repo, now), _session("older", repo, now - 3600)]
    assert conversation_link.pair_with_session(holder, [holder], sessions)["session_id"] == "mine"


def test_sessions_launched_together_pair_with_nothing(tmp_path):
    repo, now = tmp_path / "repo", time.time()
    holder = _holder(CID, repo, now + 3)
    twin = _holder("22222222-2222-3333-4444-555555555555", repo, now + 3)
    # One session left in the list, but a second process started with it.
    assert conversation_link.pair_with_session(holder, [holder, twin], [_session("a", repo, now)]) is None
    both = [_session("a", repo, now), _session("b", repo, now)]
    assert conversation_link.pair_with_session(holder, [holder], both) is None


def test_registry_holders_match_the_id_in_the_folder(tmp_path):
    repo, now = tmp_path / "repo", time.time()
    registry = [_holder(CID.upper(), repo, now), _holder(CID, tmp_path / "other", now)]
    assert conversation_link.registry_holders(CID, [str(repo)], registry) == [registry[0]]


def test_a_finished_process_is_not_in_the_running_registry(tmp_path, monkeypatch):
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir()
    monkeypatch.setattr(transcript_locate, "_CLAUDE_SESSIONS_DIR", sessions_dir)
    me = {"sessionId": CID, "pid": os.getpid(), "startedAt": 0}
    (sessions_dir / "1.json").write_text(json.dumps(me), encoding="utf-8")
    # This process is running, but it did not start when the entry says.
    assert conversation_link.running_registry() == []
    import psutil
    me["startedAt"] = int(psutil.Process().create_time() * 1000)
    (sessions_dir / "1.json").write_text(json.dumps(me), encoding="utf-8")
    assert [r["sessionId"] for r in conversation_link.running_registry()] == [CID]


def test_offered_session_reads_one_conversation_of_any_age(projects, tmp_path):
    repo = tmp_path / "repo"
    path = _transcript(_folder(projects, repo), CID, repo)
    os.utime(path, (1, 1))
    found = resume_picker.offered_session(str(repo), CID)
    assert found["id"] == CID and found["title"] == "Plan the release"


def test_offered_session_refuses_print_mode_unknown_and_malformed(projects, tmp_path):
    repo = tmp_path / "repo"
    _transcript(_folder(projects, repo), CID, repo, entrypoint=resume_picker.PRINT_MODE_ENTRYPOINT)
    with pytest.raises(resume_picker.ResumeRefused):
        resume_picker.offered_session(str(repo), CID)
    with pytest.raises(resume_picker.ResumeRefused):
        resume_picker.offered_session(str(repo), "22222222-2222-3333-4444-555555555555")
    with pytest.raises(ValueError):
        resume_picker.offered_session(str(repo), "not-an-id")
