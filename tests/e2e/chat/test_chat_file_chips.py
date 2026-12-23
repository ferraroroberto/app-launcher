"""#1478 — a reply's mention of a file this session edited is a file chip.

Step 5/6 of #1472. Pinned against a stubbed transcript (every path and line
synthetic):

* a code span or bare path naming an edited file (its whole path, or its name
  with any folders above it, unique among the edited files) becomes a chip
  with the file glyph and the file's name, a line reference kept; a name two
  edited files share, a file not edited, a URL and a fenced listing stay as
  they were;
* the chip is the code chip in the accent: same height in the line, accent
  fill, and nothing scrolls sideways at 390px, light and dark;
* a chip's tap opens its menu; Show changes there, in the turn that edited
  the file, opens Changed files on This turn, focused on it, with no request;
  in a later turn it opens the whole session's list, focused on it;
* a name the probe says may be shown (not edited) is a chip whose menu opens
  or downloads it; a path the probe refused, a secret file among them, is a
  muted chip whose menu says why and never fetches it;
* an Antigravity reply's ``file:`` link (#3107) is a chip judged by its
  target and named by its text, a target broken across lines included;
* a folder's chip is in the link colour and opens the folder view with no
  menu (``_folder_view.py``); bare prose punctuation is never asked about;
* a file edited after the reply named it links on the tick the edit arrives;
* an open chip menu stays open through ticks that redraw no chip, or redraw
  its chip in place, and closes once its chip has left the page;
* an edited file named by a short name is probed by its own path, so its menu
  opens and downloads it, not another file of that short name, and a refused
  one greys Open and Download and says why;
* the Life OS conversation viewer, which shares the renderer, has no chips
  (``test_chat_edited_card.py``'s Life OS test, one viewer for both).
"""
from __future__ import annotations

import json as _json
import re
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from src.session_view.files.outbox import ANYWHERE_HINT, OUTSIDE_MESSAGE
from src.transcript_flavors.antigravity import antigravity_entries
from tests.e2e import _fake_clock
from tests.e2e._surface import surface
from tests.e2e.chat import _folder_view
from tests.e2e.chat.test_chat_edited_card import (
    _POLL_MS,
    _ROOT,
    _SID,
    _boot,
    _edit,
    _Stub,
    _turn,
)
from tests.e2e.fixtures.waits import stable_eval

pytestmark = pytest.mark.smoke

_REPLY = (
    "Reworked `queue.ts` and `src/ui/a.ts:12`, see src/net/queue.ts. and README.md.\n\n"
    "Left `a.ts` alone (two edited files share it), and `src/other.ts` was never edited.\n\n"
    "Docs: https://example.com/src/net/queue.ts\n\n"
    "```\nqueue.ts\n```"
)

_NEWEST = [
    _turn("user", "rework the queue", 10),
    _edit(20, "src/net/queue.ts", 3, 0),
    _edit(30, "src/ui/a.ts", 1, 1),
    _edit(40, "src/legacy/a.ts", 2, 0),
    _edit(50, "README.md", 2, 0, verb="wrote", created=True),
    _turn("assistant", _REPLY, 60),
    _turn("user", "and the queue?", 70),
    _turn("assistant", "Still in `queue.ts`.", 80),
    _turn("user", "write the report", 90),
    _turn("assistant", "Wrote C:/tmp/report.md and left `out/keys.txt` alone; see `docs/notes.md:3` and `app/.env`.", 100),
    _turn("user", "and the shots?", 110),
    _turn("assistant", "They are in `C:/tmp/shots/`, not ./ or / alone.", 120),
]

# Antigravity names a file as a ``file:`` markdown link: the fixture's steps,
# read by its own flavour, after the replies above.
_AGY_STEPS = (Path(__file__).resolve().parents[2] / "fixtures" / "agy_file_links.jsonl").read_text("utf-8")
_NEWEST += [
    _turn("user", "and the run?", 130),
    *antigravity_entries([(131 + i, line) for i, line in enumerate(_AGY_STEPS.splitlines())]),
]
_AGY_SHOWN = ["E:/x/demo/" + p for p in (
    "src/loader.py", "assets", "out/preview.html", "REPORT.md", "lora_output/char_v1/train_log.log",
)] + ["E:/x/name.md", "E:/x/name.log"]

