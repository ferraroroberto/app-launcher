"""An unconfirmed message to the chief is looked for in the chief's chat afterwards.

Through the real routes: the session-host's submit verdict is faked as
unverified and the chief's transcript is a file of the test's own. Synthetic
data only.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.webapp.routers.board import board_owner
from app.webapp.routers.sessions import session_transcript
from tests._pc_trust import treat_testclient_as_pc

CHIEF = {"session_id": "chief-1", "alive": True, "kind": "pty", "label": "chief"}
KEY = "chief-key-0001"
HEAD = "Answers from the Board (1 of 1):\n1. q → yes"


def _turn(text, *, ago_s=0, queued=False):
    """One transcript line carrying ``text`` as the chief records a typed message."""
    ts = (datetime.now(timezone.utc) - timedelta(seconds=ago_s)).isoformat()
    wrapped = f'<pasted_content id="x1">\n{text}\n</pasted_content id="x1">'
    if queued:
        body = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": wrapped}}
    else:
        body = {"type": "user", "message": {"role": "user", "content": wrapped}}
    return json.dumps({**body, "timestamp": ts}) + "\n"


def _append(path, line):
    with path.open("a", encoding="utf-8", newline="") as fh:
        fh.write(line)


@pytest.fixture
def sent_unverified(webapp_client, monkeypatch, tmp_path, held_answer_jobs):
    """A chief message typed but not confirmed; yields the client, its transcript and the sends."""
    treat_testclient_as_pc(monkeypatch)
    chat = tmp_path / "chief.jsonl"
    # The same words from before the send must never vouch for it.
    chat.write_text(_turn(HEAD, ago_s=3600), encoding="utf-8")
    sends: list = []

    async def live(_cfg):
        return [CHIEF], {"rows": {}}, None

    def send(_port, _sid, text, _submit):
        sends.append(text)
        return {"submit_state": "unconfirmed", "reason": "unverified"}

    monkeypatch.setattr(board_owner, "_live_sessions_with_chief_label", live)
    monkeypatch.setattr(board_owner.session_client, "send_input", send)
    monkeypatch.setattr(session_transcript, "_resolve_path", lambda *_a: (chat, "row"))
    client, app, _ = webapp_client
    assert client.post("/api/board/answers", json={"chief": {"key": KEY, "head": HEAD}}).status_code == 200
    asyncio.run(board_owner._run_jobs(app, held_answer_jobs))
    return SimpleNamespace(client=client, chat=chat, sends=sends)


def _row(client):
    return next((j for j in client.get("/api/board").json()["answer_jobs"] if j["key"] == KEY), None)


@pytest.mark.parametrize("queued", [False, True])
def test_a_message_found_in_the_chief_chat_shows_done_on_the_next_board_read(sent_unverified, queued):
    s = sent_unverified
    assert _row(s.client)["state"] == "unconfirmed"
    # Half a line is a write still under way: it is read again once complete.
    line = _turn(HEAD, queued=queued)
    _append(s.chat, line[:40])
    assert _row(s.client)["state"] == "unconfirmed"
    _append(s.chat, line[40:])
    row = _row(s.client)
    assert (row["state"], row["detail"], row["reason"]) == ("done", "chief told", "")
    assert "sent" not in row and len(s.sends) == 1


def test_a_message_that_never_lands_stays_unconfirmed_can_be_dismissed_and_is_never_resent(
    sent_unverified, monkeypatch,
):
    from src.board import chief_receipt
    s = sent_unverified
    dismiss = f"/api/board/answers/{KEY}/dismiss"
    _append(s.chat, _turn("another message"))
    assert not _row(s.client).get("dismissible")
    assert s.client.post(dismiss).status_code == 409
    monkeypatch.setattr(chief_receipt, "CHECK_WINDOW_S", 0)
    row = _row(s.client)
    assert row["state"] == "unconfirmed" and row["dismissible"] is True
    assert "chief's chat" in row["reason"]
    assert s.client.post(dismiss).status_code == 200
    assert _row(s.client) is None
    assert s.client.post(dismiss).status_code == 404
    assert len(s.sends) == 1


def test_a_chief_that_moved_to_a_new_transcript_is_read_there(sent_unverified, monkeypatch, tmp_path):
    s = sent_unverified
    newer = tmp_path / "chief-after-clear.jsonl"
    newer.write_text(_turn(HEAD), encoding="utf-8")
    monkeypatch.setattr(session_transcript, "_resolve_path", lambda *_a: (newer, "row"))
    from app.webapp.routers.board import board as board_router
    monkeypatch.setattr(board_router, "read_live_sessions", lambda _port: ([CHIEF], None))
    _row(s.client)  # reads the old file to its end, then turns to the new one
    assert _row(s.client)["state"] == "done"


def test_one_turn_never_vouches_for_an_earlier_identical_send(tmp_path):
    from src.board import chief_receipt
    from src.board.cards import answer_jobs
    chat = tmp_path / "chief.jsonl"
    chat.write_text("", encoding="utf-8")
    now = datetime.now(timezone.utc).timestamp()
    for key, ago in (("first-send-01", 600), ("second-send-1", 60)):
        answer_jobs.accept([{"key": key, "kind": answer_jobs.CHIEF_SEND, "label": "chief", "payload": {}}])
        chief_receipt.note_sending(key, "same words", chat, "claude", now=now - ago)
        answer_jobs.update(key, answer_jobs.UNCONFIRMED)
    _append(chat, _turn("same words", ago_s=50))
    chief_receipt.recheck(None, "claude")
    assert [j["state"] for j in answer_jobs.snapshot()] == ["unconfirmed", "done"]


def test_a_send_with_no_record_of_what_was_typed_says_so_and_can_be_dismissed():
    from src.board import chief_receipt
    from src.board.cards import answer_jobs
    answer_jobs.accept([{"key": "old-send-0001", "kind": answer_jobs.CHIEF_SEND, "label": "chief", "payload": {}}])
    sent_at = datetime.now(timezone.utc).timestamp() - chief_receipt.CHECK_WINDOW_S
    answer_jobs.update("old-send-0001", answer_jobs.UNCONFIRMED, now=sent_at)
    chief_receipt.recheck(None, "claude")
    (job,) = answer_jobs.chief_sends()
    assert job["state"] == "unconfirmed" and job["dismissible"] and "nothing was kept" in job["reason"]
