"""Launch presets: a named model + effort picked beside the model dropdown.

One flow: Settings › Launch defaults › Launch presets adds, renames and removes
presets, the Coding toolbar then offers the one left beside "Default", and a
launch posts the preset's model, effort and (Codex) context tier. Picking a model by hand afterwards
drops the effort, so it never outlives the model it was chosen for; the pick is
remembered on the device; with no preset nothing is drawn.

Hermetic: ``/api/config`` is passed through to the real disposable webapp with
its ``launch_presets`` swapped for an in-memory list that a POST edits, and the
launch endpoint is stubbed, so nothing is saved and no process spawns.
"""

from __future__ import annotations

import json

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface
from tests.e2e.fixtures.ui import close_settings_sheets, open_settings_sheet
from tests.e2e.fixtures.waits import wait_until

pytestmark = pytest.mark.smoke

_SAVED = {"status": 200, "content_type": "application/json", "body": json.dumps({"ok": True})}


def _mock(page: Page) -> tuple[list, list, dict]:
    """Serve an in-memory preset list from /api/config; a POST carrying one edits it.

    Also returns a one-item list holding the favorite agent the projects' launch
    button runs, which a test changes to launch another agent. The last item
    holds one save's response back: set ``hold``, and the next save is stored
    but left unanswered in ``route`` for the test to fulfill."""
    store: list = []
    favorite = ["claude"]
    save: dict = {"hold": False, "route": None, "agy_installed": True}

    def config(route):
        request = route.request
        if request.method == "POST":
            body = request.post_data_json or {}
            if "launch_presets" in body:
                store[:] = [dict(p, id=p.get("id") or f"n{i}") for i, p in enumerate(body["launch_presets"])]
                if save["hold"]:
                    save.update(hold=False, route=route)
                    return
                route.fulfill(**_SAVED)
                return
            route.continue_()
            return
        response = route.fetch()
        payload = response.json()
        payload["launch_presets"] = list(store)
        payload["coding_favorite_agent"] = favorite[0]
        # Set outright: a machine without the CLI sends an empty list here.
        payload.setdefault("model_catalog", {})["antigravity"] = [
            {"value": "gemini-4-neon", "label": "Gemini 4 Neon", "available": True, "efforts": []}]
        route.fulfill(response=response, body=json.dumps(payload))

    page.route("**/api/config", config)
    page.route("**/api/agents", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"agents": [
            {"id": "claude", "label": "Claude Code", "available": True},
            {"id": "codex", "label": "Codex", "available": True},
            {"id": "antigravity", "label": "Antigravity CLI", "available": save["agy_installed"]}]})))
    page.route("**/api/apps", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"scan_root": "X", "apps": [
            {"id": "demo", "name": "demo", "kind": "claude-code", "project_dir": "X", "repo_url": None}]})))
    page.route("**/api/apps/*/launch", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"launched": "demo", "name": "demo", "kind": "claude-code",
                         "agent": "claude", "mode": "pty", "session": None})))
    return store, favorite, save


def _open_coding(page: Page, base_url: str, agent: str = "claude") -> None:
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    page.locator("details.projects-card").evaluate("el => { el.open = true; }")
    page.wait_for_selector(
        f'#claudeList .coding-item[data-id="demo"] button.action-row-main[data-agent="{agent}"]',
        timeout=5_000,
    )


def _launch(page: Page, agent: str = "claude") -> dict:
    with page.expect_request("**/api/apps/*/launch") as info:
        page.locator(
            f'#claudeList .coding-item[data-id="demo"] button.action-row-main[data-agent="{agent}"]'
        ).click()
    return info.value.post_data_json


def _pick(page: Page, combo: str, value: str) -> None:
    """Open the ``combo`` dropdown ('codingPreset' or 'codingModel') and tap an option."""
    page.locator(f"#{combo}Btn").click()
    if combo == "codingPreset":
        surface(page, "code.preset-menu")
    page.locator(f'#{combo}Menu [role="option"][data-value="{value}"]').click()


def _add_preset(page: Page, name: str, model: str, effort: str) -> None:
    page.locator("#launchPresetName").fill(name)
    page.locator("#launchPresetModel").select_option(model)
    page.locator("#launchPresetEffort").select_option(effort)
    page.locator("#launchPresetAdd").click()


def _assert_row_tap_follows_the_pick(page: Page, base_url: str, save: dict) -> None:
    """With Codex the favourite, a row tap launches the agent the picked model belongs to."""
    # A pick naming another installed agent runs there: the row tap launches
    # that agent with the pick, never the favourite with its default model.
    _pick(page, "codingModel", "claude:sonnet")
    payload = _launch(page, "codex")
    assert (payload["agent"], payload["model"]) == ("claude", "claude:sonnet")
    _pick(page, "codingModel", "antigravity:gemini-4-neon")
    payload = _launch(page, "codex")
    assert (payload["agent"], payload["model"]) == ("antigravity", "antigravity:gemini-4-neon")

    # No installed agent runs the pick: it reaches the server as picked on the
    # favourite, which refuses it.
    save["agy_installed"] = False
    _open_coding(page, base_url, "codex")
    payload = _launch(page, "codex")
    assert (payload["agent"], payload["model"]) == ("codex", "antigravity:gemini-4-neon")