_MD = b"# Weekly report\n\nAll green.\n"
_QUEUE = _ROOT + "/src/net/queue.ts"   # the edited file `queue.ts` names


class _ProbeStub(_Stub):
    """The base stub, whose probe answers for the third reply's names (two the
    launcher may show, one out of reach) and, by full path, for two edited
    files: one shown, one gone. An unedited `queue.ts` also sits at the root."""

    def __init__(self, *args, **kw) -> None:
        super().__init__(*args, **kw)
        self.probe = {
            "C:/tmp/report.md": {"ok": True, "path": "C:/tmp/report.md", "name": "report.md",
                                 "kind": "markdown", "size": len(_MD)},
            "docs/notes.md": {"ok": True, "path": "/proj/docs/notes.md", "name": "notes.md",
                              "kind": "markdown", "size": 6},
            "out/keys.txt": {"ok": False, "reason": "out_of_root",
                             "message": f"{OUTSIDE_MESSAGE}; {ANYWHERE_HINT}"},
            _QUEUE: {"ok": True, "path": _QUEUE, "name": "queue.ts", "kind": "text", "size": 12},
            "queue.ts": {"ok": True, "path": _ROOT + "/queue.ts", "name": "queue.ts",
                         "kind": "text", "size": 10},
            _ROOT + "/README.md": {"ok": False, "reason": "not_found", "message": "no file at that path"},
            "C:/tmp/shots/": _folder_view.PROBE,
            "app/.env": {"ok": False, "reason": "secret_file",
                         "message": "secret files (keys, .env, credentials) are not opened here"},
            "E:/x/demo/out/manifest.json": {"ok": False, "reason": "out_of_root", "message": "outside"},
            **{p: {"ok": True, "path": p, "kind": "text", "size": 1} for p in _AGY_SHOWN},
        }
        self.raw = {"C:/tmp/report.md": ("text/plain", _MD),
                    _QUEUE: ("text/plain", b"edited queue"),
                    _ROOT + "/queue.ts": ("text/plain", b"root queue")}


def _replies(page: Page):
    return page.locator("#transcriptList .tr-reply")


