"""Regression pin for the Coding row's ⋯ project menu (#977, superseding the
#802 VS Code button it replaced; widened by #1070).

The feature: every Coding-tab project row carries one ⋯ anchor that opens a
floating menu. Since #1070 the row is exactly three controls wide — the
favourite agent's launch button, this anchor, the star — and the menu holds
everything that used to sit on the rail beside them: a launch row per
visible non-favourite agent, then GitHub issues, then the three project
actions #977 put here (Open in VS Code — #802's POST, unchanged; Show
changes — the read-only working-tree overlay, pinned separately in
test_coding_changes_overlay.py; Open folder — Explorer on the PC).

The VS Code item is greyed with a hover hint when the `code` CLI isn't on
PATH; a launch row is greyed the same way when its agent isn't installed;
Show changes is hidden for a folder git-status says isn't a repository; a
row hidden in the Visible-agents list is *detached* from the menu rather
than marked [hidden], so the counts below only ever see what is offered.

The menu itself is no longer hideable (#1070) — it is the only route to
every non-favourite launch. A `vscode` value left in a config by #666 is
inert rather than migrated; that is pinned below.

/api/apps, /api/agents and /api/claude-code/git-status are mocked so the
row, the agent set, the `code`-installed flag and the git state are
deterministic; the two POSTs are mocked too so the suite never spawns a real
editor or Explorer on the dev box. The visibility half writes for real (the
e2e conftest points the webapp at a throwaway config), so the reload
assertion proves server-side persistence.
"""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e import _fake_clock
from tests.e2e.fixtures.ui import (
    close_settings,
    close_settings_sheets,
    open_row_menu,
    open_settings_sheet,
)
from tests.e2e.fixtures.waits import flush_requests

pytestmark = pytest.mark.smoke

AGENTS = [
    {"id": "claude", "label": "Claude Code", "available": True, "fullscreen": False},
    {"id": "codex", "label": "Codex CLI", "available": True, "fullscreen": True},
]


def _app(app_id: str, added_at: str = "") -> dict:
    return {
        "id": app_id,
        "name": app_id,
        "kind": "claude-code",
        "project_dir": f"E:/automation/{app_id}",
        "added_at": added_at,
        "is_favorite": False,
        "repo_url": f"https://github.com/ferraroroberto/{app_id}",
    }


def _install_routes(page: Page, *, vscode_available: bool) -> dict:
    """Mock the boot fetches; return the POST log.

    Mocked before `goto()` per this repo's #510 convention — a late
    /api/agents or git-status response otherwise re-renders the row out from
    under a click. `alpha` is a git repo, `plain` is not.
    """
    posted: dict = {"vscode": [], "folder": [], "added_at": ""}

    page.route(
        "**/api/apps",
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"scan_root": "E:/automation",
                             "apps": [_app(n, posted["added_at"]) for n in ("alpha", "plain")]}),
        ),
    )
    page.route(
        "**/api/agents",
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"agents": AGENTS, "vscode_available": vscode_available}),
        ),
    )
    page.route(
        re.compile(r".*/api/claude-code/git-status$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"projects": [
                {"id": "alpha", "is_git": True, "branch": "main", "default_branch": "main",
                 "on_default_branch": True, "dirty": False},
                {"id": "plain", "is_git": False, "branch": None, "default_branch": None,
                 "on_default_branch": True, "dirty": False},
            ]}),
        ),
    )

    def _vscode(route):
        posted["vscode"].append(route.request.url)
        route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"ok": True, "workspace": "E:/automation/alpha.code-workspace",
                             "created": True, "pid": 4321}),
        )

    def _folder(route):
        posted["folder"].append(route.request.url)
        route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"ok": True, "path": "E:/automation/alpha", "pid": 99}),
        )

    page.route("**/api/claude-code/vscode/**", _vscode)
    page.route("**/api/claude-code/folder/**", _folder)
    return posted


def _open_projects(page: Page) -> None:
    # Projects is collapsed by default (#383 review round).
    page.locator("details.projects-card").evaluate("el => { el.open = true; }")


def _open_surfaces(page: Page) -> None:
    # The visibility switches and the Favorite agent picker moved from the
    # Code tab's Options card into Settings › Launch defaults (#1435), so
    # only Projects is opened here; a test that drives the picker opens that
    # sheet itself and closes it before touching a row or the ⋯ anchor.
    _open_projects(page)


