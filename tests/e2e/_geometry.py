"""Rendered-geometry design-conformance helper (issue #157).

The fleet design canon (`~/.claude/design.md`, codified in fleet-config#342)
carries contracts that are rendered-DOM facts no static CSS/HTML scan can
prove: effective >=44x44px touch targets (visual box + `::before`/`::after`
negative-inset hit-area expansion), pairwise non-overlap of expanded targets,
horizontal page overflow, and the live Chart.js tick/cue configuration.
An adopter first verified them with inline `page.evaluate` snippets; this
module is those snippets promoted to one canonical, app-agnostic helper.

Vendor-verbatim: consuming apps copy this file byte-identical into their own
`tests/e2e/` (like `app/tray/single_instance.py`) — every selector, budget,
and theme mechanism is a call-site argument, so the copy never forks. The
module imports only the stdlib and `playwright.sync_api`.

Deliberate altitude boundary: the chart checks read the live Chart.js config
(`Chart.getChart(canvas)` — the design contract the app authored), never
pixel-measure rendered label collision; config reads are deterministic where
pixel measurement flakes.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Literal, cast

from playwright.sync_api import Locator, Page

# ---------------------------------------------------------------------------
# Rectangles

# Visual box + per-side hit-area expansion. A pseudo-element counts as a
# hit-area only when it is a real box (`content` set) positioned over the
# element (`position: absolute`). Its insets count from the padding box, so a
# side grows the effective rect by the negative inset less that side's border
# width (the `.hit-target` pattern — e.g. a borderless 34px control with
# `::before { inset: -5px }` hits 44px effective, a 1px-bordered one 42px).
#
# Public because it has a second consumer: fleet-config's /design-review
# (`skills/_lib/design_review/walk.py`) imports it from the scaffold checkout
# and splices it into its in-page measurement, so an edit here is scored
# against the design rubric (TOUCH-01/TOUCH-02), not only asserted by this
# repo's e2e tests. Keep the name and the returned keys stable.
EFFECTIVE_RECT_JS = """el => {
  const rect = el.getBoundingClientRect();
  const expansion = { left: 0, right: 0, top: 0, bottom: 0 };
  const own = getComputedStyle(el);
  for (const which of ['::before', '::after']) {
    const pseudo = getComputedStyle(el, which);
    if (pseudo.content === 'none' || pseudo.position !== 'absolute') continue;
    for (const side of ['left', 'right', 'top', 'bottom']) {
      const parsed = parseFloat(pseudo[side]);
      const border = parseFloat(own.getPropertyValue(`border-${side}-width`)) || 0;
      const grow = Number.isFinite(parsed) ? Math.max(0, -parsed - border) : 0;
      expansion[side] = Math.max(expansion[side], grow);
    }
  }
  return {
    left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom,
    expandLeft: expansion.left, expandRight: expansion.right,
    expandTop: expansion.top, expandBottom: expansion.bottom,
  };
}"""
# The name the helpers below were written against; kept so nothing else moves.
_EFFECTIVE_RECT_JS = EFFECTIVE_RECT_JS


@dataclass(frozen=True)
class Rect:
    """An axis-aligned rectangle in CSS pixels (viewport coordinates)."""

    left: float
    top: float
    right: float
    bottom: float

    @property
    def width(self) -> float:
        return self.right - self.left

    @property
    def height(self) -> float:
        return self.bottom - self.top


@dataclass(frozen=True)
class EffectiveRect:
    """A target's visual box and its hit-area-expanded effective box."""

    visual: Rect
    effective: Rect


def _parse_effective(raw: dict[str, float]) -> EffectiveRect:
    visual = Rect(raw["left"], raw["top"], raw["right"], raw["bottom"])
    effective = Rect(
        raw["left"] - raw["expandLeft"],
        raw["top"] - raw["expandTop"],
        raw["right"] + raw["expandRight"],
        raw["bottom"] + raw["expandBottom"],
    )
    return EffectiveRect(visual=visual, effective=effective)


