"""Regression pin for #1126 — row names, helper copy and label casing.

A rendered UX audit found project, skill and app names breaking *inside*
words on the phone ("gitlab-to-github-migrato / r"): eight rules carried
``word-break: break-all``, which breaks anywhere even when a space is
available. Names now render on one line, truncated with an ellipsis and
never broken, and the full on-disk name rides ``title``. Paths, output tails
and meta lines keep wrapping, now via ``overflow-wrap: anywhere``, which only
breaks a word that can't fit on a line by itself.

The same audit found the helper notes set in italic at caption size (the
least legible text in the app) and mixed casing ("git / bot / you" beside
"Other / Done"; an "options" card beside "Settings"). Both are pinned here.

The same rows carry the markup the design review reads (#2457): a folder or app
name is the user's own words (``data-user-content``), a branch line never wraps,
a loopback hub address and a snake_case token are not ordinary text, and every
listing is a ``pre`` at 13px.

A name's line count is read from its text node's line boxes, so the check is
"did this text wrap", independent of font metrics. Content is synthetic.
"""
from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, Route, expect

from tests.e2e.code.test_code_row_status_age import _session
from tests.e2e.fixtures.waits import stable_read

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]

_PROJECT = "gitlab-to-github-migrator-for-the-closed-company-accounting-archive"
_BRANCH = "feat/1126-a-rather-long-branch-name-for-the-tag"
_APP = "Closed company account reconciliation dashboard with a long title"
_SKILL = "closed-company-accounting-archive-weekly-reconciliation"

# Line boxes of the first non-empty text node under `sel`, plus the title the
# name carries. Null while the element isn't laid out yet (`stable_read`).
_LINES = """
(sel) => {
  const el = document.querySelector(sel);
  if (!el || !el.getClientRects().length) return null;
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  let node = walker.nextNode();
  while (node && !node.textContent.trim()) node = walker.nextNode();
  if (!node) return null;
  const range = document.createRange();
  range.selectNodeContents(node);
  const tops = new Set(
    Array.from(range.getClientRects())
      .filter((r) => r.width > 0)
      .map((r) => Math.round(r.top))
  );
  return { lines: tops.size, title: el.getAttribute('title') || '' };
}
"""


def _json_route(page: Page, pattern, body: dict) -> None:
    page.route(
        pattern,
        lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps(body)),
    )


def _mock(page: Page) -> None:
    # Every boot() fetch ahead of git-status, which fills the Coding row's
    # context line and is the last in its serial chain: unmocked, a loaded
    # worker delivered that line after the 5 s expect default (#1247). Only
    # /api/config stays real. Mocked before goto, per the #510 convention.
    _json_route(page, re.compile(r".*/api/claude-code/sessions$"), {"sessions": []})
    _json_route(page, re.compile(r".*/api/rate-limits$"), {"quota_lines": []})
    _json_route(page, re.compile(r".*/api/ports/probe$"), {"listeners": []})
    _json_route(page, re.compile(r".*/api/status$"), {})
    _json_route(page, re.compile(r".*/api/version$"), {"git_sha": "e2e"})
    _json_route(page, re.compile(r".*/api/webauthn/status$"), {"configured": False})
    _json_route(page, "**/api/apps", {"scan_root": "", "apps": [
        {"id": "longproj", "name": _PROJECT, "kind": "claude-code",
         "project_dir": "", "added_at": "", "is_favorite": False, "repo_url": None},
        {"id": "longapp", "name": _APP, "kind": "streamlit", "bat_path": "",
         "added_at": "2026-01-01T00:00:00", "autostart": False},
    ]})
    _json_route(page, "**/api/apps/running", {"running": []})
    _json_route(page, "**/api/agents", {"agents": [
        {"id": "claude", "label": "Claude Code", "available": True, "fullscreen": False},
    ], "vscode_available": False})
    _json_route(page, re.compile(r".*/api/claude-code/git-status$"), {"projects": [
        {"id": "longproj", "is_git": True, "branch": _BRANCH, "default_branch": "main",
         "on_default_branch": False, "dirty": False},
    ]})
    _json_route(page, re.compile(r".*/api/life-os/recap-status$"), {
        "available": False, "ledger_exists": False, "age_days": None,
        "staleness": "fresh", "proposal_pending": False, "proposal_name": None,
    })
    _json_route(page, re.compile(r".*/api/life-os/skills(\?.*)?$"), {
        "available": True, "life_os_dir": "", "skills": [{
            "id": "longskill", "name": _SKILL, "command": "longskill",
            "description": "Synthetic.", "skill_md": ".claude/skills/longskill/SKILL.md",
        }],
    })


def _assert_one_line(page: Page, sel: str, full_name: str) -> None:
    for width in (320, 430):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_timeout(150)
        m = stable_read(lambda: page.evaluate(_LINES, sel))
        assert m is not None, f"{sel} not rendered at {width}px"
        assert m["lines"] == 1, (
            f"at {width}px {sel} wraps onto {m['lines']} lines — a name must "
            "stay on one line, truncated, never broken mid-word (#1126)"
        )
        assert m["title"].startswith(full_name), (
            f"{sel} is truncated but its title {m['title']!r} does not carry "
            "the full name"
        )