def _reset_visibility(page: Page, base_url: str) -> None:
    """Baseline: every row button visible.

    The autoboot fixture copies the *real* config (#441), so whatever the
    developer has hidden in their own launcher would otherwise be the starting
    state. Loopback bypasses the bearer middleware, so no token is needed.
    """
    page.request.post(f"{base_url}/api/config", data={"coding_hidden_agents": []})


def _anchor(page: Page, app_id: str = "alpha"):
    return page.locator(f'.coding-item[data-id="{app_id}"] .project-menu-anchor')


def _menu(page: Page):
    """The open ⋯ menu, whichever row opened it (it is mounted on <body>)."""
    return open_row_menu(page)


def _rebuild_coding_rows(authed_page: Page, posted: dict) -> None:
    """Poll the apps list: an unchanged answer keeps the rows, a changed one rebuilds them."""
    # A marker on the row's node says whether a poll replaced it. By name: the
    # Jobs poll shares the 4 s period and is armed first, so the period alone
    # returns before boot's `lists` has armed the apps poll (#1405).
    _fake_clock.wait_for_interval(authed_page, 4_000, calls="fetchApps")
    authed_page.evaluate(
        "() => { document.querySelector('.coding-item[data-id=\"alpha\"]').__beforePoll = true; }"
    )
    # An unchanged answer redraws nothing.
    for _ in range(2):
        with authed_page.expect_response("**/api/apps"):
            _fake_clock.advance(authed_page, 4_000)
    flush_requests(authed_page)
    assert authed_page.evaluate(
        "() => !!document.querySelector('.coding-item[data-id=\"alpha\"]').__beforePoll"
    ), "an unchanged apps answer rebuilt the Coding list"
    # A changed one does, so the survival checks below run on a rebuilt row.
    posted["added_at"] = "2026-01-01"
    for _ in range(10):
        _fake_clock.advance(authed_page, 4_000)
        if authed_page.evaluate(
            "() => !document.querySelector('.coding-item[data-id=\"alpha\"]').__beforePoll"
        ):
            break
    else:
        raise AssertionError("the apps poll never rebuilt the Coding list on the fake clock")


def test_row_carries_three_controls_and_the_menu_holds_the_rest(
    authed_page: Page, base_url: str
) -> None:
    posted = _install_routes(authed_page, vscode_available=True)
    _reset_visibility(authed_page, base_url)
    _fake_clock.install(authed_page)
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    _open_projects(authed_page)

    expect(_anchor(authed_page)).to_be_enabled(timeout=5_000)

    # Order contract (#1128, the action-row): the leading star, the row
    # itself (which launches the favourite agent), the ⋯ kebab — three
    # controls, nothing else. One synchronous evaluate() so the read can't
    # straddle the ~4 s apps re-render (#680).
    marks = authed_page.evaluate(
        """() => Array.from(
            document.querySelectorAll('.coding-item[data-id="alpha"] > button')
        ).map(el => el.classList.contains('star-btn')
            ? 'star'
            : (el.dataset.agent || 'github'))"""
    )
    assert marks == ["star", "claude", "vscode"], marks
    expect(_menu(authed_page)).to_be_hidden()

    _anchor(authed_page).click()
    menu = _menu(authed_page)
    expect(menu).to_be_visible()
    expect(_anchor(authed_page)).to_have_attribute("aria-expanded", "true")
    # Everything that left the row is here, non-favourite launches first,
    # then GitHub, then the three project actions #977 put here.
    expect(menu.locator(".row-menu-label")).to_have_text(
        [
            "Codex CLI",
            "GitHub issues",
            "Open in VS Code",
            "Show diff",
            "Open folder",
        ]
    )

    # -- was test_menu_closes_on_escape_outside_tap_and_survives_a_rerender
    # (merged in #1215; before the POST taps below, which it leaves the menu
    # open for) --
    anchor = _anchor(authed_page)
    authed_page.keyboard.press("Escape")
    expect(_menu(authed_page)).to_be_hidden()
    expect(anchor).to_have_attribute("aria-expanded", "false")

    anchor.click()
    expect(_menu(authed_page)).to_be_visible()
    # An outside tap closes it: the page header's title, outside the menu at
    # every layout (on a wide window the page's top-left corner is the nav
    # rail, #1135).
    authed_page.locator("#paneClaude .home-title").click()
    expect(_menu(authed_page)).to_be_hidden()

    # Survives the list rebuild a changed apps answer brings: the open row's
    # key is remembered and the menu reopens on the rebuilt row.
    anchor.click()
    expect(_menu(authed_page)).to_be_visible()
    _rebuild_coding_rows(authed_page, posted)
    expect(_menu(authed_page)).to_be_visible()
    expect(_anchor(authed_page)).to_have_attribute("aria-expanded", "true")

    # Open in VS Code: #802's POST, unchanged, and the menu closes on the tap.
    menu.locator("[data-item=project-vscode-btn]").click()
    expect(authed_page.locator("#toast")).to_contain_text("alpha.code-workspace", timeout=5_000)
    assert posted["vscode"] and posted["vscode"][0].endswith("/api/claude-code/vscode/alpha")
    expect(menu).to_be_hidden()

    # Open folder: its own POST, toast names Explorer.
    _anchor(authed_page).click()
    menu.locator("[data-item=project-folder-btn]").click()
    expect(authed_page.locator("#toast")).to_contain_text("Explorer", timeout=5_000)
    assert posted["folder"] and posted["folder"][0].endswith("/api/claude-code/folder/alpha")
    expect(menu).to_be_hidden()


