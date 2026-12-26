"""Settings as inset groups (#1435, step 3 of #1432).

Settings is five groups of rows (Activity, Appearance, Agents, Connections,
This PC). Each row shows its current value and a chevron and opens a sheet
on the vendored modal shell: a header back + ✕ and one full-width primary,
Done, except Screen time's Send to task-os (#1678). Contract:

  * the groups and rows render, and the values match the saved config
    (Launch defaults, Chief and Context filter at least);
  * every sheet opens and closes (back, ✕, Done, Escape), and Launch
    defaults opens one agent's sheet on top of itself;
  * every ``openSettingsAt`` caller lands inside the sheet that holds its
    field (the Code and Life empty states, the Code tab's chief row);
  * no Save button is left: fields save as they change.
"""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._contrast import contrast_ratio
from tests.e2e._surface import surface
from tests.e2e.fixtures.pages import loopback
from tests.e2e.fixtures.sessions import auth_headers
from tests.e2e.fixtures.ui import (
    close_settings_sheets,
    open_agent_sheet,
    open_row_menu,
    open_settings,
    open_settings_sheet,
)
from tests.e2e.fixtures.waits import wait_until
from tests.e2e.settings._lane_trail import walk_lane_trail
from tests.e2e.settings._rare_surfaces import check_rare_surfaces

pytestmark = pytest.mark.smoke

_GROUPS = [
    "Display", "Notifications", "Agents", "Sessions", "Dictation", "Photo compression", "Life OS", "Connections",
    "This PC", "Google", "Calendar access", "Security", "Data structure", "Updates", "Diagnostics",
]
_SHEETS = [
    "usageShowsSheet", "launchDefaultsSheet", "chiefSheet", "calendarsSheet",
    "channelsSheet", "contextFilterSheet", "fleetScopeSheet", "inspirationSheet", "tokensSheet", "tunnelsSheet",
    "voiceConnectorSheet",
    "foldersSheet",
    "passkeysSheet", "terminalSheet", "pcLoadSheet", "hubSheet", "screenTimeSheet", "activityUsageSheet",
    "diagnosticsSheet",
]
# The design inventory's name for each sheet (surface() wants lowercase).
_SURFACE_NAMES = {
    "screenTimeSheet": "screen-time", "activityUsageSheet": "usage", "usageShowsSheet": "usage-shows",
    "launchDefaultsSheet": "launch-defaults", "chiefSheet": "chief",
    "channelsSheet": "channels", "contextFilterSheet": "context-filter", "calendarsSheet": "life-os-calendars",  # term-app-exempt: the map's surface id
    "fleetScopeSheet": "fleet-scope", "inspirationSheet": "inspiration",
    "tokensSheet": "tokens", "tunnelsSheet": "tunnels", "voiceConnectorSheet": "voice-connector",
    "foldersSheet": "folders",
    "passkeysSheet": "passkeys", "terminalSheet": "terminal", "pcLoadSheet": "pc-load", "hubSheet": "hub",
    "diagnosticsSheet": "diagnostics",
}
# A sheet's one primary: Done, unless it has a job of its own.
_PRIMARY = {"screenTimeSheet": "Send to task-os", "diagnosticsSheet": "Save log"}
_AGENT_LABELS = {
    "claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity",
    "copilot": "GitHub Copilot", "pi": "Pi", "grok": "Grok Build",
}


def _config(base_url: str, auth_token: str) -> dict:
    resp = loopback("GET", base_url + "/api/config", headers=auth_headers(auth_token))
    resp.raise_for_status()
    return resp.json()


def _value(page: Page, key: str):
    return page.locator(f'#paneSettings [data-settings-value="{key}"]')


def _assert_groups_wear_the_vendored_contract(page: Page) -> None:
    """#3109: the computed style, not the class names, so a local override of
    the vendored settings-group fails here."""
    look = page.evaluate("""() => {
      const shown = sel => [...document.querySelectorAll('#paneSettings ' + sel)]
        .filter(el => el.getClientRects().length);
      const each = (sel, props) => [...new Set(shown(sel).map(el =>
        props.map(p => getComputedStyle(el)[p]).join(' ')))];
      return {
        label: each('.settings-group-label', ['textTransform', 'fontSize', 'fontWeight', 'letterSpacing']),
        card: each('.settings-group', ['borderTopWidth', 'borderTopLeftRadius', 'paddingTop', 'paddingLeft']),
        row: each('.settings-row', ['columnGap', 'paddingTop', 'paddingLeft', 'paddingRight', 'minHeight']),
      };
    }""")
    assert look == {
        "label": ["none 16px 700 normal"],
        "card": ["0px 20px 0px 0px"],
        "row": ["12px 4px 16px 16px 52px"],
    }, look


