"""Boot reads only the tab on screen.

A boot on the Coding tab sends no Life OS read before boot is done (the load
timing row is its mark): the Life tab reads its skills when it opens, showing
its loading state, and Settings reads the Telegram profiles when it opens. A
boot on the Life tab still reads them, and reads no git status until Coding
opens. The ``?convo=`` link's own read is pinned in
``test_life_os_conversations.py``. Real clock: the fake one stubs
``performance``, so boot would send no load row under it.
"""

from __future__ import annotations

import json as _json
import re

from playwright.sync_api import Page, expect

from tests.e2e.life_os._support import _FAKE_SKILLS

_LIFE_OS_READ = re.compile(r"/api/life-os/(skills|channels)(\?|$)")  # term-app-exempt: the Life OS API path
_SKILLS_URL = re.compile(r".*/api/life-os/skills(\?.*)?$")  # term-app-exempt: the Life OS API path
_CHANNELS_URL = re.compile(r".*/api/life-os/channels$")  # term-app-exempt: the Life OS API path
_GIT_READ = re.compile(r"/api/claude-code/git-status(\?|$)")
_SENTINEL = re.compile(r".*/__requests_seen$")

_CHANNELS = {
    "profiles": [
        {"id": "health", "label": "Health", "skill": "journal-daily",
         "skill_found": True, "env_present": True, "running": False,
         "session_id": ""},
    ],
    "problems": [],
    "setup": {"file_present": True, "life_os_found": True, "bun": True,
              "plugin": True, "skills": []},
}

# A hidden page sends its queued timing rows at once; visible again after.
_FLUSH_TIMINGS = """() => {
  for (const state of ['hidden', 'visible']) {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
    document.dispatchEvent(new Event('visibilitychange'));
  }
}"""


def _record(page: Page) -> list[str]:
    """Every request path, in order; the load timing row as ``LOAD``."""
    seen: list[str] = []

    def _timings(route) -> None:
        rows = _json.loads(route.request.post_data or "{}").get("rows", [])
        if any(row.get("kind") == "load" for row in rows):
            seen.append("LOAD")
        route.fulfill(status=200, content_type="application/json", body='{"accepted": 1}')

    page.route(re.compile(r".*/api/perf/timings$"), _timings)
    page.route(_SENTINEL, lambda route: route.fulfill(status=204))
    page.on("request", lambda req: seen.append(req.url))
    page.route(_CHANNELS_URL, lambda route: route.fulfill(
        status=200, content_type="application/json", body=_json.dumps(_CHANNELS)))
    return seen


def _settle(page: Page) -> None:
    """Return once the route handlers have seen every request sent so far."""
    page.evaluate("() => fetch('/__requests_seen').then(() => undefined)")


def _before_boot_done(page: Page, seen: list[str]) -> list[str]:
    """The requests sent before boot's load row, which boot queues the moment
    its fetches settle (the network going idle)."""
    page.wait_for_load_state("networkidle")
    page.evaluate(_FLUSH_TIMINGS)
    _settle(page)
    assert "LOAD" in seen, f"boot sent no load row: {seen!r}"
    return seen[:seen.index("LOAD")]


def test_coding_boot_reads_life_os_only_when_its_tab_opens(
    authed_page: Page, base_url: str
) -> None:
    page = authed_page
    seen = _record(page)
    held: list = []
    page.route(_SKILLS_URL, lambda route: held.append(route))
    page.goto(f"{base_url}/", wait_until="domcontentloaded")

    before = _before_boot_done(page, seen)
    assert not [u for u in before if _LIFE_OS_READ.search(u)], before
    assert [u for u in before if _GIT_READ.search(u)], "Coding boot read no git status"
    assert not held

    page.locator("#tabLifeOS").click()
    state = page.locator("#lifeOsState")
    expect(state).to_have_attribute("data-state", "loading")
    expect(state).to_contain_text("Reading skills")
    _settle(page)
    assert held, "opening Life OS read no skills"
    held.pop().fulfill(status=200, content_type="application/json",
                       body=_json.dumps(_FAKE_SKILLS))
    expect(page.locator("#lifeOsList li.lifeos-item")).to_have_count(2)
    expect(state).to_be_hidden()


def test_settings_reads_telegram_profiles_when_it_opens(
    authed_page: Page, base_url: str
) -> None:
    page = authed_page
    _record(page)
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    with page.expect_request(_CHANNELS_URL):
        page.locator("#settingsOpen").click()
    expect(page.locator("#paneSettings")).to_be_visible()
    expect(page.locator("#paneSettings [data-settings-value='telegram']").first).to_have_text("1 profile")


def test_life_boot_reads_skills_and_no_git_until_coding_opens(
    authed_page: Page, base_url: str
) -> None:
    page = authed_page
    page.add_init_script("localStorage.setItem('app-launcher.tab', 'lifeos');")
    seen = _record(page)
    page.route(_SKILLS_URL, lambda route: route.fulfill(
        status=200, content_type="application/json", body=_json.dumps(_FAKE_SKILLS)))
    page.goto(f"{base_url}/", wait_until="domcontentloaded")

    expect(page.locator("#lifeOsList li.lifeos-item")).to_have_count(2)
    before = _before_boot_done(page, seen)
    assert not [u for u in before if _GIT_READ.search(u)], before

    with page.expect_request(_GIT_READ):
        page.locator("#tabClaude").click()
