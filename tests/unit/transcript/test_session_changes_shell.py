"""Changed files lists what a shell command removed or moved (#3256).

``rm``, ``git rm``, ``mv`` and ``git mv`` never reach an agent's edit steps, so
the fold reads them off the recorded command. Every path and id is synthetic.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from src.session_view.reading.changes import changed_files, file_steps
from src.session_view.reading.shell_changes import file_ops


def _jsonl(path: Path, lines: List[Dict[str, Any]]) -> Path:
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")
    return path


def _bash(tid: str, command: str, *, error: bool = False) -> List[Dict[str, Any]]:
    block: Dict[str, Any] = {"type": "tool_result", "tool_use_id": tid, "content": "ok"}
    if error:
        block["is_error"] = True
    return [
        {"type": "assistant", "timestamp": "2026-09-30T10:00:01Z", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": tid, "name": "Bash", "input": {"command": command}}]}},
        {"type": "user", "timestamp": "2026-09-30T10:00:02Z",
         "message": {"role": "user", "content": [block]}, "toolUseResult": {"stdout": ""}},
    ]


def _fold(tmp_path: Path, *commands: str, errors: tuple = (), present: tuple = ()) -> Dict[str, Any]:
    project = tmp_path / "proj"
    project.mkdir(exist_ok=True)
    for name in present:     # a moved file sits at its destination
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text("x\n", encoding="utf-8")
    lines: List[Dict[str, Any]] = []
    for i, command in enumerate(commands):
        lines += _bash(f"t{i}", command, error=i in errors)
    return changed_files(_jsonl(tmp_path / "t.jsonl", lines), str(project))


def test_rm_and_git_rm_list_the_file_as_deleted_via_the_command(tmp_path):
    out = _fold(tmp_path, "rm -f old.txt", "git rm src/a.py && cd docs && rm -rf b.md")
    rows = {r["path"]: r for r in out["files"]}
    assert {p: (r["status"], r["via"]) for p, r in rows.items()} == {
        "old.txt": ("D", "rm"), "src/a.py": ("D", "git rm"), "docs/b.md": ("D", "rm"),
    }
    assert out["unsure"] is False


def test_git_mv_lists_the_destination_as_renamed_from_the_source(tmp_path):
    out = _fold(tmp_path, "git mv a.py pkg/b.py", present=("pkg/b.py",))
    (row,) = out["files"]
    assert (row["path"], row["status"], row["old_path"], row["via"]) == ("pkg/b.py", "R", "a.py", "git mv")


def test_a_failed_command_and_a_file_outside_the_project_list_nothing(tmp_path):
    out = _fold(tmp_path, "rm gone.txt", "rm /tmp/scratch.txt", errors=(0,))
    assert out["files"] == [] and out["unsure"] is False


@pytest.mark.parametrize("command", ["rm *.log", "ls | xargs rm", "cd $WORK && rm x", "find . -name x -delete"])
def test_a_command_the_fold_cannot_name_says_so(tmp_path, command):
    out = _fold(tmp_path, command)
    assert out["files"] == [] and out["unsure"] is True


def test_a_command_row_opens_as_a_deleted_step_with_its_hint(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    path = _jsonl(tmp_path / "t.jsonl", _bash("t0", "git rm old.txt"))
    key = changed_files(path, str(project))["files"][0]["key"]
    steps = file_steps(path, key, project_dir=str(project))
    assert steps is not None
    assert [(s["deleted"], s["via"]) for s in steps["steps"]] == [(True, "git rm")]


def test_a_later_edit_of_a_removed_file_is_modified_again(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    (project / "a.txt").write_text("x\n", encoding="utf-8")
    edit = {"type": "user", "timestamp": "2026-09-30T10:00:03Z", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "e1", "content": "ok"}]},
        "toolUseResult": {"filePath": str(project / "a.txt"), "structuredPatch": [
            {"oldStart": 1, "oldLines": 0, "newStart": 1, "newLines": 1, "lines": ["+x"]}]}}
    path = _jsonl(tmp_path / "t.jsonl", _bash("t0", "rm a.txt") + [edit])
    (row,) = changed_files(path, str(project))["files"]
    assert row["status"] == "M" and "via" not in row


def test_a_pi_run_step_is_read_the_same_way(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    (project / "y.md").write_text("x\n", encoding="utf-8")
    call = {"type": "message", "id": "a1", "timestamp": "2026-09-30T10:00:01.000Z", "message": {
        "role": "assistant", "content": [
            {"type": "toolCall", "id": "t1", "name": "bash", "arguments": {"command": "git mv x.md y.md"}}]}}
    result = {"type": "message", "id": "r1", "timestamp": "2026-09-30T10:00:02.000Z", "message": {
        "role": "toolResult", "toolCallId": "t1", "isError": False, "content": [{"type": "text", "text": "ok"}]}}
    (row,) = changed_files(_jsonl(tmp_path / "pi.jsonl", [call, result]), str(project), "pi")["files"]
    assert (row["path"], row["status"], row["old_path"]) == ("y.md", "R", "x.md")


def test_parser_reads_a_windows_project_and_git_bash_paths():
    ops, unsure = file_ops("rm '/c/proj/z.txt' 2>&1; mv a b", "C:\\proj")
    assert [(o.via, o.src, o.dest) for o in ops] == [
        ("rm", "C:/proj/z.txt", None), ("mv", "C:/proj/a", "C:/proj/b")]
    assert unsure is False
