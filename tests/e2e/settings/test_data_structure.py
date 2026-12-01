"""Settings > Data structure: the vendored sheet inside the launcher's own sheet styles.

The viewer's behaviour is proven in project-scaffolding; this walk proves the
launcher's rules and wiring leave it whole: the rows, the sheet inside the
screen with its Done visible, Copy Mermaid over plain HTTP, a diagram that fits,
a step to a neighbour, and the bearer-token read. Hermetic: ``/api/schema`` is
mocked.
"""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface
from tests.e2e.fixtures.ui import open_settings

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]


def _column(name: str, pk: int = 0) -> dict:
    return {"name": name, "type": "INTEGER", "pk": pk, "not_null": False, "generated": False}


_DATABASES = [
    {"id": "jobs", "label": "Job runs", "state": "ok", "reason": None,
     "tables": [
         {"name": "jobs", "kind": "table", "indexes": [], "columns": [_column("id", 1)]},
         {"name": "runs", "kind": "table", "indexes": [], "columns": [_column("id", 1), _column("job_id")]},
     ],
     "links": [{"from": "runs", "columns": ["job_id"], "to": "jobs", "to_columns": ["id"], "kind": "inferred",
                "one": False, "optional": True, "known": True}]},
    {"id": "usage", "label": "Usage log", "state": "unknown", "reason": "missing", "tables": None, "links": None},
]


# The plain-http page: there is no clipboard API, so the copy goes through a
# selected textarea. Recorded on the copy event, which says what was taken.
_PLAIN_HTTP_CLIPBOARD = """() => {
  Object.defineProperty(navigator, 'clipboard', {configurable: true, value: undefined});
  document.addEventListener('copy', () => { window.__copied = document.activeElement.value || ''; });
}"""
# A press that leaves focus on the page behind the modal, as an engine that does
# not focus a pressed button can.
_PRESS_WITH_FOCUS_OFF_THE_SHEET = "button => { document.activeElement.blur(); button.click(); }"


def _copy_mermaid_over_plain_http(page: Page) -> None:
    sheet = page.locator(".data-structure-sheet")
    status = sheet.locator(".schema-status")
    expect(sheet).to_contain_text("runs")
    page.evaluate(_PLAIN_HTTP_CLIPBOARD)
    sheet.locator(".schema-copy").evaluate(_PRESS_WITH_FOCUS_OFF_THE_SHEET)
    expect(status).to_have_text("Mermaid copied")
    assert (page.evaluate("window.__copied") or "").startswith("erDiagram")
    # A fallback box that cannot take focus takes nothing: never "copied".
    sheet.evaluate("dialog => { dialog.inert = true; }")
    sheet.locator(".schema-copy").evaluate(_PRESS_WITH_FOCUS_OFF_THE_SHEET)
    expect(status).to_contain_text("Could not copy")
    sheet.evaluate("dialog => { dialog.inert = false; }")


def _inside_the_screen(page: Page, selector: str) -> None:
    box, size = page.locator(selector).bounding_box(), page.viewport_size
    assert box and size
    assert box["x"] >= 0 and box["x"] + box["width"] <= size["width"], (selector, box, size)
    assert box["y"] >= 0 and box["y"] + box["height"] <= size["height"], (selector, box, size)


def test_data_structure_sheet(authed_page: Page, base_url: str) -> None:
    page = authed_page
    asked: list = []

    def _schema(route):
        asked.append(route.request.headers.get("authorization", ""))
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"databases": _DATABASES}))

    page.route(re.compile(r".*/api/schema$"), _schema)
    page.goto(base_url, wait_until="domcontentloaded")
    open_settings(page)
    rows = page.locator("#dataStructure .data-structure-row")
    expect(rows).to_have_count(2)
    expect(rows.first).to_contain_text("2 tables")
    expect(rows.last).to_contain_text("Unknown")
    assert asked and all(value.startswith("Bearer ") for value in asked)

    rows.first.click()
    sheet = page.locator(".data-structure-sheet")
    _copy_mermaid_over_plain_http(page)
    page.click('.data-structure-sheet [data-view="diagram"]')
    expect(sheet.locator(".schema-box")).to_have_count(2)
    surface(page, "settings.data-structure")
    for part in (".data-structure-sheet", ".data-structure-sheet .detail-card", ".data-structure-sheet .schema-done"):
        _inside_the_screen(page, part)
    # The card fills the sheet: no strip of the page shows under its Done.
    assert page.evaluate(
        "(d => Math.abs(d.getBoundingClientRect().bottom - d.firstElementChild.getBoundingClientRect().bottom))"
        "(document.querySelector('.data-structure-sheet'))"
    ) <= 1
    assert page.evaluate("(b => b.scrollWidth <= b.clientWidth)(document.querySelector('.schema-body'))")

    page.click('.schema-box[data-table="runs"]')
    expect(sheet.locator(".schema-title")).to_have_text("runs")
    expect(sheet.locator(".schema-link")).to_contain_text("Inferred from the column name")
    page.click('.schema-box[data-table="jobs"]')
    expect(sheet.locator(".schema-title")).to_have_text("jobs")
    page.click(".data-structure-sheet .schema-done")
    expect(sheet).to_be_hidden()

    rows.last.click()
    expect(sheet).to_contain_text("does not exist yet, or was moved")
    expect(sheet.locator(".schema-retry")).to_be_visible()
