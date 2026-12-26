"""``atomic_write_json``'s temp-file contract (#1003).

The helper writes a sibling ``<name><suffix>.tmp`` and ``os.replace``s it
over the target, so a reader never sees a half-written file. It had no
direct tests at all, despite eleven modules writing their JSON through it.

The defect these pin: a write that failed **after** the temp file landed
left it behind. Only one of the eleven call sites cleaned that up
(``context_filter_state.write_mode``), and it did so by re-deriving this
helper's own private temp-file name — so every other site leaked, and the
one that didn't was coupled to an implementation detail.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src import _json_io
from src._json_io import atomic_write_json, read_json_or

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent


def _tmp_siblings(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p.name.endswith(".tmp"))


def test_writes_payload_and_leaves_no_temp_file(tmp_path):
    target = tmp_path / "state.json"
    atomic_write_json(target, {"mode": "on"})
    assert json.loads(target.read_text(encoding="utf-8")) == {"mode": "on"}
    assert _tmp_siblings(tmp_path) == []


def _force_replace_failure(tmp_path: Path) -> Path:
    """A target the ``os.replace`` swap cannot overwrite.

    Replacing a non-empty directory with a file is refused *after* the temp
    file is already on disk — the same shape as a target held open by
    another process on Windows, which is the realistic trigger.
    """
    target = tmp_path / "state.json"
    target.mkdir()
    (target / "occupied").write_text("x", encoding="utf-8")
    return target


def test_failed_swap_leaves_no_orphaned_temp_file(tmp_path):
    """The leak itself. Proven by observing the stray file, not by reading
    the code: pre-fix this directory is left holding ``state.json.tmp``."""
    target = _force_replace_failure(tmp_path)
    with pytest.raises(OSError):
        atomic_write_json(target, {"mode": "on"})
    assert _tmp_siblings(tmp_path) == [], (
        "a failed swap left an orphaned temp file behind (#1003)"
    )


def test_cleanup_does_not_mask_the_original_error(tmp_path):
    """The ``finally`` must not swallow or replace the real failure — a
    silent success here would be worse than the leak."""
    target = _force_replace_failure(tmp_path)
    with pytest.raises(OSError):
        atomic_write_json(target, {"mode": "on"})


def test_unserializable_payload_never_creates_a_temp_file(tmp_path):
    """Boundary worth recording: ``json.dumps`` runs before ``write_text``
    opens anything, so a serialization failure leaks nothing either way.
    The leak closed above is specifically the post-write one."""
    target = tmp_path / "state.json"
    with pytest.raises(TypeError):
        atomic_write_json(target, {"bad": object()})
    assert _tmp_siblings(tmp_path) == []
    assert not target.exists()


def test_no_module_re_derives_the_private_temp_name():
    """Partial adoption is this helper's failure mode (#1003).

    The cleanup is only correct everywhere if every writer goes *through*
    the helper. A module that re-derives ``path.with_suffix(suffix +
    ".tmp")`` has coupled itself to a private detail and will drift — which
    is exactly how one call site ended up cleaning up and ten did not.
    """
    offenders = []
    for path in sorted(_REPO_ROOT.glob("src/*.py")) + sorted(
        _REPO_ROOT.glob("app/**/*.py")
    ):
        if path.name == "_json_io.py":
            continue
        text = path.read_text(encoding="utf-8")
        if '".tmp"' in text and "with_suffix" in text:
            offenders.append(path.relative_to(_REPO_ROOT).as_posix())
    assert not offenders, (
        "these re-derive atomic_write_json's private temp-file name instead "
        "of letting the helper own it: " + ", ".join(offenders)
    )


def test_a_locked_write_creates_its_folder_without_msvcrt(tmp_path, monkeypatch):
    """The non-Windows path still gets the run folder the atomic write needs."""
    from src.jobs.history.history import write_run_json

    monkeypatch.setattr(_json_io, "msvcrt", None)
    run_dir = tmp_path / "runs" / "backup" / "20260101T000010"

    write_run_json(run_dir, run_id="20260101T000010", status="queued")

    assert json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["status"] == "queued"


def _held_reads(monkeypatch, refusals: int) -> None:
    """The next ``refusals`` reads fail as one that lands on a swap does."""
    real, calls = Path.read_text, [0]

    def read_text(self, *args, **kwargs):
        calls[0] += 1
        if calls[0] <= refusals:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)


def test_a_read_that_lands_on_a_swap_is_repeated(tmp_path, monkeypatch):
    """Windows refuses the read for the moment of the swap; that is not "nothing saved"."""
    target = tmp_path / "state.json"
    atomic_write_json(target, {"mode": "on"})
    monkeypatch.setattr("time.sleep", lambda _s: None)
    _held_reads(monkeypatch, 2)
    assert read_json_or(target, {}, "state", expect=dict) == {"mode": "on"}


def test_a_read_refused_for_good_gives_up_and_warns(tmp_path, monkeypatch, caplog):
    target = tmp_path / "state.json"
    atomic_write_json(target, {"mode": "on"})
    slept: list[float] = []
    monkeypatch.setattr("time.sleep", slept.append)
    _held_reads(monkeypatch, 10_000)
    assert read_json_or(target, {}, "state", expect=dict) == {}
    assert "state unreadable: PermissionError" in caplog.text
    assert 0 < sum(slept) < 0.5


def test_a_missing_file_is_not_waited_for(tmp_path, monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr("time.sleep", slept.append)
    assert read_json_or(tmp_path / "none.json", {}, "state") == {}
    assert slept == []


def test_a_write_waits_out_a_reader_that_has_the_file_open(tmp_path, monkeypatch):
    """Windows refuses to replace an open file; the reader closes it a moment later."""
    target = tmp_path / "state.json"
    atomic_write_json(target, {"mode": "off"})
    with target.open("rb") as reader:
        monkeypatch.setattr("time.sleep", lambda _s: reader.close())
        atomic_write_json(target, {"mode": "on"})
    assert json.loads(target.read_text(encoding="utf-8")) == {"mode": "on"}
    assert _tmp_siblings(tmp_path) == []
