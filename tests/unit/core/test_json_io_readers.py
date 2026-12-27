"""A store's own reader repeats a read that lands on a swap (#3473).

Windows refuses a read for the moment another thread or process replaces the
file. Each reader below tells "unreadable" apart from "missing" in its own way,
so it keeps its own error handling and reads through ``read_text_held``. The
refusal is injected rather than raced, so the overlap happens every time.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import pytest

NOW = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
STAMP = "2026-01-02T11:59:00+00:00"


def _seed(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _run_record(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from src.jobs.history.history import read_run

    _seed(tmp / "run.json", {"status": "success"})
    return read_run(tmp, {}, False).get("status")


def _run_merge(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from src.jobs.history.history import write_run_json

    run_dir = tmp / "job" / "20260101T000000"
    target = _seed(run_dir / "run.json", {"killed": True})
    write_run_json(run_dir, status="failed")
    return json.loads(target.read_bytes()).get("killed")


def _webhook(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from src.jobs.history.history import read_webhook_payload

    _seed(tmp / "_webhook.json", {"provider": "github"})
    return (read_webhook_payload(tmp) or {}).get("provider")


def _jobs(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from src.jobs.registry.config import load_jobs

    path = _seed(tmp / "jobs.json", {"jobs": [{"id": "a", "name": "A", "script_path": "a.py"}]})
    return [job.id for job in load_jobs(path).jobs]


def _apps(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from src.registry import load_registry

    path = _seed(tmp / "apps.json", {"scan_root": "root", "apps": []})
    return load_registry(path).scan_root


def _webapp_config(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from src.webapp_config import load_webapp_config

    path = _seed(tmp / "webapp_config.json", {"auth_token": "kept"})
    return load_webapp_config(path, apply_env_override=False).auth_token


def _chief_pointer(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from src.chief.pointer import read_chief_pointer

    transcript = _seed(tmp / "t.jsonl", {})
    path = _seed(tmp / "pointer.json", {
        "session_id": "sid", "seen_at": STAMP, "transcript_path": str(transcript),
    })
    return read_chief_pointer(path, now=NOW).get("session_id")


def _totals(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from src.progress.totals import _load

    path = _seed(tmp / "totals.json", {"repos": {"r": {}}})
    store, problem = _load(path)
    return list(store["repos"]), problem


def _heal_incidents(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from src.monitoring import heal_incidents

    row = {"at": STAMP, "trigger": "t", "health": "down", "failed_probes": 3}
    mp.setattr(heal_incidents, "STORE", _seed(tmp / "incidents.json", [row]))
    return [incident.at for incident in heal_incidents.load()]


def _voice_memory(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from src.voice_connector.standing.memory import notes

    path = _seed(tmp / "memory.json", {"notes": [{"id": "n", "text": "x", "created": 1}]})
    return [note["id"] for note in notes(path)]


def _state_reconcile(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from src.board.live.state_reconcile import _read_raw

    return _read_raw(_seed(tmp / "sessions-state.json", {"sid": {}}))


def _passkeys(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from src.auth.webauthn_gate import WebAuthnGate

    path = _seed(tmp / "devices.json", {"devices": [{"id": "d"}]})
    return [d["id"] for d in WebAuthnGate(path).load_devices()]


def _sessions_state(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from src.board.live.state import read_sessions_state

    path = _seed(tmp / "sessions-state.json", {"sid": {"updated_at": STAMP}})
    return list(read_sessions_state(path, now=NOW)["rows"])


def _active_issues(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from src.board.live.state import read_active_issues

    path = _seed(tmp / "active-issues.json", {})
    return read_active_issues(path, now=NOW)["available"]


def _rate_limits(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from src.board.live.state import read_rate_limits

    path = _seed(tmp / "rate-limits.json", {})
    return read_rate_limits(path, now=NOW)["available"]


def _context_filter(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from src.context_filter_state import read_mode

    path = _seed(tmp / "mode.json", {"mode": "off"})
    return read_mode(path)["mode"]


def _channel_profiles(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from src.launching.channel_profiles import load_channel_profiles

    return load_channel_profiles(_seed(tmp / "channel_profiles.json", {"profiles": []}))[1]


def _index_patch(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from src.life_os.index import _patch_conversation_index

    path = _seed(tmp / "index.json", [{"file": "a.md"}])
    return _patch_conversation_index(path, lambda rows: [])


def _index_entry(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from src.life_os.index import read_index_entry

    _seed(tmp / "index.json", [{"file": "a.md"}])
    return read_index_entry(tmp / "a.md")["index_json_row"]


def _index_route(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from app.webapp.routers.life_os.life_os_conversations import (
        _read_conversation_index,
    )

    return _read_conversation_index(_seed(tmp / "index.json", [{"file": "a.md"}]))


def _archived(tmp: Path, mp: pytest.MonkeyPatch) -> Any:
    from src.life_os.zombie_backup import MANIFEST_SUFFIX, list_archived

    folder = tmp / "2026-01-01" / "skill"
    _seed(folder / f"a.md{MANIFEST_SUFFIX}", {"title": "kept"})
    return [row["title"] for row in list_archived(tmp)]


@pytest.mark.parametrize(
    ("reader", "expected"),
    [
        (_run_record, "success"),
        (_run_merge, True),
        (_webhook, "github"),
        (_jobs, ["a"]),
        (_apps, "root"),
        (_webapp_config, "kept"),
        (_chief_pointer, "sid"),
        (_totals, (["r"], None)),
        (_heal_incidents, [STAMP]),
        (_voice_memory, ["n"]),
        (_state_reconcile, {"sid": {}}),
        (_passkeys, ["d"]),
        (_sessions_state, ["sid"]),
        (_active_issues, True),
        (_rate_limits, True),
        (_context_filter, "off"),
        (_channel_profiles, []),
        (_index_patch, True),
        (_index_entry, {"file": "a.md"}),
        (_index_route, [{"file": "a.md"}]),
        (_archived, ["kept"]),
    ],
    ids=lambda value: value.__name__.lstrip("_") if callable(value) else "",
)
def test_a_refused_read_is_repeated(
    reader: Callable[[Path, pytest.MonkeyPatch], Any],
    expected: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real, refused = Path.read_text, []

    def read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        if self.suffix == ".json" and tmp_path in self.parents and self not in refused:
            refused.append(self)
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr("time.sleep", lambda _s: None)

    assert reader(tmp_path, monkeypatch) == expected
    assert refused, "the reader never read its store, so nothing was proven"
