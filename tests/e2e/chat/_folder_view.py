"""The folder view a Chat folder chip opens, against stubbed routes.

Called from ``test_chat_file_chips.py``, whose booted Chat and probe stub it
shares. Every path and file here is synthetic.
"""
from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import Locator, Page, expect

from tests.e2e.fixtures.waits import stable_eval

FOLDER = "C:/tmp/shots"
PROBE = {"ok": True, "path": FOLDER, "name": "shots", "kind": "folder", "size": 0}
_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082"
)


def _entry(name: str, kind: str | None = None, *, folder: bool = False, viewable: bool = False,
           parent: str = FOLDER) -> dict:
    return {"name": name, "path": parent + "/" + name, "type": "folder" if folder else "file",
            "size": None if folder else 2048, "modified": 1_789_000_000, "kind": kind,
            "viewable": viewable, "reason": None if viewable or folder else "this file type can’t be viewed"}


_LISTINGS = {
    FOLDER: [
        _entry("raw", folder=True),
        _entry("a-very-long-report-file-name-that-cannot-fit-a-phone-row-in-one-line.md",
               "markdown", viewable=True),
        _entry("blob.txt", "text", viewable=True),
        _entry("pic.png", "image", viewable=True),
        _entry("tool.exe"),
    ],
    FOLDER + "/raw": [_entry("run.log", "text", viewable=True, parent=FOLDER + "/raw")],
}

_FIT = """
(dlg) => {
  const body = dlg.querySelector('#folderViewBody');
  const rows = [...dlg.querySelectorAll('.folder-entry')];
  return {side: body.scrollWidth - body.clientWidth,
          card: dlg.querySelector('.detail-card').scrollWidth - dlg.querySelector('.detail-card').clientWidth,
          row: Math.min(...rows.map(r => r.getBoundingClientRect().height))};
}
"""


class _FolderRoutes:
    """The three folder routes; ``on_pc`` is what the listing claims."""

    def __init__(self, page: Page, sid: str) -> None:
        self.on_pc = False
        self.opens: list[dict] = []
        base = r".*/api/claude-code/sessions/" + sid + r"/files/folder"
        page.route(re.compile(base + r"\?.*"), self._list)
        page.route(re.compile(base + r"/raw\?.*"), self._raw)
        page.route(re.compile(base + r"/open$"), self._open)

    def _list(self, route) -> None:
        path = parse_qs(urlparse(route.request.url).query)["path"][0]
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "path": path, "name": path.rsplit("/", 1)[-1], "entries": _LISTINGS[path],
            "hidden": 2 if path == FOLDER else 0, "more": 0, "on_pc": self.on_pc,
        }))

    def _raw(self, route) -> None:
        name = parse_qs(urlparse(route.request.url).query)["path"][0].rsplit("/", 1)[-1]
        if name == "blob.txt":
            route.fulfill(status=415, content_type="application/json", body=json.dumps(
                {"detail": {"reason": "content_mismatch", "message": "the file is binary, not text"}}))
        elif name == "pic.png":
            route.fulfill(status=200, content_type="image/png", body=_PNG)
        else:
            route.fulfill(status=200, content_type="text/plain", body=b"# Shot notes\n")

    def _open(self, route) -> None:
        self.opens.append(json.loads(route.request.post_data or "{}"))
        route.fulfill(status=200, content_type="application/json", body='{"opened": true}')


def _check_the_chip_is_in_the_link_colour(page: Page, chip: Locator, off: Locator) -> None:
    """Actionable is the accent the file chips use; refused stays grey."""
    expect(chip).not_to_have_class(re.compile(r"tr-file-chip-off"))
    expect(chip).to_have_accessible_name("Open folder shots")
    expect(chip.locator("svg.icon use")).to_have_attribute("href", "#i-folder")
    colour = "e => getComputedStyle(e).color"
    link = ("e => { const p = document.createElement('i'); p.style.color = 'var(--accent-text)';"
            " e.appendChild(p); const c = getComputedStyle(p).color; p.remove(); return c; }")
    for theme in ("light", "dark"):
        page.evaluate("t => document.documentElement.setAttribute('data-theme', t)", theme)
        assert stable_eval(chip, colour) == stable_eval(chip, link), f"folder chip not blue ({theme})"
        assert stable_eval(off, colour) != stable_eval(chip, colour), f"refused chip not grey ({theme})"
    page.evaluate("document.documentElement.setAttribute('data-theme', 'light')")