@pytest.mark.iphone
def test_a_reply_links_named_files_and_each_chip_menu_offers_what_it_can(
    authed_page: Page, base_url: str
) -> None:
    page = authed_page
    stub = _boot(page, base_url, _NEWEST, cursor=None, stub_cls=_ProbeStub)
    first = _replies(page).first
    chips = first.locator(".tr-file-chip")
    expect(chips.locator(".tr-file-chip-name")).to_have_text(["queue.ts", "a.ts:12", "queue.ts", "README.md"])
    expect(chips.first).to_have_attribute("title", re.compile(r"/src/net/queue\.ts$"))
    expect(chips.first).to_have_accessible_name("Actions for queue.ts")
    expect(chips.first.locator("svg.icon")).to_have_count(1)
    # Ambiguous, never edited, a URL and a listing stay as they were.
    expect(first.locator("p code")).to_have_text(["a.ts", "src/other.ts"])
    expect(first.locator("a[href]")).to_have_text("https://example.com/src/net/queue.ts")
    expect(first.locator("pre code")).to_have_text("queue.ts")
    # The bare path keeps its trailing full stop outside the chip.
    expect(first).to_contain_text("queue.ts. and README.md.")
    expect(_replies(page).nth(1).locator(".tr-file-chip-name")).to_have_text("queue.ts")

    fit = """
    (reply) => {
      const box = document.getElementById('transcriptBody');
      const chip = reply.querySelector('.tr-file-chip');
      const code = reply.querySelector('code');
      const cs = getComputedStyle(chip);
      return {chip: chip.getBoundingClientRect().height, code: code.getBoundingClientRect().height,
              bg: cs.backgroundColor, codeBg: getComputedStyle(code).backgroundColor,
              reply: reply.scrollWidth - reply.clientWidth, body: box.scrollWidth - box.clientWidth};
    }
    """
    for theme in ("light", "dark"):
        page.evaluate("t => document.documentElement.setAttribute('data-theme', t)", theme)
        m = stable_eval(first, fit)
        assert abs(m["chip"] - m["code"]) <= 2, f"the chip and the code chip differ in height ({theme}): {m}"
        assert m["bg"] not in ("rgba(0, 0, 0, 0)", m["codeBg"]), f"the chip is not on the accent ({theme}): {m}"
        assert m["reply"] <= 0 and m["body"] <= 0, f"sideways scroll ({theme}): {m}"
    page.evaluate("document.documentElement.setAttribute('data-theme', 'light')")

    # In the turn that edited it: This turn, focused, drawn from the page.
    chips.nth(1).click()
    menu = page.locator('[data-surface="chat.file-menu"]')
    expect(menu.get_by_role("menuitem")).to_have_text(["Show changes", "Copy path"])
    surface(page, "chat.file-menu")
    menu.get_by_role("menuitem", name="Show changes").click()
    expect(page.locator("#changesOverlay")).to_be_visible()
    scope = page.locator("#changesList .chg-scope-btn")
    expect(scope.first).to_have_attribute("aria-pressed", "true")
    focus = page.locator("#changesList .chg-file.chg-focus")
    expect(focus.locator(".chg-base")).to_have_text("a.ts")
    expect(focus.locator(".chg-dir")).to_have_text("src/ui")
    expect(focus).to_have_js_property("open", True)
    assert stub.changes == [], "This turn is drawn from the loaded steps"
    page.locator("#changesClose").click()
    expect(page.locator("#changesOverlay")).to_be_hidden()

    # In a later turn: the whole session, focused on the file.
    _replies(page).nth(1).locator(".tr-file-chip").click()
    menu.get_by_role("menuitem", name="Show changes").click()
    expect(page.locator("#changesList .chg-summary")).to_contain_text("from this session’s transcript")
    expect(focus.locator(".chg-base")).to_have_text("queue.ts")
    expect(focus).to_have_js_property("open", True)
    assert any(u.endswith("/changed-files") for u in stub.changes), stub.changes
    page.locator("#changesClose").click()
    expect(page.locator("#changesOverlay")).to_be_hidden()
    _edited_chips_open_the_edited_file(page, stub)
    _probed_chips_open_download_or_say_why(page, stub)
    _file_links_are_chips_named_by_the_link(page)
    assert not {"./", "/"} & set(stub.probes[0]), stub.probes
    _folder_view.check_folder_view(
        page, _SID, _replies(page).nth(3).locator(".tr-file-chip"),
        _replies(page).nth(2).locator(".tr-file-chip-off").first,
    )


def _file_links_are_chips_named_by_the_link(page: Page) -> None:
    """The Antigravity replies, after the four above."""
    chips = page.locator("#transcriptList .tr-reply .tr-file-chip[title^='E:/x/']")
    expect(chips.locator(".tr-file-chip-name")).to_have_text([
        "loader.py", "assets", "preview.html", "manifest.json", "the report",
        "name.md", "name.log", "train_log.log",
    ])
    expect(chips.nth(3)).to_have_class(re.compile(r"tr-file-chip-off"))
    for i in (4, 5, 6):
        expect(_replies(page).nth(i)).not_to_contain_text("](")
        expect(_replies(page).nth(i)).not_to_contain_text("file:")