def test_presets_are_managed_in_settings_and_launch_with_their_effort(
    authed_page: Page, base_url: str
) -> None:
    store, favorite, save = _mock(authed_page)
    _open_coding(authed_page, base_url)
    expect(authed_page.locator("#codingModelBtn")).to_be_visible()
    expect(authed_page.locator("#codingPresetCombo")).to_have_count(0)

    # Settings: add two, rename one in place, remove the other from its menu.
    open_settings_sheet(authed_page, "launchDefaultsSheet")
    _add_preset(authed_page, "Opus draft", "claude:opus", "xhigh")
    rows = authed_page.locator("#launchPresetList li")
    expect(rows).to_have_count(1)
    expect(rows.first.locator(".launch-preset-meta")).to_contain_text("Opus")
    _add_preset(authed_page, "Sonnet quick", "claude:sonnet", "low")
    expect(rows).to_have_count(2)
    name = rows.first.locator(".launch-preset-name")
    name.fill("Opus deep")
    # The remove is tapped while the rename's save is still unanswered, so the
    # rows have not been redrawn: it must not post the old name back.
    save["hold"] = True
    name.press("Tab")
    wait_until(authed_page, lambda: save["route"] is not None, "the rename's save request")
    rows.nth(1).locator(".action-row-kebab").click()
    surface(authed_page, "settings.preset-menu")
    authed_page.locator('[data-item="launch-preset-remove-item"]').click()
    save["route"].fulfill(**_SAVED)
    expect(rows).to_have_count(1)
    assert [(p["name"], p["model"], p["effort"]) for p in store] == [("Opus deep", "opus", "xhigh")]
    close_settings_sheets(authed_page)
    preset_id = store[0]["id"]

    _open_coding(authed_page, base_url)
    trigger = authed_page.locator("#codingPresetBtn")
    expect(trigger).to_have_text("Default")
    assert "effort" not in _launch(authed_page)

    _pick(authed_page, "codingPreset", preset_id)
    expect(trigger).to_have_text("Opus deep")
    expect(authed_page.locator("#codingModelBtn")).to_contain_text("Opus")
    payload = _launch(authed_page)
    assert (payload["model"], payload["effort"]) == ("claude:opus", "xhigh")

    # A model picked by hand turns the preset off: its effort never rides on.
    _pick(authed_page, "codingModel", "claude:sonnet")
    expect(trigger).to_have_text("Default")
    payload = _launch(authed_page)
    assert payload["model"] == "claude:sonnet" and "effort" not in payload

    _pick(authed_page, "codingPreset", preset_id)
    _pick(authed_page, "codingPreset", "default")
    expect(trigger).to_have_text("Default")
    assert "effort" not in _launch(authed_page)

    # The pick outlives a reload on this device.
    _pick(authed_page, "codingPreset", preset_id)
    authed_page.reload(wait_until="domcontentloaded")
    authed_page.locator("details.projects-card").evaluate("el => { el.open = true; }")
    expect(authed_page.locator("#codingPresetBtn")).to_have_text("Opus deep")
    assert _launch(authed_page)["effort"] == "xhigh"

    # A model with context tiers adds a Context row to the editor (Claude's have
    # none), and the launch posts the tier its preset holds.
    open_settings_sheet(authed_page, "launchDefaultsSheet")
    context = authed_page.locator("#launchPresetContext")
    authed_page.locator("#launchPresetModel").select_option("claude:opus")
    expect(context).to_be_hidden()
    authed_page.locator("#launchPresetModel").select_option("codex:gpt-6-luna")
    expect(context).to_be_visible()
    context.select_option("extended")
    _add_preset(authed_page, "Luna wide", "codex:gpt-6-luna", "high")
    expect(authed_page.locator("#launchPresetList li").nth(1).locator(".launch-preset-meta")).to_contain_text("Extended")
    close_settings_sheets(authed_page)
    assert store[1]["context"] == "extended"

    favorite[0] = "codex"
    _open_coding(authed_page, base_url, "codex")
    _pick(authed_page, "codingPreset", store[1]["id"])
    payload = _launch(authed_page, "codex")
    assert (payload["model"], payload["effort"], payload["context"]) == ("codex:gpt-6-luna", "high", "extended")

    _assert_row_tap_follows_the_pick(authed_page, base_url, save)
