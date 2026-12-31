"""GET /api/board/next-to-start: the chief is named apart from the lanes, and an unread session list is unknown."""

from __future__ import annotations

import pytest

from app.webapp.routers.board import board_next


@pytest.mark.parametrize("host_error, state", [(None, "ok"), ("refused", "unknown")])
def test_the_route_serves_one_reading_until_it_is_due(webapp_client, monkeypatch, host_error, state):
    asked = []

    def live(_port):
        chief = {"session_id": "c1", "label": "chief", "alive": True, "kind": "pty", "project_dir": "C:/x/fleet-config"}
        return ([] if host_error else [chief]), host_error

    def read(_cfg, chief_sid, cards):
        asked.append((chief_sid, [card["session_id"] for card in cards]))
        return {"state": "ok", "summary": "s", "empty": "e", "rows": []}

    monkeypatch.setattr(board_next, "read_live_sessions", live)
    monkeypatch.setattr(board_next.next_start, "read", read)
    client = webapp_client[0] if isinstance(webapp_client, tuple) else webapp_client
    answers = [client.get("/api/board/next-to-start").json() for _ in range(2)]

    assert [answer["state"] for answer in answers] == [state, state]
    assert asked == ([] if host_error else [("c1", ["c1"])])