def _check_entries_open_or_say_why(page: Page, view: Locator) -> None:
    toast = view.locator("#folderViewToast")
    viewer = page.locator("#htmlViewer")
    view.get_by_role("button", name="Why tool.exe can’t be viewed").click()
    expect(toast).to_contain_text("can’t be viewed")
    view.get_by_role("button", name="Open blob.txt", exact=True).click()
    expect(toast).to_contain_text("the file is binary, not text")
    expect(viewer).to_be_hidden()

    view.get_by_role("button", name=re.compile(r"^Open a-very-long")).click()
    expect(viewer).to_contain_text("Shot notes")
    # The back gesture closes the viewer only, then the view stays open.
    page.go_back()
    expect(viewer).to_be_hidden()
    expect(view).to_be_visible()
    view.get_by_role("button", name="Open pic.png", exact=True).click()
    expect(viewer.locator("img.html-viewer-image")).to_be_visible()
    page.locator("#htmlViewerClose").click()
    expect(viewer).to_be_hidden()
    expect(view).to_be_visible()


def check_folder_view(page: Page, sid: str, chip: Locator, off: Locator) -> None:
    """A folder chip opens the view with no menu: from elsewhere the one
    action is Copy path, on the PC itself it is Open in Explorer."""
    routes = _FolderRoutes(page, sid)
    page.evaluate("""() => Object.defineProperty(navigator, 'clipboard', {configurable: true,
        value: {writeText: (t) => { window.__copied = t; return Promise.resolve(); }}})""")
    _check_the_chip_is_in_the_link_colour(page, chip, off)

    chip.click()
    view = page.locator('[data-surface="chat.folder-view"]')
    expect(view).to_be_visible()
    expect(page.locator('[data-surface="chat.file-menu"]')).to_have_count(0)
    titles = view.locator(".folder-entry .action-row-title")
    expect(titles).to_have_count(5)
    expect(titles.first).to_have_text("raw")
    expect(view.locator(".folder-entry-off")).to_contain_text("not viewable")
    expect(view.locator("#folderViewNote")).to_contain_text("2 entries hidden")
    expect(view.locator("#folderViewExplorer")).to_be_hidden()
    expect(view.locator("#folderViewCopyBar")).to_be_hidden()
    for theme in ("light", "dark"):
        page.evaluate("t => document.documentElement.setAttribute('data-theme', t)", theme)
        fit = stable_eval(view, _FIT)
        assert fit["side"] <= 0 and fit["card"] <= 0 and fit["row"] >= 44, f"{theme}: {fit}"
    page.evaluate("document.documentElement.setAttribute('data-theme', 'light')")

    view.locator("#folderViewCopy").click()
    expect(view.locator("#folderViewToast")).to_contain_text("Path copied")
    assert page.evaluate("window.__copied") == FOLDER
    view.get_by_role("button", name="Copy path of pic.png").click()
    assert page.evaluate("window.__copied") == FOLDER + "/pic.png"
    _check_entries_open_or_say_why(page, view)

    up = view.locator("#folderViewUp")
    expect(up).to_be_disabled()
    view.get_by_role("button", name="Open folder raw").click()
    expect(titles).to_have_text(["run.log"])
    expect(view.locator("#folderViewPath")).to_have_text(FOLDER + "/raw")
    up.click()
    expect(titles).to_have_count(5)
    expect(up).to_be_disabled()
    page.go_back()
    expect(view).to_be_hidden()
    assert routes.opens == [], "a remote viewer never asks the PC to open anything"

    routes.on_pc = True
    chip.click()
    explorer = view.locator("#folderViewExplorer")
    expect(explorer).to_be_visible()
    expect(view.locator("#folderViewCopy")).to_be_hidden()
    expect(view.locator("#folderViewCopyBar")).to_be_visible()
    explorer.click()
    expect(view.locator("#folderViewToast")).to_contain_text("Opening in Explorer")
    assert routes.opens == [{"path": FOLDER}]
    page.locator("#folderViewClose").click()
    expect(view).to_be_hidden()
