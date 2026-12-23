"""Two surfaces that only exist in an unusual state: the settings-file banner and a skill source's menu.

Hermetic: the status read gains a ``config_error`` and the config read one skill source.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, Route, expect

from tests.e2e._surface import surface
from tests.e2e.fixtures.ui import open_row_menu, open_settings_sheet

pytestmark = pytest.mark.smoke

_PROBLEM = "The settings file cannot be read."
_SOURCE = {"id": "second", "label": "Second kit", "skills_dir": "C:\\stub\\skills", "cwd": "C:\\stub"}


def _status_with_a_config_error(route: Route) -> None:
    response = route.fetch()
    route.fulfill(response=response, json=dict(response.json(), config_error=_PROBLEM))


def _config_with_a_skill_source(route: Route) -> None:
    response = route.fetch()
    route.fulfill(response=response, json=dict(response.json(), skill_sources=[_SOURCE]))


def test_the_config_banner_and_a_skill_source_menu_show(authed_page: Page, base_url: str) -> None:
    page = authed_page
    page.route(re.compile(r".*/api/status(\?.*)?$"), _status_with_a_config_error)
    page.route(re.compile(r".*/api/config$"), _config_with_a_skill_source)
    page.goto(base_url, wait_until="domcontentloaded")

    expect(page.locator("#configError")).to_have_text(_PROBLEM)
    surface(page, "chrome.config-error")

    open_settings_sheet(page, "foldersSheet")
    page.locator("#skillSourcesList .action-row-kebab").first.click()
    expect(open_row_menu(page)).to_be_visible()
    surface(page, "settings.skill-source-menu")