def test_vscode_item_disabled_when_cli_missing_and_the_favorite_dropdown_moves_the_button(
    authed_page: Page, base_url: str
) -> None:
    """The VS Code item is greyed with a hint when the `code` CLI is missing,
    and Show changes is offered only for a git repository.

    #1070 — the Favorite agent picker (Settings › Launch defaults since
    #1435) owns the row button. The favourite is chosen explicitly, never
    derived from usage: a button that relocates on its own is worse than one
    in the wrong place. Changing it swaps which agent is on the row and drops
    the previous favourite into the ⋯ menu, with no reload — and it persists,
    because it is a config write like the visibility switches it sits beside.
    The picker is generated from the live registry (the same contract as
    renderAgentVisibility, #666): with /api/agents mocked to two agents, it
    has exactly two options and no hand-written third.
    """
    posted = _install_routes(authed_page, vscode_available=False)
    _reset_visibility(authed_page, base_url)
    authed_page.request.post(
        f"{base_url}/api/config", data={"coding_favorite_agent": "claude"}
    )
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    _open_projects(authed_page)

    _anchor(authed_page).click()
    item = _menu(authed_page).locator("[data-item=project-vscode-btn]")
    expect(item).to_be_disabled(timeout=5_000)
    expect(item).to_have_attribute("title", "Visual Studio Code is not installed")
    expect(_menu(authed_page).locator("[data-item=project-changes-btn]")).to_have_count(1)
    authed_page.keyboard.press("Escape")
    assert posted["vscode"] == []

    # `plain` isn't a git repo (mocked git-status): no Show changes item,
    # the other two still there.
    _anchor(authed_page, "plain").click()
    menu = _menu(authed_page)
    expect(menu).to_be_visible()
    expect(menu.locator("[data-item=project-changes-btn]")).to_have_count(0)
    expect(menu.locator("[data-item=project-folder-btn]")).to_have_count(1)
    authed_page.keyboard.press("Escape")

    _assert_the_favorite_dropdown_moves_the_button(authed_page, base_url)


