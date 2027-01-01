# Design lint ratchet

`scripts/design_lint_ratchet.py` is a baseline-and-ratchet stage of the gate. It runs `fleet-config`'s `design_lint` where the design spec applies and fails the change that adds a finding, so a design drift is blocked where it is made instead of found by the weekly `/design-sync` sweep.

It has two profiles, and a repo may use both:

| Profile | Judges | Switched on by |
|---|---|---|
| Web | Component contracts and vendored files, through `design_lint` | the `## UX surface` block (or `publishes`, below) |
| Streamlit | Colours and fonts an app writes beside its theme | `streamlit = ["app"]` in the ratchet's table |

## Why

`design_lint` is deterministic: the same tree and spec give the same rows. A check like that belongs in the gate. Run weekly, a non-canonical `data-state` value or an in-app edit of a vendored component lands, ships and is only then filed.

## Where the web profile runs

Only where `fleet-config`'s `ux_surface.py applies` says the design spec applies (the `## UX surface` block). Elsewhere it prints "not applicable" and passes. The same answer names the surface: a web app is linted against `design.md` and `design.dark.md`, a static site against `design.web.md`.

It lints every file git tracks or does not ignore, staged or not. `design_lint` itself picks its files with `git ls-files`, so the stage runs it against a temporary copy of the index that also names the new files; the repo's own index is not written. Without this a freshly vendored component is read without the tokens it declares, and `--init` baselines a finding that is not there.

It needs a fleet machine. The config repo and `project-scaffolding` are found through the app's vendored `src/fleet_paths.py` ([fleet paths](https://github.com/ferraroroberto/project-scaffolding/blob/main/docs/shared-code/fleet-paths.md)); an app without it, or a machine with no answer there, falls back to `$FLEET_ROOT`, else the checkout that `~/.claude/skills/_lib` points at. A machine without them gets exit 3, never a pass.

## The repo that publishes the components

An app that serves the components from the installed `fleet-helpers` package is judged on a throwaway copy of its files with the ones it loads in place, so a contract such as `nav-contract` finds them. An app's contracts skip its `_vendored/` copies, because an app cannot fix them there. The component's own values are therefore judged where it is authored, in `project-scaffolding`, by the same stage in publisher mode:

```toml
[design_lint_ratchet]
enabled   = true
publishes = "app/webapp/static/_vendored"
```

- The stage lints the component files under that folder as the repo's own source (`design_lint contracts --publisher`) and prints how many it judged. The `demo/` gallery is left out, and so is everything outside the folder: `app/site/` follows `design.web.md`.
- `ux_surface.py` is not asked, because the repo serves no app. The `vendored` rule does not run: it would compare the folder with itself.
- A check that needs an app around the components (the page measure, the token values, the theme button, the page foot) answers `NA`.
- No component file under the folder fails with `EMPTY_SCAN` (exit 4), and a lint that does not say it judged any is not confirmed (exit 3).
- Only the publisher sets the key. A project cloned from the scaffold deletes the line, since its components are copies.

Where `fleet-config` is missing, publisher mode is not confirmed like any other run (exit 3), so the gate is red:

| Where | What happens |
|---|---|
| A clone outside the fleet | Red until its owner sets `enabled = false`; the tests that need the real lint are skipped |
| A remote gate host | The stage is in the `not_run` list of `[ci.remote_gate]`, so the host names it as not run and the PC runs it after the host's pass |
| The nightly Mac | Nothing: it runs each adopter's tests, never this gate |

## The Streamlit profile

A Streamlit app takes its colours and fonts from `[theme]` in `.streamlit/config.toml`. The profile finds what an app writes around it. Name the folders or files that hold the app's pages:

```toml
[design_lint_ratchet]
enabled   = true
streamlit = ["app"]
```

Then run `--init`, or `--update-baseline --allow-additions` where a baseline exists. The baseline takes what is there, and a change that adds a finding fails. A named folder with no `.py`, `.css` or `.html` file fails with `EMPTY_SCAN` (exit 4). `_vendored/`, `node_modules/` and `*.min.css` are left out. The profile reads only the repo, so a repo with no `## UX surface` block needs no fleet machine.