def _assert_groups_render_with_values_matching_the_saved_config(authed_page: Page, cfg: dict) -> None:
    expect(authed_page.locator("#paneSettings .settings-group-label:visible")).to_have_text(_GROUPS)
    # This browser cannot get pushes from the gate's webapp (not the installed
    # launcher; a headless engine also blocks them): a reason shows, no switch.
    expect(authed_page.locator("#webPushStatus")).to_contain_text(re.compile("notifications", re.I))
    expect(authed_page.locator("#webPushGroup .toggle:visible")).to_have_count(0)
    expect(authed_page.locator("#paneSettings button.settings-row[data-sheet]")).to_have_count(len(_SHEETS))
    chevron_edges = authed_page.locator("#paneSettings button.settings-row[data-sheet] .settings-row-chevron").evaluate_all(
        "els => [...new Set(els.map(e => Math.round(e.getBoundingClientRect().right)))]")
    assert len(chevron_edges) == 1, chevron_edges
    # Every row is at least the one-line row height and its value sits in
    # the row (a chevron row), never wrapped below it.
    for sheet_id in _SHEETS:
        row = authed_page.locator(f'#paneSettings [data-sheet="{sheet_id}"]')
        expect(row.locator(".settings-row-chevron")).to_have_count(1)
        box = row.bounding_box()
        assert box and box["height"] >= 52 - 0.5, (sheet_id, box)

    cap = cfg["chief_worker_cap"]
    expect(_value(authed_page, "chief")).to_have_text(
        f"{cfg['chief_model'].capitalize()} · {cap} {'worker' if cap == 1 else 'workers'}"
    )
    fav = cfg.get("coding_favorite_agent") or "claude"
    launch = _value(authed_page, "launch")
    expect(launch).to_contain_text(_AGENT_LABELS[fav])
    if fav == "claude":
        expect(launch).to_have_text(f"Claude Code · {cfg['claude']['model'].capitalize()}")
    expect(_value(authed_page, "terminal")).to_have_text(
        f"{cfg['terminal_history_lines']} lines · {cfg['large_upload_max_mb']} MB"
    )
    labels = {"claude": "Claude", "codex": "Codex", "grok": "Grok"}
    expect(_value(authed_page, "usage")).to_have_text(
        " · ".join(labels[p] for p in cfg["usage_providers"]) or "None"
    )
    claude = cfg["claude"]
    expect(authed_page.locator('#launchDefaultsSheet [data-settings-value="agent-claude"]')).to_contain_text(
        claude["model"].capitalize()
    )

    # The context filter's value is the mode its own sheet shows as active.
    open_settings_sheet(authed_page, "contextFilterSheet")
    active = authed_page.locator("#contextFilterMode .segmented-item[aria-pressed=true]")
    expect(active).to_have_count(1)
    mode = active.inner_text()
    close_settings_sheets(authed_page)
    expect(_value(authed_page, "context-filter")).to_have_text(mode)

    # Start at log on is the vendored switch, inline on its row.
    toggle = authed_page.locator("#paneSettings label.settings-row #bootAutostartToggle")
    expect(toggle).to_have_attribute("role", "switch")
    expect(toggle).to_have_class("toggle" if toggle.get_attribute("aria-checked") != "true" else "toggle on")


def _mock_explainer_and_save(page: Page) -> None:
    """A chief explainer whose stall value is whatever the last config save stored."""
    stored = {"chief_stall_minutes": 45}

    def _explainer(route):
        minutes = stored["chief_stall_minutes"]
        route.fulfill(content_type="application/json", body=json.dumps({
            "steps": [{"id": "doorbell", "label": "Doorbell", "text": "It rings."}],
            "now": [{"key": "chief_stall_minutes", "value": minutes,
                     "text": f"Stall watchdog {minutes} min", "setting": "chiefStallMinutes"}],
            "asks": ["A decision is yours to make."],
            "never": ["Approves a permission prompt."],
            "rules": ["One session per Telegram bot."],
        }))

    def _config(route):
        if route.request.method != "POST":
            route.continue_()
            return
        stored.update(route.request.post_data_json)
        route.fulfill(content_type="application/json", body=json.dumps({"ok": True}))

    page.route("**/api/config/chief-explainer", _explainer)
    page.route("**/api/config", _config)


def _assert_chief_explainer_expands_links_and_follows_a_save(page: Page) -> None:
    """Settings > Chief > How the chief works (#2843): a loop step opens its
    sentence, a live value lands on its setting, and a save updates it."""
    _mock_explainer_and_save(page)
    open_settings_sheet(page, "chiefSheet")

    step = page.locator("#chiefLoop button")
    detail = page.locator("#chiefLoopDetail")
    # The sheet was open earlier in the test: wait for this read to replace it.
    expect(step).to_have_count(1)
    expect(detail).to_be_hidden()
    step.click()
    expect(detail).to_have_text("It rings.")
    expect(step).to_have_attribute("aria-expanded", "true")
    step.click()
    expect(detail).to_be_hidden()

    value = page.locator("#chiefNow button")
    expect(value).to_have_text("Stall watchdog 45 min")
    expect(value).to_have_css("min-height", "44px")
    value.click()
    field = page.locator("#chiefStallMinutes")
    expect(field).to_be_focused()
    expect(field).to_be_in_viewport()

    field.fill("60")
    field.blur()
    expect(value).to_have_text("Stall watchdog 60 min")
    close_settings_sheets(page)