def effective_rect(locator: Locator) -> EffectiveRect:
    """Measure the single element matched by *locator*."""
    raw: dict[str, float] = locator.evaluate(_EFFECTIVE_RECT_JS)
    return _parse_effective(raw)


def effective_rects(locator: Locator) -> list[EffectiveRect]:
    """Measure every element matched by *locator*; zero matches fail loud.

    A selector typo silently matching nothing must never read as conformance
    (the harness "boot-or-adopt, fail loud" rule).
    """
    raws: list[dict[str, float]] = locator.evaluate_all(
        f"els => els.map({_EFFECTIVE_RECT_JS})"
    )
    if not raws:
        raise AssertionError(
            f"no elements match {locator} — zero matches must fail loud, "
            "not pass as conformant"
        )
    return [_parse_effective(raw) for raw in raws]


# ---------------------------------------------------------------------------
# Touch-target assertions

def assert_min_target(locator: Locator, min_px: float = 44.0) -> None:
    """Every match's *effective* width AND height meet the spec floor.

    `min_px` is the spec's `components.hit-target.min` (44px per design.md).
    """
    for index, target in enumerate(effective_rects(locator)):
        eff, vis = target.effective, target.visual
        if eff.width < min_px or eff.height < min_px:
            raise AssertionError(
                f"target #{index} of {locator}: effective "
                f"{eff.width:g}x{eff.height:g}px is below the {min_px:g}px "
                f"floor (visual {vis.width:g}x{vis.height:g}px)"
            )


def assert_no_overlap(targets: Locator | Iterable[Locator]) -> None:
    """No two *effective* rectangles overlap (O(n^2) pairwise sweep).

    Adjacent compact controls may each reach 44px via invisible expansion,
    but their expanded rectangles must never intersect — a tap in the shared
    zone would be ambiguous. Pass one locator (all its matches) or an
    iterable of locators.
    """
    if isinstance(targets, Locator):
        rects = [target.effective for target in effective_rects(targets)]
    else:
        rects = [effective_rect(target).effective for target in targets]
    for i, first in enumerate(rects):
        for j in range(i + 1, len(rects)):
            second = rects[j]
            separated = (
                first.right <= second.left
                or second.right <= first.left
                or first.bottom <= second.top
                or second.bottom <= first.top
            )
            if not separated:
                raise AssertionError(
                    f"effective rects overlap: #{i} {first} and #{j} {second}"
                )


# ---------------------------------------------------------------------------
# Unpainted rest state

# One row per match: the four computed properties that paint a control. The
# border is the sum of the four side widths so any single visible side counts.
_UNPAINTED_JS = """els => els.map(el => {
  const s = getComputedStyle(el);
  return {
    fill: s.backgroundColor,
    image: s.backgroundImage,
    border: parseFloat(s.borderTopWidth) + parseFloat(s.borderRightWidth)
          + parseFloat(s.borderBottomWidth) + parseFloat(s.borderLeftWidth),
    shadow: s.boxShadow,
  };
})"""

_UNPAINTED_FILLS = ("rgba(0, 0, 0, 0)", "transparent")
_THEMES = ("light", "dark")