| Rule | What fails |
|---|---|
| `streamlit-color` | A hex, `rgb()`, `hsl()`, `oklch()` or named colour in CSS, a `style` attribute or a colour attribute such as `fill` |
| `streamlit-font` | A font family in `font-family`, `font` or `face`, or a style sheet of a font host |
| `streamlit-theme` | No `.streamlit/config.toml` in the repo has a `[theme]` value |
| `streamlit-copy` | A function of a shared Streamlit component defined in another module: `stream_to_streamlit` and `render_log_panel` belong to `log_panel.py` |

```python
# bad
st.markdown("<b style='color:#1E88E5'>Late</b>", unsafe_allow_html=True)

# fixed: the theme's own value
accent = st.get_option("theme.primaryColor")
st.markdown(f"<b style='color:{accent}'>Late</b>", unsafe_allow_html=True)
```

A Python string is read by its form, not by the call it ends in, so CSS kept in a constant or returned by a helper counts like CSS written inside `st.markdown` or `st.html`. A name, an attribute of an app module or a dict entry put into the string is followed to its literal. A finding is one per rule and file and holds each value with its count, so one colour swapped for another fails and a moved line does not.

A `<rule>-exempt: <reason>` comment on the line, or alone on the line above, exempts that line, or the whole Python string that starts there.

What the profile does not see:

- A colour passed to a widget or a chart (`st.color_picker`, a plot's `marker_color`): that is data, not CSS.
- A colour that a function call or a loop variable brings into the string, or one built at run time.
- A style sheet outside the named folders.
- A copy of a shared component under another name.

## The rules of the web profile

### `contract`

Every WARN or FAIL row of `design_lint contracts` is a finding, keyed by check id (and the evidence file, when the row names one). It fails when:

- the key is not in the baseline;
- a baselined WARN became a FAIL;
- the row names something the baseline does not.

What a row "names" depends on its text. A row that states totals (`23 arrow/shape character(s)`, `showing 6 of 9`) or ranked values (`18pxx3`) is held to those numbers, because its list of sites is cut off and shifts when one site is fixed. Any other row is held to its words, with line numbers removed, so a new stray value fails and an edit above a finding does not. The part of a row that only the component's publisher can fix (`fix upstream in project-scaffolding`) is ignored.

Two rows are printed and never counted: `spec-contrast`, a defect of the design spec rather than the app, and `accepted-exception`, a stale `[[design.accepted]]` entry that `/design-sync` reports.

### Opt-in contracts

The lint is read live, so a new contract that counted at once would turn every adopter's next gate red. It lands as opt-in: its findings are printed as `not enabled here: <contract>: ...` and never block, until the repo names the contract.

```toml
[design_lint_ratchet]
enabled   = true
switch_on = ["palette-role"]
```

Then run `--update-baseline --allow-additions` once: the baseline takes what exists, and from then on it may only shrink. A name the lint does not report is not confirmed (exit 3): it is misspelt, or the machine's `fleet-config` is older than the contract. Every contract that is not opt-in always counts.

| Contract | What it holds |
|---|---|
| `palette-role` | A custom property that holds a colour, in either theme, is a role of the design spec, a `var()` to one, or a `color-mix()` or relative colour over one. One finding per stylesheet, naming each stray, so one stray swapped for another fails |
| `shadow-layer` | A `box-shadow`, `text-shadow` or `drop-shadow()` is `--shadow`, `--tabbar-shadow` or `--segment-shadow`, on a selector that names a floating component; a zero-blur ring or inset boundary is a border and passes; no shadow is pure black. One finding per stylesheet, like `palette-role` |
| `decorative-gradient` | A gradient blends no two visible colours: it passes inside a mask, when it fades one colour to `transparent`, the page ground or the same colour, and as a hard-stop pattern. One finding per stylesheet, like `palette-role` |
| `tint-mix` | A palette colour mixed with `transparent` or a surface, as `color-mix()` or a relative colour, is the spec's tint strength on a fill (the accent-border strengths also pass on a hairline), or a mix the spec names under `mixes:`. A scale whose strength carries data takes the line marker. One finding per stylesheet, like `palette-role` |
| `radius-role` | A `border-radius`, longhands included, is a radius token (or a variable or `calc()` over one), `0`, `50%` or a CSS-wide keyword; on `.card`, `.chip`, `.settings-group`, `.code-inline` and a bare `button`, `input`, `select` or `textarea` it is that role's token. The prompt bubble's small corner is read from the spec. One finding per stylesheet, like `palette-role` |
| `accent-stripe` | No rule with a radius draws one side (left, right, the logical pair or top) 2px or wider in an accent, status or tile colour, as a border or an unblurred inset shadow; `var()` chains are followed, and neutral lines and circles pass. One finding per stylesheet, like `palette-role` |
| `overline-caps` | No list group header is set in capitals |
| `js-color-literal` | No hex, `rgb()`, `hsl()` or `oklch()` literal in an app-authored script string or an inline `style` attribute; a bare hex counts only where it is used as a colour, so an element id, an issue number and a URL fragment pass. A marker above a declaration covers the whole object. One finding per file, like `palette-role` |
| `padded-counter` | No CSS `decimal-leading-zero`, and no markup or JavaScript text that is only `01` to `09`; clock and date parts and chart labels are left out. One finding per file, like `palette-role` |

### `row-box`

The ratchet reads this opt-in contract itself (`scripts/ratchets/web/design_lint_rows.py`) and judges it like the lint's own, in a web app and in publisher mode. A field in a row is the borderless [`row-control`](https://github.com/ferraroroberto/project-scaffolding/tree/main/app/webapp/static/_vendored/controls/row-control), so it fails:

| Where | What fails |
|---|---|
| HTML, or markup in a JavaScript string | A `<select>` or an `<input>` that holds a value, inside a `settings-row`, `action-row` or modal `row` that is not a `row-control` |
| The same | One in a `row-control` without a row-control field class, or with `type="number"` |
| The same | A number row with no pencil on a `data-row-surface="settings"`, or with one on an `edit` surface, and any other surface name |
| CSS | A border, fill, shadow or outline on `.settings-row-select`, `.settings-row-input` or `.row-control-input`, or an outline on a focused row |

```html
<!-- bad -->
<div class="row"><span>Mode</span><select class="select-native">…</select></div>

<!-- fixed -->
<label class="settings-row row-control"><span class="settings-row-label">Mode</span>
  <select class="settings-row-select">…</select>…chevron-down…</label>
```

Search fields, checkboxes, sliders and `<textarea>` are left out. One finding per file names each field. A `row-box-exempt: <reason>` comment covers its line, the line below or, above a selector, the whole CSS rule.

### `button-padding`

The ratchet reads this opt-in contract itself too (`scripts/ratchets/web/design_lint_buttons.py`). The shared [button](https://github.com/ferraroroberto/project-scaffolding/tree/main/app/webapp/static/_vendored/controls/button) takes its padding and height from the `--button-*` tokens, so in a style sheet it fails:

| Where | What fails |
|---|---|
| A `button` element, or a class with `btn` or `button` in its name | A raw px value in `padding` or `min-height`. `0` and a px fallback inside `var()` pass |
| `.button-primary`, `.button-tint`, `.button-ghost`, `.button-surface`, or a class the markup puts beside one | Any `padding`, a token included: the tier owns it |
| Any rule | A `--button-h…` or `--button-pad…` token given another value |

```css
/* bad */
.check-list .button-ghost { padding: 6px 10px; }
.send-btn { padding: 0 12px; min-height: 36px; }

/* fixed: the tier keeps its padding, and an app's own button reads the tokens */
.send-btn { padding: 0 var(--button-pad-inline); min-height: var(--button-h); }
```

The lint's own `vendored-class-override` lets an app restyle one instance through its own class; this contract takes the padding out of that.

The last two rows are an app's only; the publisher is held to the first. A class that holds buttons (`.button-row`, `.btn-group`) and a pseudo-element are left out. One finding per style sheet names each declaration, and a `button-padding-exempt: <reason>` comment works like the one of `row-box`. Not seen: a `style` attribute, a `<style>` block, `height`, a unit other than px, and a button whose class says neither `btn` nor `button` and stands beside no tier in a class list written out in the markup.

### `hover-state`

The ratchet reads this opt-in contract itself too (`scripts/ratchets/web/design_lint_states.py`). Hover is the grey `--state-hover` fill and an open row is the selected accent tint, from the shared [tokens](https://github.com/ferraroroberto/project-scaffolding/tree/main/app/webapp/static/_vendored/shell/tokens). In a style sheet it fails:

| Where | What fails |
|---|---|
| A rule with `:hover` | It is not inside `@media (hover: hover) and (pointer: fine)`, so a tap leaves it stuck |
| A `background`, or a custom property that ends in `fill` or `bg`, in a `:hover` rule | Any value but `--state-hover` or no fill. A selected element may take `--state-selected` or `--accent-soft`, a pressed or focused one `--state-pressed` |
| An element with `is-open`, `is-selected`, `aria-current` or a true `aria-selected`, `aria-pressed` or `aria-checked` | A `--state-hover` fill, unless the rule is about focus or a press |

```css
/* bad */
.row:hover { background: var(--accent-soft); }
.row.is-open { background: var(--state-hover); }

/* fixed */
@media (hover: hover) and (pointer: fine) {
  .row:hover { background: var(--state-hover); }
}
.row.is-open { background: var(--state-selected); }
```

A fallback inside `var()` passes, and so does a custom property the same file sets to a state token. One finding per style sheet names each rule, and a `hover-state-exempt: <reason>` comment works like the one of `row-box`. Not seen: a hover that changes only the text, border or shadow colour, a scrollbar's colour, a `<style>` block, a state set by script, and a list with no hover rule at all, which the rendered `/design-review` measures.

### `vendored`

`design_lint vendored` names every vendored UI file that differs from the scaffold's current copy, and reports each as `behind`, `edited`, `deleted` or `unconfirmed` in its `copy_state` key, read from the scaffold's and the app's git history. The lint is the only place that decides; the stage reads the answer, so `/design-sync` and the gate cannot disagree. A `fleet-config` whose lint has no `copy_state` is not confirmed. Differing is not a hit by itself:

| The app's file | Verdict |
|---|---|
| matches an earlier committed version of that scaffold file | behind: printed, never blocks (the re-vendor wave owns it) |
| matches no version the scaffold ever committed | **edited in the app: a hit** |
| missing, and the app's history holds it | **deleted in the app: a hit** |
| missing, and the app never had it | behind: printed |
| under a path `[vendored_forks]` declares with a reason | declared fork: printed |
| cannot be read, or the history cannot place it | not confirmed |

So a change to a component here does not turn every adopter's gate red, and an edit in an adopter still does. A baselined edit is recorded by its content, so editing the same copy again fails; re-vendoring it drops the entry. Line endings are ignored. The icon sprite may be trimmed per app, so each of its symbols is looked up on its own.

## Exceptions

- A contract: a `[[design.accepted]]` entry in `.fleet.toml`, which `design_lint` itself applies.
- A deliberate vendored fork: `[vendored_forks]` ([components.md](https://github.com/ferraroroberto/project-scaffolding/blob/main/docs/shared-code/components.md)).

- One line of an opt-in contract: a CSS, JS or HTML comment `<contract>-exempt: <reason>` on the line, or in a comment of its own that ends on the line above. A trailing comment covers its own line only. A marker with no reason exempts nothing and is itself a finding.

```css
/* palette-role-exempt: a scrim lies over any page, in both themes */
--dialog-scrim: rgba(0, 0, 0, 0.55);
```

The contracts that are not opt-in read no line marker.

## What is not checked

- `row-box` does not see a row built with `createElement`, a field whose class is assembled at run time, or a box drawn by an app class the field also carries.
- `design_lint` cuts long site lists. In a row held to its words, a new item that sorts after a full list is not seen; fewer than the cap, every item is.
- A non-canonical `data-state` value is counted once however many elements use it, and only in an app that uses the lifecycle vocabulary at all.
- The `tokens`, `adoption` and `siblings` lenses, and the rendered leg: `/design-sync` and `/design-review` keep them.
- A sprite edit outside its `<symbol>` elements.
- A component folder removed whole: `design_lint` reads it as not adopted.
- `accent-stripe` reads one rule at a time: a bar drawn by a `::before` box, or a radius or width set in another rule, is left to the rendered review.
- `padded-counter` does not read a number padded in JavaScript (`padStart`).
- `js-color-literal` does not read CSS named colours (`red` in a string is usually a word), a hex held under a name that says nothing about colour, SVG paint attributes or `theme-color` written in HTML, or a literal assembled from parts.

## What moves without a change in the app

The lint and the spec are read live from `fleet-config`, not vendored. A changed check or spec value there can fail an adopter's next gate; a new contract is opt-in and cannot. Fix the finding, or record it with `--update-baseline --allow-additions` so it shows in review.

## Exit codes

| Exit | Meaning |
|---|---|
| 0 | Pass, not enabled, or not applicable |
| 1 | A finding the baseline does not hold, the baseline is missing, or `--update-baseline` was refused |
| 2 | Bad configuration, baseline or arguments |
| 3 | **Not confirmed**: a file of the Streamlit app cannot be read or parsed, or `fleet-config`, the scaffold checkout, the lint, the spec or git could not answer, the lint reports no `copy_state` or not a contract `switch_on` names, a vendored file cannot be read, or the scaffold is a shallow clone. A failure, never a pass |

## The baseline file

`.ratchets/design-lint.json`: `{"version": 1, "entries": [{"key": "contract: <check>" | "vendored: <component>/<file>" | "streamlit-<rule>: <file>", "items": {"<item>": N}}]}`, sorted, one entry per line. It only shrinks on its own.

## Modes

- (no flag): check, what the gate runs.
- `--init`: write the first baseline; never overwrites.
- `--update-baseline`: lower or drop fixed entries; refuses while anything rose.
- `--update-baseline --allow-additions`: also raise or add entries; shows in review.

## Adopting it (opt-in per repo)

Vendor `scripts/design_lint_ratchet.py` and its sibling `scripts/ratchet_baseline.py` byte for byte (manifest keys `design_lint_ratchet` and `ratchet_baseline`), then:

```toml
[design_lint_ratchet]
enabled = true
```

Run `python scripts/design_lint_ratchet.py --init`, review the baseline, commit it, and add the stage to the gate after the ux surface ratchet. `scripts/tools/adopt_ratchets.py --ratchets design_lint` does these steps. A CI runner without `fleet-config` cannot run it; the local gate is where it holds.

## Tests

`tests/unit/ratchets/web/test_design_lint_states.py`: the `hover-state` contract on media queries, fills, selected elements and its marker, and a seeded accent hover failing the stage only where it is switched on, with an older hit in the baseline.

`tests/unit/ratchets/web/test_design_lint_buttons.py`: the `button-padding` contract on selectors, values, markup and its marker, and a seeded raw px and a seeded override each failing the stage only where it is switched on, with an older hit in the baseline.

`tests/unit/ratchets/web/test_design_lint_rows.py`: the `row-box` contract on markup, CSS and its marker, and a seeded boxed select failing the stage only where it is switched on.

`tests/unit/ratchets/web/test_design_lint_ratchet.py`: the comparison of contract rows, the not-confirmed paths, the opt-in contracts, publisher mode (a shadow, a tint and a radius seeded into a component each fail the publisher and not an app's contracts), and, on a machine with the real `design_lint`, every vendored verdict against the lint's own answer and a seeded non-canonical state value and a seeded vendored edit each failing.