def _assert_admission_limits_show_and_save(page: Page, cfg: dict) -> None:
    """Settings > Chief > Admission: the three limits show the saved values
    beside the heavy line, and a change saves under fleet-config's key."""
    posted: list = []

    def _config(route):
        if route.request.method != "POST":
            route.continue_()
            return
        posted.append(route.request.post_data_json)
        route.fulfill(content_type="application/json", body=json.dumps({"ok": True}))

    page.route("**/api/config", _config)
    open_settings_sheet(page, "chiefSheet")
    for field, key in (("#admissionHeavyMax", "admission_heavy_max"),
                       ("#admissionCpuMaxPct", "admission_cpu_max_pct"),
                       ("#admissionFreeMemMinGb", "admission_free_mem_min_gb")):
        expect(page.locator(field)).to_have_value(str(cfg[key]))
    expect(page.locator("#admissionWeightHelp")).to_contain_text("Heavy: work in a repo")
    cpu = page.locator("#admissionCpuMaxPct")
    cpu.fill("60")
    cpu.blur()
    wait_until(page, lambda: {"admission_cpu_max_pct": 60} in posted, "the CPU limit save")
    close_settings_sheets(page)


def _assert_gate_settings_save_and_test(page: Page) -> None:
    """Settings > Chief > Gates (#3465): a saved host shows with its Test
    answer, and the mode saves through the passkey-gated PUT."""
    sent: list = []
    host = {"alias": "box-a", "destination": "user@example"}

    def _config(route):
        body = route.fetch().json()
        body["gate_hosts"] = [host]
        body["gate_env_hosts"] = [{"alias": "mac", "source": "MAC_PREMERGE_HOST"}]
        route.fulfill(json=body)

    def _save(route):
        if route.request.method != "PUT":
            route.continue_()
            return
        sent.append(route.request.post_data_json)
        route.fulfill(json={"settings": {}})

    page.route("**/api/config", _config)
    page.route("**/api/board/chief/settings", _save)
    page.route("**/api/board/chief/gate-hosts/test", lambda route: route.fulfill(
        json={"alias": "box-a", "result": "unreachable", "detail": "no SSH connection"}))
    page.reload()
    open_settings(page)
    open_settings_sheet(page, "chiefSheet")
    rows = page.locator("#gateHostsList li")
    expect(rows.nth(1)).to_contain_text("from the Mac pre-merge setting")
    expect(rows.nth(1).locator(".action-row-kebab")).to_have_count(0)
    rows.nth(0).locator(".gate-host-test").click()
    expect(rows.nth(0).locator(".gate-host-result")).to_have_text(
        "Not reachable: no SSH connection")
    page.locator("#gateRemoteModeSelect").select_option("when-busy")
    wait_until(page, lambda: {"gate_remote_mode": "when-busy"} in sent, "the gate mode save")
    close_settings_sheets(page)


def _route_password(page: Page) -> list:
    """Answer ``/api/security/password`` from memory (the route itself, set then
    sign in, is ``tests/api/webapp/test_webapp_api_security_password.py``). The
    second save says a restart is needed. Returns the posted bodies."""
    posted: list = []

    def _answer(route):
        if route.request.method != "POST":
            route.fulfill(json={"configured": False})
            return
        posted.append(route.request.post_data_json)
        route.fulfill(json={"restart_needed": len(posted) > 1})

    page.route(re.compile(r".*/api/security/password$"), _answer)
    return posted


def _assert_password_is_set_from_the_security_group(page: Page, posted: list) -> None:
    """Settings > Security: the authorized POST, the outcome with and without a
    restart, and Restart now reaching the app's own restart sheet."""
    group = page.locator('[data-surface="shared.security"]')
    expect(group.locator(".settings-row-label")).to_have_text(["Password", "Passkeys", "API tokens", "Tunnels", "Voice connector", "Remote access"])
    # The harness starts the server itself, so how it listens is not confirmed, and the row says that.
    expect(page.locator("#remoteAccessHint")).to_contain_text("Not confirmed")
    value = group.locator("[data-security-password-state]")
    expect(value).to_have_text("Not set")
    sheet = page.locator('[data-surface="shared.set-password"]')
    restart = sheet.locator(".security-password-restart")
    for restart_needed in (False, True):
        group.locator("#securityPasswordRow").click()
        surface(page, "shared.set-password")
        sheet.locator(".security-password-new").fill("4821 test")
        sheet.locator(".security-password-confirm").fill("4821 test")
        sheet.locator(".security-password-save").click()
        expect(sheet.locator(".security-password-title")).to_have_text("Password saved")
        expect(value).to_have_text("Set")
        if not restart_needed:
            expect(restart).to_be_hidden()
            sheet.locator(".security-password-done").click()
            expect(sheet).to_be_hidden()
    assert posted == [{"password": "4821 test"}] * 2
    restart.click()
    expect(page.locator('[data-surface="app.restart-sheet"]')).to_be_visible()


