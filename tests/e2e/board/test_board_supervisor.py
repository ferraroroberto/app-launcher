"""Board: a supervised session part that is not ok leads PRs and jobs.

A flagged session host reads "needs you", counts toward the header's
"failing" and carries a copy button with the command that restarts it; a part
still inside its grace reads "down" and is not counted. Hermetic: the board is
mocked, and the server side is covered by tests/unit/sessions/test_supervisor.py.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.board._support import _board_payload, _mock_board, _open_board

pytestmark = pytest.mark.smoke

RECOVER = r".venv\Scripts\python.exe -m src.launching.ps_script scripts\restart-session-host.ps1 -Confirm"


def _part(part: str, title: str, part_state: str, reason: str, recover: str = "") -> dict:
    return {
        "kind": "part", "part": part, "title": title, "part_state": part_state,
        "state": "failed" if part_state == "flagged" else "unknown",
        "reason": reason, "recover": recover,
    }


def test_a_flagged_session_host_leads_prs_and_jobs_with_its_command(
    authed_page: Page, base_url: str
) -> None:
    payload = _board_payload()
    payload["columns"]["other"] = [
        _part("session-host", "Session host", "flagged", "not reachable (ConnectionError)", RECOVER),
        _part("channel-plugin:demo", "Channel bot demo: plugin server", "down",
              "restarted once automatically; waiting for its plugin server"),
    ]
    _mock_board(authed_page, payload)
    _open_board(authed_page, base_url)

    lane = authed_page.locator('.board-list[data-col="other"]')
    flagged = lane.locator("li.board-item-part.is-flagged")
    expect(flagged).to_contain_text("Session host")
    expect(flagged).to_contain_text("needs you")
    expect(flagged.locator(".board-part-copy")).to_have_count(1)
    down = lane.locator("li.board-item-part.is-down")
    expect(down).to_contain_text("down")
    expect(down.locator(".board-part-copy")).to_have_count(0)
    # Only the flagged part is a failure; the one in its restart is not counted.
    expect(authed_page.locator("#boardHeadStatus")).to_contain_text("1 failing")
