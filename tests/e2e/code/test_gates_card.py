"""The Code tab's Gates card (#3553): one row per gate, and unknown is never "no gate"."""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]


def _gate(repo: str, **over) -> dict:
    row = {"repo": repo, "issue": None, "label": "gate", "status": "running", "where": "local",
           "elapsed_seconds": 300, "run_seconds": 300, "typical_seconds": 500, "history": "known"}
    return {**row, **over}


def test_gates_card_rows_unknown_and_none(authed_page: Page, base_url: str) -> None:
    answer = {"state": "ok", "gates": [
        _gate("alpha", issue=7),
        _gate("beta", status="waiting", run_seconds=None, history="none", typical_seconds=None),
        _gate("gamma", status="starting", run_seconds=None),
        _gate("delta", stage={"name": "security", "index": 3, "total": 5}),
        _gate("epsilon", stage="unknown"),
    ]}
    authed_page.route(re.compile(r".*/api/gates$"), lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(answer)))
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    card = authed_page.locator("#paneClaude details.gates-card")
    rows = card.locator("li.gate-item")
    expect(rows).to_have_count(5)
    expect(card.locator(".collapse-title")).to_have_text("Gates · 5")
    expect(rows.nth(0)).to_contain_text("alpha #7")
    expect(rows.nth(0)).to_contain_text("running · 5m · local · ≈ 60%, 3m left")
    expect(rows.nth(1)).to_contain_text("waiting for a slot · 5m · local · no history")
    expect(rows.nth(2)).to_contain_text("starting · checks before the queue · 5m · local · usually 8m")
    expect(rows.nth(3)).to_contain_text("running · 5m · local · security · 3 of 5")
    expect(rows.nth(4)).to_contain_text("running · 5m · local · stage unknown")
    expect(authed_page.locator("#gatesEmpty")).to_be_hidden()
    assert authed_page.evaluate(
        "() => { const c = document.querySelector('#paneClaude details.gates-card');"
        " return c.open && c.previousElementSibling.classList.contains('sessions-card')"
        " && c.nextElementSibling.classList.contains('projects-card'); }")
    surface(authed_page, "code.gates")

    # Gate files that could not be read never read as "no gate".
    answer.update(state="unknown", gates=[])
    authed_page.reload(wait_until="domcontentloaded")
    expect(authed_page.locator("#gatesState")).to_contain_text("Gate state unknown")
    expect(authed_page.locator("#gatesEmpty")).to_be_hidden()
    expect(authed_page.locator("#gatesTitle")).to_have_text("Gates")

    answer.update(state="ok")
    authed_page.reload(wait_until="domcontentloaded")
    expect(authed_page.locator("#gatesEmpty")).to_contain_text("No gate running")
    expect(authed_page.locator("#gatesState")).to_be_hidden()
