"""actionRow's optional variants for the Board, pinned.

The Board's rows need two optional fields: a custom trailing element (a
question row's chevron, an Answer button) and an inert row (one that reports
and does nothing on tap). A row built without them stays byte-identical, which
``test_life_tab_glance.py``'s golden pins; this module pins the variants' own
markup.
"""
from __future__ import annotations

import pytest
from playwright.sync_api import Page

pytestmark = pytest.mark.smoke

_ROWS = """async () => {
  const { actionRow } = await import('/static/widgets/action-rows.js');
  const { chip } = await import('/static/widgets/glance.js');
  const chevron = document.createElement('span');
  chevron.className = 'demo-chevron';
  chevron.textContent = '>';
  const rows = [
    actionRow({
      id: 'q1', className: 'board-item', title: 'Pick a sample name',
      meta: 'demo-repo', label: 'Answer: Pick a sample name',
      onMain: function () {}, trailing: chevron,
    }),
    actionRow({
      id: 'p1', className: 'board-item', title: 'Sample plan step',
      meta: 'demo-repo', chips: [chip('queued', 'neutral')],
      inert: true,
    }),
  ];
  return rows.map(function (r) { return r.li.outerHTML; });
}"""

_GOLDEN = [
    '<li class="action-row board-item" data-id="q1"><button type="button" class="action-row-main" aria-label="Answer: Pick a sample name"><span class="action-row-title" title="Pick a sample name">Pick a sample name</span><span class="action-row-meta">demo-repo</span></button><span class="demo-chevron action-row-trailing">&gt;</span></li>',
    '<li class="action-row board-item" data-id="p1"><div class="action-row-main is-inert"><span class="action-row-title" title="Sample plan step">Sample plan step</span><span class="action-row-meta has-chips"><span class="action-row-meta-text">demo-repo</span><span class="chip" data-tone="neutral">queued</span></span></div></li>',
]


@pytest.mark.iphone
def test_variant_markup_and_whole_tail_figures(
    authed_page: Page, base_url: str
) -> None:
    authed_page.set_viewport_size({"width": 390, "height": 844})
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    # The variants' markup, byte for byte (formerly
    # test_the_board_variants_render_their_pinned_markup).
    assert authed_page.evaluate(_ROWS) == _GOLDEN

    # A tail figure stays whole beside ellipsized words (LAYOUT-09, COMP-07),
    # in both themes.
    for theme in ("light", "dark"):
        authed_page.emulate_media(color_scheme=theme)
        t = authed_page.evaluate(_TAIL)
        assert t == {
            "oneLine": True, "wordsCut": True, "tails": ["9m", "up 1d 3h"],
            "tailsWhole": True, "name": "Open sample row",
        }, (theme, t)


_TAIL = """async () => {
  const { actionRow } = await import('/static/widgets/action-rows.js');
  const ul = document.createElement('ul');
  ul.className = 'action-rows';
  ul.style.width = '358px';
  document.body.appendChild(ul);
  const r = actionRow({
    title: 'Sample row', label: 'Open sample row', onMain: function () {},
    meta: 'a long run of sample words that cannot fit beside the figures at phone width',
    tail: ['9m', 'up 1d 3h'],
  });
  ul.appendChild(r.li);
  const meta = r.meta.getBoundingClientRect();
  const line = parseFloat(getComputedStyle(r.meta).lineHeight);
  const text = r.meta.querySelector('.action-row-meta-text');
  const tails = Array.from(r.meta.querySelectorAll('.action-row-meta-tail'));
  const out = {
    oneLine: meta.height <= line + 1,
    wordsCut: text.scrollWidth > text.clientWidth,
    tails: tails.map(function (t) { return t.textContent; }),
    tailsWhole: tails.every(function (t) {
      return t.getBoundingClientRect().right <= meta.right + 1 && t.scrollWidth <= t.clientWidth + 1;
    }),
    name: r.main.getAttribute('aria-label'),
  };
  ul.remove();
  return out;
}"""