def _assert_flags_preview_keeps_each_flag_whole(page: Page, agent_id: str) -> None:
    """Every token in an agent's command preview stays on one line across
    widths, keeps plain ASCII text for copy-paste, and stays inside its sheet."""
    preview = page.locator(f'#agentSheet [data-agent-group="{agent_id}"] .flags-preview')
    expect(preview).to_be_visible()
    result = preview.evaluate("""(el) => {
      const checkSplits = () => {
        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        const segments = [];
        let full = '';
        let node;
        while ((node = walker.nextNode())) {
          const start = full.length;
          full += node.textContent;
          segments.push({ node, start, end: full.length });
        }
        const posAt = (idx) => {
          for (const seg of segments) {
            if (idx <= seg.end) return [seg.node, idx - seg.start];
          }
          const last = segments[segments.length - 1];
          return [last.node, last.end - last.start];
        };
        const splits = [];
        const re = /\\S+/g;
        let m;
        while ((m = re.exec(full)) !== null) {
          const [sn, so] = posAt(m.index);
          const [en, eo] = posAt(m.index + m[0].length);
          const range = document.createRange();
          range.setStart(sn, so);
          range.setEnd(en, eo);
          const rects = Array.from(range.getClientRects()).filter(r => r.width > 0 && r.height > 0);
          if (rects.length < 2) continue;
          const tops = rects.map(r => r.top);
          if (Math.max(...tops) - Math.min(...tops) > 4) splits.push(m[0]);
        }
        return { full, splits };
      };
      const sheet = el.closest('dialog').getBoundingClientRect();
      const box = el.getBoundingClientRect();
      const natural = checkSplits();
      const swept = [];
      const prevWidth = el.style.width;
      try {
        for (const w of [200, 240, 280, 320, 360, 400]) {
          el.style.width = w + 'px';
          const res = checkSplits();
          if (res.splits.length) swept.push({ width: w, splits: res.splits });
        }
      } finally {
        el.style.width = prevWidth;
      }
      const tokens = natural.full.trim().split(/\\s+/).filter(Boolean);
      const spanTexts = [...el.querySelectorAll('.flags-token')].map(s => s.textContent);
      return {
        text: natural.full,
        naturalSplits: natural.splits,
        sweptSplits: swept,
        nonAsciiBreakChar: /[\\u00a0\\u2011\\u2060]/.test(natural.full),
        tokens,
        spanTexts,
        fitsSheet: box.left >= sheet.left - 1 && box.right <= sheet.right + 1,
      };
    }""")
    assert result["naturalSplits"] == [], (agent_id, result)
    assert result["sweptSplits"] == [], (agent_id, result)
    assert not result["nonAsciiBreakChar"], (agent_id, result)
    assert result["spanTexts"] == result["tokens"], (agent_id, result)
    assert result["fitsSheet"], (agent_id, result)


@pytest.mark.iphone
def test_every_sheet_opens_and_closes(authed_page: Page, base_url: str, auth_token: str) -> None:
    """The groups and rows render with the saved config's values, then every
    sheet opens and closes on the same page, then the Chief sheet's account of
    the loop and the Set password sheet are used."""
    cfg = _config(base_url, auth_token)
    # The Voice group shows only in a Remote Desktop session; pin this PC's
    # session so the group list does not depend on how the box is reached.
    authed_page.route(
        "**/api/desktop-session",
        lambda route: route.fulfill(
            status=200, content_type="application/json", body='{"state": "local", "this_pc": true}'
        ),
    )
    posted = _route_password(authed_page)
    authed_page.goto(base_url, wait_until="domcontentloaded")
    open_settings(authed_page)
    _assert_groups_render_with_values_matching_the_saved_config(authed_page, cfg)
    _assert_groups_wear_the_vendored_contract(authed_page)
    surface(authed_page, "settings.pane")

    for sheet_id in _SHEETS:
        sheet = authed_page.locator(f"#{sheet_id}")
        # Modal contract (#545): a header ✕ and one full-width primary.
        expect(sheet.locator(".detail-actions button")).to_have_count(1)
        expect(sheet.locator(".detail-actions .button-primary.detail-save-btn")).to_have_text(
            _PRIMARY.get(sheet_id, "Done"))
        open_settings_sheet(authed_page, sheet_id)
        expect(sheet).to_have_attribute("data-surface", f"settings.{_SURFACE_NAMES[sheet_id]}")
        surface(authed_page, f"settings.{_SURFACE_NAMES[sheet_id]}")
        sheet.locator("[data-sheet-back]").click()
        expect(sheet).to_be_hidden()
        open_settings_sheet(authed_page, sheet_id)
        sheet.locator(".detail-header .detail-close").click()
        expect(sheet).to_be_hidden()
        expect(authed_page.locator("#paneSettings")).to_be_visible()

    # Launch defaults opens one agent's sheet with only its group, under its
    # name; back and Escape return to Launch defaults, Done closes both.
    for agent_id, label in _AGENT_LABELS.items():
        open_agent_sheet(authed_page, agent_id)
        expect(authed_page.locator("#agentSheetTitle")).to_have_text(label)
        expect(authed_page.locator("#agentSheet [data-agent-group]:visible")).to_have_count(1)
        expect(authed_page.locator("#launchDefaultsSheet")).to_be_hidden()
        _assert_flags_preview_keeps_each_flag_whole(authed_page, agent_id)
        # One sheet, one map id: the hook keeps the first agent's capture.
        surface(authed_page, "settings.agent")
        authed_page.locator("#agentSheet [data-sheet-back]").click()
        expect(authed_page.locator("#launchDefaultsSheet")).to_be_visible()
        close_settings_sheets(authed_page)
    open_agent_sheet(authed_page, "codex")
    authed_page.keyboard.press("Escape")
    expect(authed_page.locator("#agentSheet")).to_be_hidden()
    expect(authed_page.locator("#launchDefaultsSheet")).to_be_visible()
    authed_page.keyboard.press("Escape")
    expect(authed_page.locator("dialog.settings-sheet[open]")).to_have_count(0)
    expect(authed_page.locator("#paneSettings")).to_be_visible()

    _assert_chief_explainer_expands_links_and_follows_a_save(authed_page)
    _assert_admission_limits_show_and_save(authed_page, cfg)
    _assert_gate_settings_save_and_test(authed_page)
    _assert_password_is_set_from_the_security_group(authed_page, posted)