def _edited_chips_open_the_edited_file(page: Page, stub: _ProbeStub) -> None:
    """The first reply's edited names, probed by the edited files' paths."""
    chips = _replies(page).first.locator(".tr-file-chip")
    menu = page.locator('[data-surface="chat.file-menu"]')
    chips.first.click()
    expect(menu.get_by_role("menuitem")).to_have_text(["Open", "Download", "Show changes", "Copy path"])
    menu.get_by_role("menuitem", name="Open").click()
    viewer = page.locator("#htmlViewer")
    expect(viewer).to_contain_text("edited queue")
    # A plain text file's Copy gives the file itself, not the listing it is drawn in.
    page.evaluate("""() => Object.defineProperty(navigator, 'clipboard', {configurable: true,
        value: {writeText: (t) => { window.__copied = t; return Promise.resolve(); }}})""")
    expect(viewer.locator("#htmlViewerCopyRendered")).to_be_hidden()
    viewer.locator("#htmlViewerCopy").click()
    expect(viewer.locator("#htmlViewerToast")).to_have_text("Copied")
    assert page.evaluate("window.__copied") == "edited queue"
    page.locator("#htmlViewerClose").click()
    expect(viewer).to_be_hidden()
    chips.first.click()
    with page.expect_download() as got:
        menu.get_by_role("menuitem", name="Download").click()
    assert got.value.suggested_filename == "queue.ts"
    assert stub.raws and all("src%2Fnet%2Fqueue.ts" in u for u in stub.raws), stub.raws

    # An edited file the probe refuses: greyed, and the header says why.
    gone = chips.nth(3)
    expect(gone).not_to_have_class(re.compile(r"tr-file-chip-off"))
    gone.click()
    expect(menu).to_contain_text("no file at that path")
    expect(menu.get_by_role("menuitem", name="Open")).to_have_attribute("aria-disabled", "true")
    expect(menu.get_by_role("menuitem", name="Download")).to_have_attribute("aria-disabled", "true")
    expect(menu.get_by_role("menuitem", name="Show changes")).to_have_count(1)
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    stub.raws.clear()


def _probed_chips_open_download_or_say_why(page: Page, stub: _ProbeStub) -> None:
    """The third reply: names the session did not edit, as the probe answered."""
    reply = _replies(page).nth(2)
    chips = reply.locator(".tr-file-chip")
    # Every name went in one probe, asked once.
    expect(chips.locator(".tr-file-chip-name")).to_have_text(["report.md", "keys.txt", "notes.md:3", ".env"])
    asked = {"C:/tmp/report.md", "out/keys.txt", "docs/notes.md", _QUEUE}
    assert len(stub.probes) == 1 and set(stub.probes[0]) >= asked, stub.probes

    # Out of reach: muted, its menu says why, and nothing is fetched.
    off = chips.nth(1)
    expect(off).to_have_class(re.compile(r"tr-file-chip-off"))
    off.click()
    menu = page.locator('[data-surface="chat.file-menu"]')
    expect(menu).to_contain_text("outside the session's folder")
    expect(menu).to_contain_text("turn on “Open files anywhere” in Settings")
    expect(menu.get_by_role("menuitem", name="Open")).to_have_attribute("aria-disabled", "true")
    expect(menu.get_by_role("menuitem", name="Download")).to_have_attribute("aria-disabled", "true")
    expect(menu.get_by_role("menuitem", name="Show changes")).to_have_count(0)
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)

    # A secret file: muted too, and its menu says why.
    secret = chips.nth(3)
    expect(secret).to_have_class(re.compile(r"tr-file-chip-off"))
    secret.click()
    expect(menu).to_contain_text("secret files")
    expect(menu.get_by_role("menuitem", name="Open")).to_have_attribute("aria-disabled", "true")
    expect(menu.get_by_role("menuitem", name="Download")).to_have_attribute("aria-disabled", "true")
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    assert stub.raws == [], "a refused path is never fetched"

    # In reach: the menu is on screen at phone width, Open shows the file.
    chips.first.click()
    expect(menu.get_by_role("menuitem")).to_have_text(["Open", "Download", "Copy path"])
    box = stable_eval(menu, "m => { const r = m.getBoundingClientRect(); return [r.left, r.right, r.top, r.bottom]; }")
    vw, vh = page.viewport_size["width"], page.viewport_size["height"]
    assert box[0] >= 0 and box[1] <= vw and box[2] >= 0 and box[3] <= vh, f"menu off screen: {box}"
    menu.get_by_role("menuitem", name="Open").click()
    viewer = page.locator("#htmlViewer")
    expect(viewer).to_be_visible()
    expect(viewer).to_contain_text("Weekly report")
    page.locator("#htmlViewerClose").click()
    expect(viewer).to_be_hidden()

    # Download saves the same bytes under the file's name.
    chips.first.click()
    with page.expect_download() as got:
        menu.get_by_role("menuitem", name="Download").click()
    assert got.value.suggested_filename == "report.md"
    assert all("path=C%3A%2Ftmp%2Freport.md" in u for u in stub.raws), stub.raws