def _assert_the_favorite_dropdown_moves_the_button(authed_page: Page, base_url: str) -> None:
    """Swap the favourite from Claude to Codex in Settings and read the row,
    the ⋯ menu and the stored config."""
    open_settings_sheet(authed_page, "launchDefaultsSheet")
    picker = authed_page.locator("#codingFavoriteAgent")
    expect(picker).to_have_value("claude", timeout=5_000)
    # Generated from the registry, not hand-written per agent.
    expect(picker.locator("option")).to_have_text(["Claude Code", "Codex CLI"])

    row_btn = authed_page.locator('.coding-item[data-id="alpha"] .action-row-main')
    expect(row_btn).to_have_attribute("data-agent", "claude")

    # Swap the favourite → the row launches Codex instead, no reload.
    picker.select_option("codex")
    # An open modal sheet makes the rows and the ⋯ anchor inert: close it and
    # return from Settings to the Coding tab before touching the row.
    close_settings_sheets(authed_page)
    close_settings(authed_page)
    expect(
        authed_page.locator(
            '.coding-item[data-id="alpha"] .action-row-main[data-agent="codex"]'
        )
    ).to_have_count(1, timeout=5_000)
    # The row still carries exactly three controls.
    expect(
        authed_page.locator('.coding-item[data-id="alpha"] > button')
    ).to_have_count(3)

    # Claude is now the one in the menu, and Codex is not repeated there.
    _anchor(authed_page).click()
    menu = _menu(authed_page)
    expect(menu).to_be_visible()
    expect(menu.locator('[data-item=project-launch-btn][data-agent="claude"]')).to_have_count(1)
    expect(menu.locator('[data-item=project-launch-btn][data-agent="codex"]')).to_have_count(0)
    authed_page.keyboard.press("Escape")

    # Persisted server-side, not a client-side illusion.
    stored = authed_page.request.get(f"{base_url}/api/config").json()
    assert stored["coding_favorite_agent"] == "codex", stored["coding_favorite_agent"]


def test_menu_is_not_hideable_and_the_favorite_stays_on_the_row_when_hidden(
    authed_page: Page, base_url: str
) -> None:
    """#1070 — the ⋯ menu stopped being hideable, deliberately.

    Under #666 the `vscode` pseudo-id hid the whole menu, which was safe
    while the menu held only VS Code / Show changes / Open folder. It now
    also holds a launch row for every non-favourite agent and the GitHub
    row, so hiding it would strand them with no other route. The switch is
    therefore gone from the Visible-agents list, and a `vscode` value left
    in an existing config is honoured as a no-op rather than migrated away
    — that is what this asserts, because "hidden list still contains
    vscode" is the state every launcher that ran #666 is actually in.

    "Visible agents" governs the menu, not the row's one button: hiding the
    favourite would otherwise leave the row with no launch affordance at
    all, which is the failure #1040 had to repair on the session row. The
    favourite is rendered regardless of the hidden list.
    """
    _install_routes(authed_page, vscode_available=True)
    # The state an existing launcher is in: `vscode` sitting in the stored
    # hidden list from #666.
    authed_page.request.post(
        f"{base_url}/api/config", data={"coding_hidden_agents": ["vscode"]}
    )
    authed_page.request.post(
        f"{base_url}/api/config", data={"coding_favorite_agent": "claude"}
    )
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    _open_surfaces(authed_page)

    # No switch offers to hide it any more …
    expect(authed_page.locator('[data-visibility-toggle="claude"]')).to_have_count(
        1, timeout=5_000
    )
    expect(authed_page.locator('[data-visibility-toggle="vscode"]')).to_have_count(0)
    # … and the stored value does not hide it either.
    expect(_anchor(authed_page)).to_have_count(1)
    menu = _menu(authed_page)
    _anchor(authed_page).click()
    expect(menu).to_be_visible()
    expect(menu.locator("[data-item=project-vscode-btn]")).to_have_count(1)

    # The stored value survives untouched — nothing migrated it away.
    stored = authed_page.request.get(f"{base_url}/api/config").json()
    assert "vscode" in stored["coding_hidden_agents"], stored["coding_hidden_agents"]

    # Every agent hidden: the favourite is still the row's own launch.
    authed_page.request.post(
        f"{base_url}/api/config",
        data={"coding_hidden_agents": ["claude", "codex", "github"]},
    )
    authed_page.reload(wait_until="domcontentloaded")
    _open_projects(authed_page)
    expect(
        authed_page.locator(
            '.coding-item[data-id="alpha"] .action-row-main[data-agent="claude"]'
        )
    ).to_have_count(1, timeout=5_000)
    _anchor(authed_page).click()
    menu = _menu(authed_page)
    expect(menu).to_be_visible()
    # …and never repeated inside the menu, hidden or not.
    expect(menu.locator("[data-item=project-launch-btn]")).to_have_count(0)
    expect(menu.locator("[data-item=project-github-btn]")).to_have_count(0)
    # The three project actions are not agents and stay put.
    expect(menu.locator("[data-item=project-vscode-btn]")).to_have_count(1)