def assert_unpainted(page: Page, locator: Locator) -> None:
    """Every match is a plain glyph at rest, in both themes: nothing is drawn.

    Transparent fill, no background image, zero border width on all four sides
    and no box-shadow, read from `getComputedStyle` after stamping
    `document.documentElement.dataset.theme` to `light` and then `dark`. A
    painted row verb reads as a button on a row, which the design canon
    forbids. Zero matches raise, and the theme the page started with is
    restored in a `finally`. Move the pointer off the control first if its
    hover state paints; this helper reads whatever state the page is in.
    """
    original: str | None = page.evaluate(
        "() => document.documentElement.dataset.theme ?? null"
    )
    try:
        for theme in _THEMES:
            page.evaluate(
                "t => { document.documentElement.dataset.theme = t; }", theme
            )
            rows: list[dict[str, Any]] = locator.evaluate_all(_UNPAINTED_JS)
            if not rows:
                raise AssertionError(
                    f"no elements match {locator} — zero matches must fail "
                    "loud, not pass as unpainted"
                )
            for index, row in enumerate(rows):
                painted = [
                    f"{label} {row[key]}"
                    for label, key, ok in (
                        ("fill", "fill", row["fill"] in _UNPAINTED_FILLS),
                        ("background image", "image", row["image"] == "none"),
                        ("border width", "border", row["border"] == 0),
                        ("box-shadow", "shadow", row["shadow"] == "none"),
                    )
                    if not ok
                ]
                if painted:
                    raise AssertionError(
                        f"match #{index} of {locator} is painted at rest in "
                        f"the {theme} theme: {', '.join(painted)}"
                    )
    finally:
        page.evaluate(
            """t => {
              if (t === null) delete document.documentElement.dataset.theme;
              else document.documentElement.dataset.theme = t;
            }""",
            original,
        )


# ---------------------------------------------------------------------------
# Page overflow

def assert_no_horizontal_overflow(page: Page) -> None:
    """Neither the document nor the body scrolls horizontally.

    `scrollWidth <= clientWidth` on `documentElement` (and body vs the same
    viewport width) — the measured form of "the layout is fluid at this
    width"; a full-page screenshot cannot catch this, only the numbers do.
    """
    metrics: dict[str, float] = page.evaluate(
        """() => ({
          doc: document.documentElement.scrollWidth,
          body: document.body.scrollWidth,
          client: document.documentElement.clientWidth,
        })"""
    )
    if metrics["doc"] > metrics["client"] or metrics["body"] > metrics["client"]:
        raise AssertionError(
            "horizontal overflow: documentElement.scrollWidth="
            f"{metrics['doc']:g} body.scrollWidth={metrics['body']:g} "
            f"exceed clientWidth={metrics['client']:g}"
        )


# ---------------------------------------------------------------------------
# Sheet clearances: scrolling body vs its pinned header and footer

# Scrolls the body to each end and reads the visible children there, so the
# measured gap is the one a person sees at that end. A child counts when it
# draws a box: not `display: none`, not out of flow, not zero-sized. The
# insets are taken against the body's client box, so a classic scrollbar on
# the right never reads as uneven padding. Only block-level children are held
# to even insets: they stretch to the content box, so a difference is a stray
# margin, while a lone inline-level button sits left by design. The scroll
# position is restored.
_CLEARANCES_JS = """(body, edges) => {
  const BLOCK = ['block', 'flex', 'grid', 'table', 'list-item', 'flow-root'];
  const kids = () => [...body.children].filter(el => {
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden') return false;
    if (s.position === 'absolute' || s.position === 'fixed') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  });
  const saved = body.scrollTop;
  const out = { count: kids().length, insets: [] };
  if (!out.count) return out;
  body.scrollTop = 0;
  const first = kids()[0].getBoundingClientRect();
  out.firstTop = first.top;
  out.headerBottom = edges.header ? edges.header.getBoundingClientRect().bottom : null;
  const b = body.getBoundingClientRect();
  const innerLeft = b.left + body.clientLeft;
  const innerRight = innerLeft + body.clientWidth;
  const bs = getComputedStyle(body);
  out.insets.push(['the body', parseFloat(bs.paddingLeft), parseFloat(bs.paddingRight)]);
  kids().forEach((el, i) => {
    if (!BLOCK.includes(getComputedStyle(el).display)) return;
    const r = el.getBoundingClientRect();
    out.insets.push(['child #' + i, r.left - innerLeft, innerRight - r.right]);
  });
  body.scrollTop = body.scrollHeight;
  const all = kids();
  out.lastBottom = all[all.length - 1].getBoundingClientRect().bottom;
  out.footerTop = edges.footer ? edges.footer.getBoundingClientRect().top : null;
  body.scrollTop = saved;
  return out;
}"""