_OPEN_SETTINGS_AT_CALLERS = [
    # The Code tab's chief row kebab item (#1434; the Board's gear went
    # with its chief card in #1436). The menu is in the document only
    # while open (#1565), so the kebab comes first. It leads, while the
    # Code tab still shows.
    (("#sessionsList li.session-item-chief .session-kebab",
      ".session-menu [data-item=chief-settings-btn]"), "chiefSheet", None),
    (("#claudeEmptyAction",), "foldersSheet", "projectsDir"),
    (("#lifeOsEmptyAction",), "foldersSheet", "lifeOsDir"),
]


def test_no_save_button_is_left_and_open_settings_at_callers_land_in_their_sheet(
    authed_page: Page, base_url: str
) -> None:
    """Every Settings field saves as it changes (#1435), so no Save button is
    left. Then each ``openSettingsAt`` caller is clicked through its own
    listener (a dispatched click: the empty states only show when their list
    is empty), closing the sheet it opened before the next."""
    authed_page.goto(base_url, wait_until="domcontentloaded")
    scope = authed_page.locator("#paneSettings button, dialog.settings-sheet button")
    texts = [t.strip() for t in scope.all_text_contents()]
    assert not [t for t in texts if t == "Save"], texts
    expect(authed_page.locator("#saveSettings, #saveChiefSettings, #chiefSettingsDialog, #codingOptions")).to_have_count(0)

    for trigger, sheet_id, field_id in _OPEN_SETTINGS_AT_CALLERS:
        for selector in trigger:
            expect(authed_page.locator(selector)).to_be_attached()
            authed_page.locator(selector).dispatch_event("click")
        expect(authed_page.locator("#paneSettings")).to_be_visible()
        expect(authed_page.locator(f"#{sheet_id}")).to_be_visible()
        expect(authed_page.locator("dialog.settings-sheet[open]")).to_have_count(1)
        if field_id:
            expect(authed_page.locator(f"#{field_id}")).to_be_focused()
        close_settings_sheets(authed_page)


def _route_passkeys(page: Page) -> dict:
    """Answer the passkey routes from memory; returns what each one saw."""
    status = {
        "configured": True, "enrollment_open": True, "enrollment_seconds_left": 60,
        "devices": [{"id": "dev-1", "label": "Test phone", "added_at": "2026-01-01", "last_used": None}],
    }
    seen: dict = {"deletes": [], "begins": [], "native": []}
    page.route("**/api/webauthn/status", lambda route: route.fulfill(json=status))
    page.route(
        "**/api/webauthn/devices/*",
        lambda route: (seen["deletes"].append(route.request.method), route.fulfill(json={"ok": True})),
    )
    page.route(
        "**/api/webauthn/enroll/begin",
        lambda route: (seen["begins"].append(route.request.post_data_json),
                       route.fulfill(status=400, json={"detail": "stop here"})),
    )
    page.on("dialog", lambda d: (seen["native"].append(d.message), d.dismiss()))
    return seen


def _assert_passkeys_list_remove_and_enrol(page: Page, seen: dict) -> None:
    """Passkeys moved out of General into their own sheet (#1435): the row
    counts the devices, and remove and enrol still reach their endpoints."""
    expect(_value(page, "passkeys")).to_have_text("1 device")

    open_settings_sheet(page, "passkeysSheet")
    expect(page.locator("#webauthnDevices li")).to_have_count(1)
    page.locator("#webauthnDevices li .icon-button").click()
    # Remove and the device name ask in the themed dialog (#1501), not the
    # browser's confirm() / prompt().
    expect(page.locator("#confirmDialogTitle")).to_have_text('Remove passkey "Test phone"?')
    page.locator("#confirmDialogOk").click()
    expect(page.locator("#toast")).to_contain_text("Removed Test phone")
    assert seen["deletes"] == ["DELETE"]

    page.locator("#enrollDeviceBtn").click()
    expect(page.locator("#confirmDialogTitle")).to_have_text("Name this device")
    field = page.locator("#confirmDialogInput")
    expect(field).to_be_visible()
    expect(field).to_have_value("iPhone")
    field.fill("Second phone")
    page.locator("#confirmDialogOk").click()
    expect(page.locator("#toast")).to_contain_text("Enrollment failed")
    assert seen["begins"] == [{"label": "Second phone"}]
    assert seen["native"] == [], f"a native dialog was raised: {seen['native']}"
    close_settings_sheets(page)