class _LiveStub(_Stub):
    """The base stub, whose next live tick appends ``tick``, once set."""

    def __init__(self, *args, **kw) -> None:
        self.tick: list = []
        super().__init__(*args, **kw)

    def _read(self, route) -> None:
        if "after=" not in route.request.url or not self.tick:
            return super()._read(route)
        self.calls.append(route.request.url)
        # A forward read returns everything from the old tail on: the
        # message that was still pending, now settled, then what is new.
        entries = [self.newest[-1]] + self.tick
        self.newest, self.tick = self.newest + self.tick, []
        tail = self.newest[-1]["offset"]
        route.fulfill(status=200, content_type="application/json", body=_json.dumps({
            "available": True, "source": "native", "reason": None, "session_id": _SID,
            "tool_errors": "reported", "activity": None, "tail": tail, "size": tail + 1,
            "changed": True, "reset": False, "entries": entries, "pending": [],
        }))


def _next_tick(page: Page, stub: _Stub) -> None:
    """Jump the fake clock until one more live poll has gone out."""
    before = stub.ticks()
    for _ in range(5):
        _fake_clock.advance(page, _POLL_MS + 1)
        if stub.ticks() > before:
            break
    assert stub.ticks() > before, "the live poll never fired on the fake clock"


def test_a_file_edited_after_the_reply_named_it_links_when_the_edit_arrives(
    authed_page: Page, base_url: str
) -> None:
    page = authed_page
    # The reply is settled, not the page's pending tail, so the tick has to
    # redo a reply already on screen rather than draw a fresh one.
    newest = [
        _turn("user", "plan it", 10),
        _turn("assistant", "I'll change `src/late.ts` next.", 20),
        _turn("user", "go ahead", 30),
    ]
    stub = _boot(page, base_url, newest, cursor=None, stub_cls=_LiveStub)
    reply = _replies(page).first
    expect(reply.locator("code")).to_have_text("src/late.ts")
    expect(reply.locator(".tr-file-chip")).to_have_count(0)

    stub.tick = [_edit(40, "src/late.ts", 1, 0)]
    _next_tick(page, stub)
    expect(reply.locator(".tr-file-chip-name")).to_have_text("late.ts")
    expect(reply.locator("code")).to_have_count(0)

    # Two ticks that redraw no chip leave its open menu alone.
    reply.locator(".tr-file-chip").click()
    menu = page.locator('[data-surface="chat.file-menu"]')
    expect(menu).to_be_visible()
    for _ in range(2):
        _next_tick(page, stub)
    expect(menu).to_be_visible()
    # Nor does one that redraws the chip under the same key.
    stub.tick = [_edit(50, "src/other.ts", 1, 0)]
    _next_tick(page, stub)
    expect(page.locator("#transcriptList")).to_contain_text("other.ts")
    expect(menu).to_be_visible()

    # The chip leaving the page takes its menu with it, on the next tick.
    reply.evaluate("r => r.querySelector('.tr-file-chip').remove()")
    _next_tick(page, stub)
    expect(menu).to_have_count(0)
