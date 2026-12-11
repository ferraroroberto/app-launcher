"""The Board's "Since you last looked" card clears itself once it has been seen.

The card is read when the Board is up, the page visible and the card on screen
for a short dwell: then exactly one look stamp goes out, the entries stay
painted for the rest of the visit, and the next Board open reads the quiet
line. There is no Clear button. A hidden page, or a card scrolled out of view,
stamps nothing.

Hermetic: the journal and the look stamp are route-mocked with made-up entries
(see ``_journal_support``), and the dwell is jumped on the fake clock rather
than waited out.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

from tests.e2e import _fake_clock
from tests.e2e._surface import surface
from tests.e2e.board._journal_support import serve_journal
from tests.e2e.board._support import _mock_board
from tests.e2e.fixtures.waits import flush_requests, wait_until

pytestmark = pytest.mark.smoke

DWELL_MS = 3_000

# Two animation frames: an IntersectionObserver callback and the card's own
# re-check have run once the page has painted twice.
_FRAMES = "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"


def _open(page: Page, base_url: str) -> tuple:
    _mock_board(page)
    served, stamps = serve_journal(page)
    _fake_clock.install(page)
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    page.locator("#tabBoard").click()
    card = page.locator("#boardJournal")
    expect(card.locator(".board-journal-row")).to_have_count(2)
    return served, stamps, card


def _expect_one_stamp(page: Page, stamps: list) -> None:
    """The stamp goes out through a token lookup first, so it lands a beat after
    the timer; wait for it, then confirm no second one follows."""
    wait_until(page, lambda: len(stamps) >= 1, "the look stamp")
    flush_requests(page)
    assert stamps == ["POST"], stamps


def _settle(page: Page, ms: int) -> None:
    page.evaluate(_FRAMES)
    _fake_clock.advance(page, ms)


_TO_TOP = "() => { window.scrollTo(0, 0); document.querySelectorAll('.app').forEach(e => { e.scrollTop = 0; }); }"


def _set_hidden(page: Page, hidden: bool) -> None:
    page.evaluate(
        """(hidden) => {
          if (hidden) Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
          else delete document.hidden;
          document.dispatchEvent(new Event('visibilitychange'));
        }""",
        hidden,
    )


@pytest.mark.iphone
def test_journal_card_clears_itself_once_seen_and_never_when_unseen(authed_page: Page, base_url: str) -> None:
    """One walk on one page: a card out of view, a scroll away just before the dwell ends and a hidden
    page each stamp nothing; the card then seen for the dwell stamps once, keeps its entries through the
    polls, and reads the quiet line on the next Board open."""
    page = authed_page
    _served, stamps, card = _open(page, base_url)
    surface(page, "board.journal")
    expect(card.get_by_role("button", name="Clear")).to_have_count(0)

    # Push the card well below the fold, so it starts out of view.
    page.add_style_tag(content="#boardJournal { margin-top: 3000px; }")
    page.evaluate(_TO_TOP)
    _settle(page, DWELL_MS * 4)
    assert stamps == [], "a card out of view is not a look"

    # Scrolled away just before the dwell ran out: the wait starts over.
    card.scroll_into_view_if_needed()
    _settle(page, DWELL_MS - 1_000)
    page.evaluate(_TO_TOP)
    _settle(page, DWELL_MS)
    assert stamps == [], stamps

    # In view but the page hidden: still not a look.
    card.scroll_into_view_if_needed()
    _set_hidden(page, True)
    _settle(page, DWELL_MS * 4)
    assert stamps == [], "a hidden page is not a look"

    # Visible again with the card in view: the dwell runs out once.
    _set_hidden(page, False)
    _settle(page, DWELL_MS - 500)
    assert stamps == [], "the dwell has not run out yet"
    _settle(page, 1_000)
    _expect_one_stamp(page, stamps)

    # The entries stay painted through later polls, and no second stamp goes out.
    for _ in range(3):
        _fake_clock.advance(page, 10_000)
    expect(card.locator(".board-journal-row")).to_have_count(2)
    expect(card.locator(".board-journal-count")).to_have_text("2")
    assert stamps == ["POST"], stamps

    # Leaving the Board and coming back reads the quiet line.
    page.locator("#tabClaude").click()
    page.locator("#tabBoard").click()
    expect(card).to_have_attribute("data-quiet", "true")
    expect(card.locator(".board-journal-line")).to_have_text("Nothing new since you last looked.")
    expect(card.locator(".board-journal-row")).to_have_count(0)
    assert stamps == ["POST"], stamps