def _channel_profile(label: str, ready: bool) -> dict:
    return {
        "id": label.lower(), "label": label, "skill": "notes-daily",
        "skill_found": True, "env_present": ready, "running": False,
        "session_id": "",
    }


def _route_channels(page: Page) -> dict:
    """Serve the Telegram checks from a mutable payload."""
    channels = {
        "profiles": [_channel_profile("Alpha", True), _channel_profile("Beta", True)],
        "problems": [],
        "setup": {"file_present": True, "life_os_found": True, "bun": True,
                  "plugin": True, "skills": []},
    }
    page.route(re.compile(r".*/api/life-os/channels$"),
               lambda route: route.fulfill(json=channels))
    return channels


def _assert_telegram_reads_plain_and_only_exceptions_wear_a_chip(page: Page, channels: dict) -> None:
    """Settings › Telegram finishes the contract (#1506): a healthy check or
    profile is a plain value, the profiles file's path shows only in a
    failing check's fix-it line, the row counts profiles and turns attention
    only while one needs setup, and the checks' muted text holds 4.5:1 on
    the sheet in both themes."""
    value = _value(page, "telegram")
    expect(value).to_have_text("2 profiles")
    assert not value.evaluate("(el) => el.hasAttribute('data-tone')")

    open_settings_sheet(page, "channelsSheet")
    checks = page.locator("#channelChecks .channel-check")
    expect(checks.locator(".channel-check-value")).to_have_text(
        ["Found", "Found", "Installed", "Found"]
    )
    expect(checks.first).to_contain_text("Profiles file")
    expect(page.locator("#channelChecks .channel-check-chip")).to_have_count(0)
    expect(page.locator("#channelChecks")).not_to_contain_text("channel_profiles")
    profiles = page.locator("#channelProfileChecks .channel-check")
    expect(profiles.locator(".channel-check-value")).to_have_text(["Ready", "Ready"])
    expect(page.locator("#channelProfileChecks .channel-check-chip")).to_have_count(0)

    detail = page.locator("#channelProfileChecks .muted.small")
    for theme in ("light", "dark"):
        page.evaluate("(t) => { document.documentElement.dataset.theme = t; }", theme)
        ratio = contrast_ratio(detail)
        assert ratio >= 4.5, f"profile check text is {ratio:.2f}:1 in {theme}"

    # The exceptions: a missing profiles file names its path in the fix-it
    # line, and a profile that needs setup wears the attention chip.
    channels["setup"]["file_present"] = False
    channels["profiles"][1]["env_present"] = False
    page.locator("#channelRecheck").click()
    missing = checks.filter(has_text="Profiles file")
    expect(missing.locator(".channel-check-chip")).to_have_text("Missing")
    expect(missing.locator(".channel-check-chip")).to_have_class(
        re.compile(r"\bchannel-check-chip-attention\b")
    )
    expect(missing).to_contain_text("config/channel_profiles.json")
    for theme in ("light", "dark"):
        page.evaluate("(t) => { document.documentElement.dataset.theme = t; }", theme)
        ratio = contrast_ratio(missing.locator(".channel-check-chip"))
        assert ratio >= 4.5, f"the Missing chip is {ratio:.2f}:1 in {theme}"
    expect(profiles.nth(1).locator(".channel-check-chip")).to_have_text("Needs setup")
    close_settings_sheets(page)
    expect(value).to_have_text("1 needs setup")
    expect(value).to_have_attribute("data-tone", "attention")


def _assert_pc_load_saves_the_night_restart_switch_and_window(
    page: Page, base_url: str, auth_token: str
) -> None:
    """Off by default, 21:00-05:00; the switch and each time save as they change
    and the Settings row's value follows (the autouse fixture puts the config back)."""
    cfg = _config(base_url, auth_token)
    assert cfg["process_auto_restart"] is False
    assert (cfg["process_auto_restart_start"], cfg["process_auto_restart_end"]) == ("21:00", "05:00")
    expect(_value(page, "pc-load")).to_have_text("Manual")
    open_settings_sheet(page, "pcLoadSheet")
    toggle = page.locator("#processAutoRestartToggle")
    expect(toggle).to_have_attribute("aria-checked", "false")
    expect(page.locator("#processAutoRestartStart")).to_have_value("21:00")
    for time_field in ("#processAutoRestartStart", "#processAutoRestartEnd"):
        expect(page.locator(time_field)).to_have_css("height", "44px")
        expect(page.locator(time_field)).to_have_css("text-align", "start")
    toggle.click()
    expect(toggle).to_have_attribute("aria-checked", "true")
    page.locator("#processAutoRestartEnd").fill("06:30")
    page.locator("#processAutoRestartEnd").dispatch_event("change")
    expect(page.locator("#toast")).to_contain_text("Restart window end saved.")
    saved = _config(base_url, auth_token)
    assert saved["process_auto_restart"] is True and saved["process_auto_restart_end"] == "06:30"


