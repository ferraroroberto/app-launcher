"""The fleet chief leaves the Board's lanes and every waiting count, like a Telegram session.

The chief is a managed session: its conversation lives in the Board chat bar, so an idle
chief card or a "needs you" tally for it is noise. The Coding tab keeps its row. With the
``hide_channel_sessions`` setting off it renders as before. Hermetic: the Board, the
session list and the config are route-mocked, with fictional sessions.
"""

from __future__ import annotations

import copy
import json
import re
import time

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.board._chief_support import (
    _WORKER_CARD,
    _board_payload,
    _mock_board,
    _open_board,
    _show_managed_sessions,
)

pytestmark = pytest.mark.smoke

_NOW = int(time.time())


def _session(sid: str, label: str, name: str, column: str, status: str) -> dict:
    return {"session_id": sid, "kind": "pty", "agent": "claude", "label": label,
            "project_dir": "E:/work/" + name, "name": name, "flags": "",
            "started_at": _NOW - 600, "alive": True, "rows": 40, "cols": 120,
            "live_title": "", "prompt_title": name + " title", "manual_title": "",
            "output_chars": 10, "board_column": column, "board_status": status}


# The chief is routed into Claude's turn by the server, but a stale session-host list can
# still hand the client one in Your turn: the filter must not rely on the lane.
_SESSIONS = [
    _session("s-chief", "chief", "chief", "your_turn", "awaiting-input"),
    _session("s-work", "", "life-os", "claude_turn", "working"),
]


def _mock(page: Page, *, hidden: bool) -> None:
    _mock_board(page, _board_payload(with_chief=True))
    page.route(re.compile(r".*/api/claude-code/sessions$"), lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"sessions": _SESSIONS})))
    if hidden:
        # Registered after _mock_board's own route, so this one wins.
        page.route(re.compile(r".*/api/config$"), _hide_managed_sessions)
    else:
        page.route(re.compile(r".*/api/config$"), _show_managed_sessions)


def _hide_managed_sessions(route) -> None:
    """GET /api/config with ``hide_channel_sessions`` on, whatever the box's own file says."""
    resp = route.fetch()
    body = resp.json()
    body["hide_channel_sessions"] = True
    route.fulfill(response=resp, json=body)


def _lane(sid: str, name: str, agent: str, model: str | None, *, neon: bool) -> dict:
    """A worker card the server has stamped with its agent, model and Neon flag."""
    card = copy.deepcopy(_WORKER_CARD)
    card.update({"session_id": sid, "name": name, "project": name, "agent": agent,
                 "model": model, "neon": neon})
    return card


def _assert_lanes_name_their_agent_and_neon(authed_page: Page, base_url: str) -> None:
    """Every lane card names its agent and model; the header counts the lanes on Neon."""
    payload = _board_payload(with_chief=False)
    payload["columns"]["claude_turn"] = [
        _lane("s-neon", "alpha", "antigravity", "Gemini 4 Neon", neon=True),
        _lane("s-opus", "beta", "claude", "Opus", neon=False),
        _lane("s-plain", "gamma", "claude", None, neon=False),
    ]
    _mock_board(authed_page, payload)
    authed_page.route(re.compile(r".*/api/config$"), _hide_managed_sessions)
    _open_board(authed_page, base_url)
    chip = lambda sid: authed_page.locator(  # noqa: E731
        f'li.board-item[data-session-id="{sid}"] .board-model-chip')
    expect(chip("s-neon")).to_have_text("Neon")
    expect(chip("s-neon")).to_have_attribute("title", re.compile(r"Antigravity.*Gemini 4 Neon"))
    expect(chip("s-neon")).to_have_attribute("data-tone", "accent")
    expect(chip("s-opus")).to_contain_text("Opus")
    expect(chip("s-opus")).to_have_attribute("data-tone", "neutral")
    # A lane on its agent's default model names the agent.
    expect(chip("s-plain")).to_have_text("Claude")
    expect(authed_page.locator("#boardHeadStatus")).to_contain_text("1 of 3 on Neon")
    # On a phone the ellipsis may cut what follows the Neon count, never the count.
    authed_page.set_viewport_size({"width": 390, "height": 844})
    authed_page.wait_for_function(
        """() => {
            const el = document.getElementById('boardHeadStatus');
            const range = document.createRange();
            range.setStart(el.firstChild, 0);
            range.setEnd(el.firstChild, el.textContent.indexOf('on Neon') + 'on Neon'.length);
            return range.getBoundingClientRect().right <= el.getBoundingClientRect().right + 0.5;
        }"""
    )