def _assert_project_skill_and_app_names_stay_on_one_line(page: Page) -> None:
    """Formerly ``test_project_skill_and_app_names_stay_on_one_line`` (#1215):
    run on a page loaded at the projection's own viewport, as it was written;
    each name check then sets its own 320 and 430px widths."""
    # Coding tab (the default): a long project name; since #1128 its long
    # branch rides the row's context line instead of sharing the title's.
    page.locator("details.projects-card").evaluate("el => { el.open = true; }")
    project = page.locator('.coding-item[data-id="longproj"] .action-row-title')
    expect(project).to_be_visible()
    expect(page.locator('.coding-item[data-id="longproj"] .action-row-meta')).to_be_visible()
    _assert_one_line(page, '.coding-item[data-id="longproj"] .action-row-title', _PROJECT)

    page.locator("#tabLifeOS").click()
    expect(page.locator("#lifeOsList li.lifeos-item[data-id='longskill']")).to_be_visible()
    _assert_one_line(page, "#lifeOsList li.lifeos-item[data-id='longskill'] .action-row-title", _SKILL)

    page.locator("#tabApps").click()
    card = page.locator(".apps-list-card")
    if card.get_attribute("open") is None:
        card.locator("summary").click()
    expect(page.locator("#appsList .action-row-title")).to_be_visible()
    _assert_one_line(page, "#appsList .action-row-title", _APP)


def _loopback_hub(route: Route) -> None:
    if route.request.method != "GET":
        route.continue_()
        return
    response = route.fetch()
    route.fulfill(response=response,
                  json={**response.json(),
                        "llm_hub_in_use": {"url": "http://127.0.0.1:8000", "source": "default", "reason": ""}})


def _mock_app_owned_markup(page: Page) -> None:
    _json_route(page, re.compile(r".*/api/claude-code/sessions$"), {"sessions": [
        _session("s-snake", "demo", "working", 60, manual_title="fix demo_module paths"),
    ]})
    page.route("**/api/config", _loopback_hub)


def _assert_app_owned_markup(page: Page) -> None:
    project = page.locator('.coding-item[data-id="longproj"]')
    expect(project.locator(".action-row-title")).to_have_attribute("data-user-content", "")
    expect(project.locator(".action-row-meta-text")).to_have_text("on " + _BRANCH)
    # Cut on a phone, so the whole line rides its title, as a cut name does.
    expect(project.locator(".action-row-meta-text")).to_have_attribute("title", "on " + _BRANCH)
    expect(page.locator('#appsList .app-row[data-id="longapp"] .action-row-title')
           ).to_have_attribute("data-user-content", "")
    expect(page.locator('#sessionsList li[data-session-id="s-snake"] .action-row-title code')
           ).to_have_text("demo_module")
    expect(page.locator('[data-settings-value="hub"]')).to_have_text("This PC")

    listings = page.evaluate("""() => {
      const made = ['jobs-output-tail', 'jobs-webhook-payload-body'].map(name => {
        const el = document.body.appendChild(document.createElement('pre'));
        el.className = name;
        return el;
      });
      const all = [...document.querySelectorAll('.flags-preview'), ...made];
      const out = all.map(el => [el.tagName, getComputedStyle(el).fontSize]);
      made.forEach(el => el.remove());
      return out;
    }""")
    assert listings == [["PRE", "13px"]] * 8, listings


def test_helper_notes_are_upright_and_labels_sentence_cased(
    authed_page: Page, base_url: str
) -> None:
    """The row names at 320 and 430px, then helper copy and label casing at
    390px (#1215 merged the names test in: same mocks). Each half keeps the
    page state it was written against: the names half loads at the
    projection's own viewport, the helper half reloads at 390px."""
    _mock(authed_page)
    # Week-only savings: the badge's longest wording (#1191).
    _json_route(authed_page, re.compile(r".*/api/context-filter$"), {
        "mode": {"available": False}, "harnesses": [],
        "stats": {"available": True, "today": {"tokens_saved": 0},
                  "last_7_days": {"tokens_saved": 123456}},
    })
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    _assert_project_skill_and_app_names_stay_on_one_line(authed_page)

    authed_page.set_viewport_size({"width": 390, "height": 844})
    _mock_app_owned_markup(authed_page)
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    # The first half left the Apps tab open, and the tab now survives a
    # reload (#1131), so choose Code rather than assume it is the default.
    authed_page.locator("#tabClaude").click()

    # The Code tab's lines say what they are, whole words, on one line
    # (#1191): the context filter's savings, the Usage card's footer since
    # #1434 (the green badge is gone).
    expect(authed_page.locator("#codingFilterSavedBadge")).to_have_count(0)
    for sel, text in (("#codingUsageFooter",
                       "Context filter saved 123.5k tokens in 7 days"),):
        expect(authed_page.locator(sel)).to_have_text(text)
        m = stable_read(lambda: authed_page.evaluate(_LINES, sel))
        assert m is not None and m["lines"] == 1, f"{sel} wraps at 390px: {m}"

    # The card footnotes are .group-footer lines since #1437 (the last
    # .launcher-note went with the Apps tab rework).
    note = authed_page.locator(".group-footer").first
    expect(note).to_have_css("font-style", "normal")
    expect(note).to_have_css("font-weight", "400")

    for section, label in (("#boardColBacklog", "Backlog"),
                           ("#boardColClaude", "Claude's turn"),
                           ("#boardColYours", "Your turn"),
                           ("#boardColOther", "PRs and jobs"),
                           ("#boardColDone", "Done today")):
        expect(authed_page.locator(f"{section} .collapse-title")).to_have_text(label)

    _assert_app_owned_markup(authed_page)