@pytest.mark.iphone
def test_pc_load_passkeys_and_telegram_sheets(
    authed_page: Page, base_url: str, auth_token: str
) -> None:
    """Four sheets on one page load, each closed before the next opens:
    PC load saves as it changes, Local hub refuses an unreachable address,
    Passkeys remove and enrol, and Telegram reads
    plain with only its exceptions chipped (last: it flips the theme)."""
    page = authed_page
    passkeys = _route_passkeys(page)
    channels = _route_channels(page)
    page.goto(base_url, wait_until="domcontentloaded")
    open_settings(page)
    _assert_pc_load_saves_the_night_restart_switch_and_window(page, base_url, auth_token)
    surface(page, "settings.pc-load-on")
    close_settings_sheets(page)
    expect(_value(page, "pc-load")).to_have_text("Night restart 21:00–06:30")
    _assert_local_hub_refuses_an_unreachable_address_and_turns_the_hub_off(page, base_url, auth_token)
    _assert_diagnostics_lists_forced_restarts_and_saves_the_log(page)
    walk_lane_trail(page)
    _assert_passkeys_list_remove_and_enrol(page, passkeys)
    _assert_telegram_reads_plain_and_only_exceptions_wear_a_chip(page, channels)


def _assert_diagnostics_lists_forced_restarts_and_saves_the_log(page: Page) -> None:
    """Every kept incident fits the sheet without scrolling, each saying whether the
    webapp came back; an unreadable list says so; Save log asks for the window."""
    row = {"trigger": "first restart did not help in 5 min: port open, no answer", "still": "",
           "cause": "Process alive, stuck in asyncio/events.py:88 in _run", "health": "bound_not_answering",
           "failed_probes": 18, "error": "", "stall_frame": "asyncio/events.py:88 in _run",
           "pid_stopped": 11, "pid_started": 12, "settled_at": ""}
    outcomes = ["came-back", "not-back", "restart-failed", "pending"]
    answer = {"error": "", "incidents": [
        {**row, "at": f"2026-01-0{9 - n}T03:14:00", "outcome": outcome,
         "still": "port open, no answer" if outcome in ("not-back", "restart-failed") else ""} for n, outcome in enumerate(outcomes)]}
    asked: list[str] = []
    page.route("**/api/diagnostics/incidents", lambda route: route.fulfill(json=answer))
    page.route("**/api/diagnostics/log?**", lambda route: (
        asked.append(route.request.url), route.fulfill(content_type="text/plain", body="one line")))
    open_settings_sheet(page, "diagnosticsSheet")
    rows = page.locator("#diagnosticsIncidents .settings-row")
    expect(rows.locator(".settings-row-value")).to_have_text(
        ["Came back", "Did not come back", "Restart failed", "Not confirmed"])
    expect(rows.first.locator("span").first).to_have_text("Process alive, stuck in asyncio/events.py:88 in _run")
    expect(rows.first.locator(".diagnostics-at")).to_have_text("2026-01-09 03:14")
    expect(rows.nth(1).locator(".settings-row-hint")).to_contain_text("still failing: port open, no answer")
    clipped = rows.locator("span").evaluate_all(
        "els => els.filter(e => e.scrollWidth > e.clientWidth + 1 || e.scrollHeight > e.clientHeight + 1)"
        ".map(e => e.textContent)")
    assert clipped == []
    expect(rows.last).to_be_in_viewport(ratio=1)
    expect(page.locator("#diagnosticsSave")).to_be_in_viewport(ratio=1)
    surface(page, "settings.diagnostics")
    page.locator("#diagnosticsWindow").select_option("15")
    with page.expect_download() as download:
        page.locator("#diagnosticsSave").click()
    assert download.value.suggested_filename == "app-launcher-diagnostics-15min.txt"
    assert len(asked) == 1 and asked[0].endswith("minutes=15")
    close_settings_sheets(page)

    answer.update(incidents=[], error="unreadable")
    open_settings_sheet(page, "diagnosticsSheet")
    expect(page.locator("#diagnosticsNote")).to_contain_text("could not be read")
    expect(rows).to_have_count(0)
    close_settings_sheets(page)