def _external_card(name: str, *, job_run: bool) -> dict:
    return {"session_id": None, "kind": "external", "agent": "claude",
            "project_dir": "E:/work/" + name, "name": name, "alive": None,
            "started_at": None, "live_title": "", "prompt_title": "", "manual_title": "",
            "project": name, "status": "awaiting-input", "age_seconds": 120,
            "job_run": job_run}


def test_chief_and_job_runs_leave_the_lanes_and_the_setting_brings_the_chief_back(
    authed_page: Page, base_url: str
) -> None:
    """One page, three server answers in turn: the chief hidden, a job run's
    session hidden beside an ordinary external one, then the setting off."""
    _mock(authed_page, hidden=True)
    _open_board(authed_page, base_url)

    expect(authed_page.locator('.board-list[data-col="claude_turn"] li.board-item')
           .filter(has_text="life-os")).to_have_count(1)
    expect(authed_page.locator("li.board-item-chief")).to_have_count(0)
    # One worker: the header counts it, not the chief; nothing waits on the owner.
    expect(authed_page.locator("#boardHeadStatus")).to_contain_text("1 session")
    expect(authed_page.locator("#tabBoard .tab-badge")).to_have_count(0)

    # The Coding tab keeps the chief's row, and it does not claim to need you.
    authed_page.locator("#tabClaude").click()
    row = authed_page.locator('#sessionsList li[data-session-id="s-chief"]')
    expect(row).to_have_count(1)
    expect(row.locator(".session-attention")).to_have_count(0)

    # A job run's session leaves the lanes and the count like the chief does.
    payload = _board_payload(with_chief=False)
    payload["columns"]["your_turn"] = [
        _external_card("weekly-cleanup", job_run=True),
        _external_card("scratch-repo", job_run=False),
    ]
    _mock_board(authed_page, payload)
    # _mock_board's side routes serve the setting off again: put it back on.
    authed_page.route(re.compile(r".*/api/config$"), _hide_managed_sessions)
    _open_board(authed_page, base_url)
    lanes = authed_page.locator("li.board-item")
    expect(lanes.filter(has_text="scratch-repo")).to_have_count(1)
    expect(lanes.filter(has_text="weekly-cleanup")).to_have_count(0)
    # Only the ordinary external card waits on the owner; the job run is not counted.
    expect(authed_page.locator("#boardHeadStatus")).to_contain_text("1 needs you")
    expect(authed_page.locator("#tabBoard .tab-badge")).to_have_text("1")

    # Claude's turn counts the sessions at work: a finished one folds into the
    # shut Finished group under the lane, outside the count.
    payload = _board_payload(with_chief=False)
    payload["columns"]["claude_turn"] += [
        {**_external_card("done-repo", job_run=False), "status": "idle-finished",
         "finished": True, "age_seconds": 30000},
        {**_external_card("old-idle", job_run=False), "status": "idle",
         "finished": True, "age_seconds": 40000},
    ]
    _mock_board(authed_page, payload)
    authed_page.route(re.compile(r".*/api/config$"), _hide_managed_sessions)
    _open_board(authed_page, base_url)
    lane = authed_page.locator('.board-list[data-col="claude_turn"] li.board-item')
    expect(lane).to_have_count(1)
    expect(authed_page.locator("#boardColClaude > summary .board-count")).to_have_text("1")
    group = authed_page.locator("details.board-finished")
    expect(group.locator(".board-finished-count")).to_have_text("2")
    expect(group).not_to_have_attribute("open", "")
    finished = group.locator("li.board-item")
    expect(finished).to_have_count(2)
    expect(finished.first).not_to_be_visible()
    group.locator("summary").click()
    expect(finished.filter(has_text="done-repo")).to_be_visible()

    # With the setting off the chief is back on the Board.
    _mock(authed_page, hidden=False)
    _open_board(authed_page, base_url)
    expect(authed_page.locator("li.board-item-chief")).to_have_count(1)
    expect(authed_page.locator("#boardHeadStatus")).to_contain_text("2 sessions")

    _assert_lanes_name_their_agent_and_neon(authed_page, base_url)
