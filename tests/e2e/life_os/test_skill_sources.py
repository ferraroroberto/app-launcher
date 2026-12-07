"""A skill source beside Life OS: its card on the Life tab, and a launch with arguments.

Hermetic: the skills, the sources list and the launch POST are route-mocked, so
no agent starts. The launch answers a detached session, so no terminal opens.
"""

from __future__ import annotations

import json as _json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface
from tests.e2e.life_os._support import _mock_recap, _mock_skills, _open_life

pytestmark = pytest.mark.smoke

_SOURCES = {"sources": [{
    "id": "second", "label": "Second kit", "available": True,
    "skills": [
        {"id": "alpha-check", "name": "alpha-check", "command": "alpha-check",
         "description": "Checks a fictional model.", "icon": ""},
        {"id": "beta-report", "name": "beta-report", "command": "beta-report",
         "description": "Writes a fictional report.", "icon": ""},
    ],
}]}
_LAUNCH_URL = re.compile(r".*/api/skill-sources/second/skills/alpha-check/launch$")
_REFUSAL = "arguments cannot contain ';': a shell would read it as syntax"


def test_a_source_card_launches_its_skill_with_arguments(page: Page, base_url: str) -> None:
    posted: list = []
    answers = [
        (400, {"detail": _REFUSAL}),
        (200, {"launched": "alpha-check", "source": "second",
               "session": {"session_id": "x", "kind": "remote"}}),
    ]

    def _launch(route) -> None:
        posted.append(_json.loads(route.request.post_data))
        status, body = answers[min(len(posted), len(answers)) - 1]
        route.fulfill(status=status, content_type="application/json", body=_json.dumps(body))

    _mock_skills(page)
    _mock_recap(page)
    page.route(re.compile(r".*/api/skill-sources$"), lambda route: route.fulfill(
        status=200, content_type="application/json", body=_json.dumps(_SOURCES)))
    page.route(_LAUNCH_URL, _launch)
    _open_life(page, base_url)

    # The source has its own card; Life OS's own list is untouched.
    expect(page.locator("#lifeOsSources")).to_be_visible(timeout=5_000)
    card = page.locator("#lifeOsSources section[data-source='second']")
    expect(card).to_contain_text("Second kit")
    expect(card.locator("li.lifeos-source-item")).to_have_count(2)
    expect(page.locator("#lifeOsList li.lifeos-item")).to_have_count(2)
    surface(page, "lifeos.sources")

    # A refused line stays under its field with the sheet open ...
    page.locator("li.lifeos-source-item[data-id='second/alpha-check'] .action-row-main").click()
    sheet = page.locator("#lifeOsSourceLaunch")
    expect(sheet).to_be_visible()
    expect(page.locator("#lifeOsSourceLaunchTitle")).to_have_text("alpha-check")
    surface(page, "lifeos.source-launch")
    args = page.locator("#lifeOsSourceLaunchArgs")
    args.fill("a; b")
    page.locator("#lifeOsSourceLaunchStart").click()
    expect(page.locator("#lifeOsSourceLaunchError")).to_contain_text("arguments cannot contain")
    expect(sheet).to_be_visible()

    # ... and a good one is sent with the model, and closes the sheet.
    args.fill("orders --depth 2")
    page.locator("#lifeOsSourceLaunchStart").click()
    expect(sheet).not_to_be_visible()
    assert [p.get("args") for p in posted] == ["a; b", "orders --depth 2"]
    assert posted[1]["model"]
