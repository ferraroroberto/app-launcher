"""Compact and quit's sequencing against a fake session."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import List

import pytest

from app.webapp import compact_quit


def _line(**record) -> bytes:
    return (json.dumps(record) + "\n").encode()


_BOUNDARY = _line(type="system", subtype="compact_boundary", compactMetadata={"trigger": "manual"})
_AUTO = _line(type="system", subtype="compact_boundary", compactMetadata={"trigger": "auto"})
_CANCELED = _line(type="system", subtype="local_command",
                  content="<local-command-stderr>AbortError: Compaction canceled.</local-command-stderr>")


class _Session:
    """A transcript file and the calls the sequence makes on its session."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / "t.jsonl"
        # An earlier compaction must not read as this one finishing.
        self.path.write_bytes(_BOUNDARY)
        self.calls: List[str] = []
        self.gone = False

    def write(self, data: bytes) -> None:
        with self.path.open("ab") as fh:
            fh.write(data)

    async def send(self) -> dict:
        self.calls.append("compact")
        return {"submit_state": "confirmed"}

    async def alive(self) -> bool:
        return not self.gone

    async def quit(self) -> None:
        self.calls.append("quit")

    async def start(self, sid: str, timeout_s: float = 5.0) -> "asyncio.Task[None]":
        return await compact_quit.start(
            sid, self.path, send_compact=self.send, alive=self.alive,
            quit_session=self.quit, timeout_s=timeout_s, poll_s=0.01)


def test_quits_only_after_the_finish_signal(tmp_path: Path) -> None:
    async def run() -> None:
        session = _Session(tmp_path)
        task = await session.start("ok")
        session.write(_AUTO + _BOUNDARY[:20])
        await asyncio.sleep(0.1)
        assert session.calls == ["compact"]
        assert compact_quit.status("ok")["state"] == compact_quit.COMPACTING
        session.write(_BOUNDARY[20:])
        await asyncio.wait_for(task, 5)
        assert session.calls == ["compact", "quit"]
        assert compact_quit.status("ok") is None

    asyncio.run(run())


@pytest.mark.parametrize("record, timeout_s, reason", [
    (_CANCELED, 5.0, "Compaction canceled"),
    (b"", 0.05, "no sign it finished"),
], ids=["canceled", "timed-out"])
def test_a_failed_or_unfinished_compaction_leaves_the_session_running(
    tmp_path: Path, record: bytes, timeout_s: float, reason: str
) -> None:
    async def run() -> None:
        session = _Session(tmp_path)
        task = await session.start(reason, timeout_s)
        session.write(record)
        await asyncio.wait_for(task, 5)
        assert session.calls == ["compact"]
        entry = compact_quit.status(reason)
        assert entry["state"] == compact_quit.FAILED and reason in entry["reason"]
        assert not compact_quit.in_flight(reason)

    asyncio.run(run())


def test_a_session_stopped_meanwhile_is_dropped_quietly(tmp_path: Path) -> None:
    async def run() -> None:
        session = _Session(tmp_path)
        task = await session.start("gone")
        session.gone = True
        await asyncio.wait_for(task, 5)
        assert session.calls == ["compact"]
        assert compact_quit.status("gone") is None

    asyncio.run(run())