def _assert_local_hub_refuses_an_unreachable_address_and_turns_the_hub_off(
    page: Page, base_url: str, auth_token: str
) -> None:
    """Local hub: an address nothing answers on is refused under the field with
    its reason and the stored one stays; the Use the local hub button fills the
    server's local address; the switch turns the hub off (the autouse fixture
    puts the config back)."""
    cfg = _config(base_url, auth_token)
    before, local = cfg["llm_hub_url"], cfg["llm_hub_local_url"]
    open_settings_sheet(page, "hubSheet")
    field = page.locator("#llmHubUrl")
    expect(field).to_have_value(before)

    field.fill("http://127.0.0.1:1")
    field.dispatch_event("change")
    expect(page.locator("#llmHubUrlError")).to_contain_text("Nothing answered")
    expect(field).to_have_value(before)
    assert _config(base_url, auth_token)["llm_hub_url"] == before

    # A refusal that lands before the next frame finds the field still focused:
    # an engine drops focus from a disabled field only when it renders.
    page.evaluate("""() => { const real = window.fetch; window.fetch = (url, opts) =>
        url === '/api/config' && opts?.method === 'POST'
            ? (window.fetch = real, Promise.resolve(new Response(
                '{"detail":"Refused at once."}', {status: 400})))
            : real(url, opts); }""")
    field.fill("http://127.0.0.1:2")
    field.dispatch_event("change")
    expect(page.locator("#llmHubUrlError")).to_contain_text("Refused at once.")
    expect(field).to_have_value(before)

    sent: list[str] = []
    page.route("**/api/config", lambda route: (
        sent.append(route.request.post_data or ""), route.fulfill(json={"ok": True}))
        if route.request.method == "POST" else route.continue_())
    page.locator("#llmHubUseLocal").click()
    expect(page.locator("#toast")).to_contain_text("Local hub saved.")
    assert [json.loads(body) for body in sent] == [{"llm_hub_url": local, "llm_hub_enabled": True}]
    page.unroute("**/api/config")

    expect(page.locator("#llmHubSource")).to_contain_text("In use: ")
    switch = page.locator("#llmHubEnabledToggle")
    switch.click()
    expect(switch).to_have_attribute("aria-checked", "false")
    expect(page.locator("#llmHubSource")).to_contain_text("The hub is off.")
    assert _config(base_url, auth_token)["llm_hub_enabled"] is False
    close_settings_sheets(page)
    expect(_value(page, "hub")).to_have_text("Off")


@pytest.mark.iphone
def test_chat_file_folders_add_remove_and_refuse(
    authed_page: Page, base_url: str, auth_token: str, tmp_path
) -> None:
    """Chat file folders (#1748): the Folders sheet lists the folders an agent
    may send Chat files from, adds one (live on the next send, no restart),
    removes it, says why a bad entry is refused and keeps the last row."""
    page = authed_page
    before = _config(base_url, auth_token)["outbox_scratch_roots"]
    drop = tmp_path / "Drop"
    drop.mkdir()
    page.goto(base_url, wait_until="domcontentloaded")
    open_settings_sheet(page, "foldersSheet")
    rows = page.locator("#outboxRootsList li")
    expect(rows).to_have_count(len(before))

    field = page.locator("#outboxRootInput")
    field.fill(str(drop))
    page.locator("#outboxRootAdd").click()
    expect(rows).to_have_count(len(before) + 1)
    expect(rows.last.locator(".outbox-root-path")).to_have_text(str(drop))
    expect(field).to_have_value("")
    assert _config(base_url, auth_token)["outbox_scratch_roots"] == [*before, str(drop)]

    # No row carries a visible Remove; its kebab is a real 44px target.
    expect(rows.last.get_by_role("button", name=re.compile("remove", re.I))).to_have_count(0)
    kebab = rows.last.locator(".icon-button")
    box = kebab.bounding_box()
    assert box and box["width"] >= 44 - 0.5 and box["height"] >= 44 - 0.5, box

    # A refusal reads in the server's own words and saves nothing.
    field.fill(r"\\host\share")
    page.locator("#outboxRootAdd").click()
    expect(page.locator("#outboxRootInputError")).to_contain_text("network and device paths")
    field.fill(str(tmp_path / "never-made"))
    page.locator("#outboxRootAdd").click()
    expect(page.locator("#outboxRootInputError")).to_contain_text("does not exist")
    field.fill(str(drop))
    page.locator("#outboxRootAdd").click()
    expect(page.locator("#outboxRootInputError")).to_contain_text("already in the list")
    expect(rows).to_have_count(len(before) + 1)

    kebab.click()
    open_row_menu(page)
    surface(page, "settings.outbox-menu")
    open_row_menu(page).locator("[data-item='outbox-remove-item']").click()
    expect(rows).to_have_count(len(before))
    assert _config(base_url, auth_token)["outbox_scratch_roots"] == before

    # Open files anywhere: off by default, saved on each tap.
    anywhere = page.locator("#openAnywhereToggle")
    expect(anywhere).to_have_attribute("aria-checked", "false")
    for state, said in ((True, "on."), (False, "off.")):
        anywhere.click()
        expect(page.locator("#toast")).to_contain_text("Open files anywhere " + said)
        assert _config(base_url, auth_token)["outbox_allow_any_local_path"] is state

    if len(before) == 1:
        # The last folder cannot be removed: an empty list reads as unset.
        rows.first.locator(".icon-button").click()
        expect(open_row_menu(page).locator("[data-item='outbox-remove-item']")).to_have_attribute(
            "aria-disabled", "true")
    check_rare_surfaces(page, base_url)