def assert_clearances(
    body: Locator,
    *,
    header: Locator | None,
    footer: Locator | None,
    min_px: float = 16.0,
    tolerance: float = 0.5,
) -> None:
    """A sheet's scrolling body clears its pinned header and footer, evenly inset.

    Fails when the body's first visible child (scrolled to the top) sits less
    than *min_px* below *header*'s bottom edge, when its last visible child
    (scrolled to the end) sits less than *min_px* above *footer*'s top edge
    (the footer's divider), or when the body's left and right padding, or a
    block-level child's left and right insets inside it, differ by more than
    *tolerance*. `min_px` is the spec's
    `--space-md` (16px per design.md); pass `None` for an edge the sheet does
    not pin. Call it on an open sheet in both its empty and populated states:
    the gap that goes missing is usually the one under a lone control. A body
    with no visible child fails loud, like every check in this module.
    """
    edges = {
        "header": header.element_handle() if header is not None else None,
        "footer": footer.element_handle() if footer is not None else None,
    }
    m: dict[str, Any] = body.evaluate(_CLEARANCES_JS, edges)
    if not m["count"]:
        raise AssertionError(
            f"no visible child in {body} — an empty body must fail loud, "
            "not pass as clear"
        )
    problems: list[str] = []
    if m["headerBottom"] is not None:
        gap = m["firstTop"] - m["headerBottom"]
        if gap < min_px - tolerance:
            problems.append(f"first child sits {gap:g}px below the header (< {min_px:g}px)")
    if m["footerTop"] is not None:
        gap = m["footerTop"] - m["lastBottom"]
        if gap < min_px - tolerance:
            problems.append(f"last child sits {gap:g}px above the footer (< {min_px:g}px)")
    for what, left, right in m["insets"]:
        if abs(left - right) > tolerance:
            problems.append(f"{what} is inset {left:g}px left but {right:g}px right")
    if problems:
        raise AssertionError(f"{body} clearance: " + "; ".join(problems))


# ---------------------------------------------------------------------------
# Chart.js live-config reads (config altitude, never pixels)

_CHART_LOOKUP_JS_PREFIX = """selector => {
  if (typeof Chart === 'undefined') return { error: 'Chart.js is not loaded' };
  const canvas = document.querySelector(selector);
  if (!canvas) return { error: 'no canvas matches ' + selector };
  const chart = Chart.getChart(canvas);
  if (!chart) return { error: 'no Chart.js instance registered for ' + selector };
"""

_CHART_TICKS_JS = _CHART_LOOKUP_JS_PREFIX + """
  const ticks = (chart.options.scales && chart.options.scales.x
                 && chart.options.scales.x.ticks) || {};
  return {
    maxTicksLimit: ticks.maxTicksLimit ?? null,
    autoSkip: ticks.autoSkip ?? null,
    maxRotation: ticks.maxRotation ?? null,
  };
}"""

_CHART_CUES_JS = _CHART_LOOKUP_JS_PREFIX + """
  return chart.data.datasets.map(dataset => ({
    label: dataset.label ?? null,
    borderDash: dataset.borderDash ?? null,
    pointStyle: dataset.pointStyle ?? null,
    fill: dataset.fill ?? null,
  }));
}"""


@dataclass(frozen=True)
class ChartTicks:
    """The x-scale tick knobs the responsive-chart contract keys on."""

    max_ticks_limit: int | None
    auto_skip: bool | None
    max_rotation: float | None


@dataclass(frozen=True)
class DatasetCue:
    """One dataset's non-colour visual cues (dash pattern, point marker, fill)."""

    label: str | None
    border_dash: list[float] | None
    point_style: str | None
    fill: Any


def _chart_eval(page: Page, canvas_selector: str, js: str) -> Any:
    result = page.evaluate(js, canvas_selector)
    if isinstance(result, dict) and "error" in result:
        raise AssertionError(str(result["error"]))
    return result


