"""Which sessions a running Life conversation's Stop may end."""

from __future__ import annotations

from types import SimpleNamespace

from src import board
from src.life_os import delete

_A = "aaaaaaaa-0000-4000-8000-000000000001"
_B = "bbbbbbbb-0000-4000-8000-000000000002"


def _session(sid: str, resumed: str = "") -> dict:
    return {"session_id": sid, "alive": True, "flags": f"--resume {resumed}" if resumed else ""}


def test_a_session_that_moved_on_is_not_stoppable_for_the_conversation_it_left(
    monkeypatch, tmp_path
):
    claims = {"moved": _B, "stayed": _A}
    monkeypatch.setattr(board, "read_sessions_state", lambda _path: {"rows": {}})
    monkeypatch.setattr(board, "state_sid_for_session", lambda _live, _rows, sid: claims.get(sid))
    cfg = SimpleNamespace(sessions_state_file=str(tmp_path / "state.json"))
    sessions = [_session("moved", resumed=_A), _session("stayed"), _session("fresh", resumed=_A)]

    groups = delete.group_by_conversation(cfg, sessions)
    owned = delete.stoppable_sessions(cfg, sessions, groups)

    # Still attached to both (Delete must refuse), stoppable only where it is now.
    assert [s["session_id"] for s in groups[_A]] == ["moved", "stayed", "fresh"]
    assert owned == {_A: ["stayed", "fresh"], _B: ["moved"]}
