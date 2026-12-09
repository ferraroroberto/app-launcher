"""The ``"copilot"`` history source reads captures against a synthetic Copilot session folder."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.skill_repo import copilot_history, history
from src.skill_repo.copilot_history import CopilotHistory

SID = "0b1c2d3e-4f50-4a6b-8c7d-9e0f1a2b3c4d"


def _session(state: Path, sid: str = SID, yaml_id: str = "") -> None:
    folder = state / sid
    folder.mkdir(parents=True)
    (folder / "workspace.yaml").write_text(f"id: {yaml_id or sid}\ncwd: /work\n", encoding="utf-8")
    (folder / "events.jsonl").write_text("{}\n", encoding="utf-8")


def _capture(tmp_path: Path, header: str, body: str = "**You**: hi\n\n**Copilot**: hello\n") -> Path:
    path = tmp_path / "2026-12-01-a.md"
    path.write_text((header + "\n" if header else "") + body, encoding="utf-8")
    return path


def _header(sid: str = SID, agent: str = "copilot") -> str:
    return f'<!-- capture sid="{sid}" agent="{agent}" updated="2026-12-01T10:00:00Z" key="k1" -->'


def test_the_source_is_registered_by_name_and_opens_with_a_state_dir(tmp_path: Path) -> None:
    source = history.open_source("copilot", state_dir=tmp_path)
    assert isinstance(source, CopilotHistory)
    assert isinstance(history.open_source("copilot"), CopilotHistory)


def test_a_capture_with_a_matching_session_folder_is_native_and_carries_its_identity(tmp_path: Path) -> None:
    state = tmp_path / "session-state"
    _session(state)
    path = _capture(tmp_path, _header())
    [item] = CopilotHistory(state).read([path])
    assert item["readable"] and item["native"] and item["reason"] == ""
    assert (item["agent"], item["sid"]) == ("copilot", SID)
    assert item["body"] == "**You**: hi\n\n**Copilot**: hello"
    assert item["provenance"] == {"key": "k1"}
    assert len(item["revision"]) == 64 and not item["oversized"]


def test_without_a_state_dir_the_header_alone_establishes_identity(tmp_path: Path) -> None:
    [item] = CopilotHistory().read([_capture(tmp_path, _header())])
    assert item["native"] and item["sid"] == SID


@pytest.mark.parametrize(("header", "reason"), [
    ("", copilot_history.REASON_NO_HEADER),
    (_header(agent="claude"), copilot_history.REASON_OTHER_HARNESS),
    (_header(sid="../../etc"), copilot_history.REASON_BAD_SID),
    (_header(sid=""), copilot_history.REASON_BAD_SID),
])
def test_a_capture_whose_identity_cannot_be_established_says_why_and_is_not_native(
        tmp_path: Path, header: str, reason: str) -> None:
    [item] = CopilotHistory(tmp_path).read([_capture(tmp_path, header)])
    assert item["readable"] and not item["native"] and item["reason"] == reason
    assert "hello" in item["body"]


def test_a_capture_with_no_session_folder_or_a_folder_for_another_id_is_not_native(tmp_path: Path) -> None:
    state = tmp_path / "session-state"
    state.mkdir()
    path = _capture(tmp_path, _header())
    [missing] = CopilotHistory(state).read([path])
    assert not missing["native"] and missing["reason"] == copilot_history.REASON_NO_FOLDER
    _session(state, yaml_id="ffffffff-ffff-4fff-8fff-ffffffffffff")
    [mismatch] = CopilotHistory(state).read([path])
    assert not mismatch["native"] and mismatch["reason"] == copilot_history.REASON_FOLDER_MISMATCH


def test_a_header_quoted_in_the_body_is_not_identity(tmp_path: Path) -> None:
    body = "line\n" * 8 + _header() + "\n"
    [item] = CopilotHistory().read([_capture(tmp_path, "", body)])
    assert not item["native"] and item["reason"] == copilot_history.REASON_NO_HEADER


def test_a_missing_file_a_refused_path_and_bad_bytes_each_report_a_reason(tmp_path: Path) -> None:
    bad = tmp_path / "bad.md"
    bad.write_bytes(b"\xff\xfe\x00bad")
    results = CopilotHistory().read([tmp_path / "gone.md", None, None, bad],
                                    ["", "Not a conversation.", "", ""])
    assert [r["readable"] for r in results] == [False, False, False, False]
    assert [r["reason"] for r in results] == [
        copilot_history.REASON_MISSING, "Not a conversation.",
        copilot_history.REASON_OUTSIDE, copilot_history.REASON_ENCODING]


def test_an_oversized_capture_keeps_its_identity_and_revision_but_no_body(tmp_path: Path) -> None:
    path = _capture(tmp_path, _header(), "x" * (copilot_history.MAX_CAPTURE_BYTES + 10))
    [item] = CopilotHistory().read([path])
    assert item["oversized"] and item["native"] and "body" not in item
    assert len(item["revision"]) == 64