def chart_tick_budget(page: Page, canvas_selector: str) -> ChartTicks:
    """Read the live x-scale tick config from the registered Chart.js chart."""
    raw = _chart_eval(page, canvas_selector, _CHART_TICKS_JS)
    return ChartTicks(
        max_ticks_limit=raw["maxTicksLimit"],
        auto_skip=raw["autoSkip"],
        max_rotation=raw["maxRotation"],
    )


def assert_chart_ticks(
    page: Page,
    canvas_selector: str,
    max_ticks: int,
    *,
    require_auto_skip: bool = True,
    max_rotation: float = 0.0,
) -> None:
    """The chart authors a tick budget within *max_ticks*, skips, and stays flat.

    `max_ticks` is the viewport's budget from the spec (~4 phone / 8 desktop).
    An absent `maxTicksLimit` fails: the budget must be authored, not left to
    label density.
    """
    ticks = chart_tick_budget(page, canvas_selector)
    if ticks.max_ticks_limit is None or ticks.max_ticks_limit > max_ticks:
        raise AssertionError(
            f"chart {canvas_selector}: maxTicksLimit={ticks.max_ticks_limit} "
            f"exceeds (or misses) the authored tick budget of {max_ticks}"
        )
    if require_auto_skip and ticks.auto_skip is not True:
        raise AssertionError(
            f"chart {canvas_selector}: autoSkip={ticks.auto_skip} — the tick "
            "budget needs autoSkip to actually drop labels"
        )
    if ticks.max_rotation is None or ticks.max_rotation > max_rotation:
        raise AssertionError(
            f"chart {canvas_selector}: maxRotation={ticks.max_rotation} "
            f"exceeds {max_rotation:g} — rotated labels collide on phones"
        )


def chart_dataset_cues(page: Page, canvas_selector: str) -> list[DatasetCue]:
    """Read every dataset's non-colour cues; the app asserts its own policy."""
    raw = _chart_eval(page, canvas_selector, _CHART_CUES_JS)
    return [
        DatasetCue(
            label=entry["label"],
            border_dash=entry["borderDash"],
            point_style=entry["pointStyle"],
            fill=entry["fill"],
        )
        for entry in raw
    ]


# ---------------------------------------------------------------------------
# Viewport x theme matrix

VIEWPORT_WIDTHS: tuple[int, ...] = (320, 390, 430, 772)
THEMES: tuple[str, ...] = ("light", "dark")
MATRIX: tuple[tuple[int, str], ...] = tuple(
    (width, theme) for width in VIEWPORT_WIDTHS for theme in THEMES
)

ThemeSetter = Callable[[Page, str], None]


def matrix_id(leg: tuple[int, str]) -> str:
    """Readable pytest parameter id for a matrix leg: ``390px-dark``."""
    width, theme = leg
    return f"{width}px-{theme}"


def apply_matrix_leg(
    page: Page,
    width: int,
    theme: str,
    *,
    set_theme: ThemeSetter | None = None,
    height: int = 844,
) -> None:
    """Put *page* on one matrix leg: viewport width + colour theme.

    Call after navigation — the default theme application stamps
    `document.documentElement.dataset.theme`, which a later `goto` would
    discard. It also emulates `prefers-color-scheme` so apps whose theme
    boot falls back to the media query resolve the same way. An app whose
    boot script reads its own persisted state (e.g. a localStorage key)
    passes `set_theme` to drive that mechanism instead.
    """
    if theme not in ("light", "dark"):
        raise ValueError(f"theme must be 'light' or 'dark', got {theme!r}")
    page.set_viewport_size({"width": width, "height": height})
    page.emulate_media(color_scheme=cast(Literal["light", "dark"], theme))
    if set_theme is not None:
        set_theme(page, theme)
    else:
        page.evaluate(
            "theme => { document.documentElement.dataset.theme = theme; }", theme
        )
