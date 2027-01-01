# `tokens` — the shared design tokens

One file with every value the fleet's web apps share: colours, sizes, type, shadows, motion, layers, and what a control looks like while it is hovered, pressed, selected, focused or disabled. Light and dark. The values are those of `design.md` / `design.dark.md`.

## Files

| File | Role |
| --- | --- |
| `tokens.css` | The custom properties. Generated. |
| `tokens-p3.css` | The same colours for a wide-gamut (P3) screen. Generated, optional. |
| `design-source.json` | The source, in the [Design Tokens format](https://www.designtokens.org/TR/2025.10/format/). A page never loads it. |

## How to vendor

1. Copy this `tokens/` folder **verbatim** into `app/webapp/static/_vendored/shell/tokens/` and record it as `tokens` in the `.fleet.toml` `[vendored]` table. An app on the `fleet-helpers` package has it already.
2. Link it **before every other stylesheet**:
   ```html
   <link rel="stylesheet" href="/static/_vendored/shell/tokens/tokens.css">
   <link rel="stylesheet" href="/static/_vendored/shell/tokens/tokens-p3.css">
   ```
3. Delete the app's own copies of these names from its stylesheet, a few at a time. Until then the app's value wins, because it comes later: linking the file changes no token the app already defines.

The dark values follow `data-theme="dark"`, which the app stamps before the first paint (see `text-size/`).

## State tokens

| State | Fill | Secondary text on it | Rule |
| --- | --- | --- | --- |
| Hover | `--state-hover` | `--state-hover-muted` | The one hover colour. Only inside `@media (hover: hover) and (pointer: fine)`. |
| Pressed | `--state-pressed` | `--state-pressed-muted` | One step past hover, while held. |
| Selected or open | `--state-selected` | `--state-selected-muted`, or `--state-selected-text` in the accent | A row whose detail is showing is selected. |
| Keyboard focus on a row or option | `--state-focus` | `--state-hover-muted` | The hover fill and no ring. |
| Keyboard focus elsewhere | `--focus-ring` with `--focus-offset` | | An outline. |
| Disabled | `--state-disabled` | `--state-disabled-text` | With `--state-disabled-line` for the border. |

`--muted` is too faint on these fills, which is why each has its own. Primary text (`--ink`) reads on all of them.

An app does not define a hover colour of its own.

## Other groups

- **Buttons:** `--button-h`, `--button-pad-block`, `--button-pad-inline` at the control height, and the same names with `-lg` for the large size.
- **Motion:** `--motion-fast`, `--motion-base`, `--motion-slow`, with `--motion-ease` and `--motion-spring`. The durations drop to almost nothing under reduced motion.
- **Layers:** `--layer-sticky`, `--layer-nav-fade`, `--layer-nav`, `--layer-menu`, `--layer-toast`: the `z-index` values of the vendored components.
- **Scrollbar:** `--scrollbar-thumb-width`, `--scrollbar-thumb`, `--scrollbar-thumb-hover`, `--scrollbar-thumb-active`, the values `scrollbar/` draws with.

## Changing a value

Edit `design-source.json` here in `project-scaffolding`, run `scripts/tools/tokens_gen.py`, and re-vendor. Never edit the CSS or a copy.

The source has three tiers. `base` is the raw palette and never reaches the CSS. The middle tier says what a value means. `component` holds one component's own values, made of the middle tier. The format has no themes and no colour mixes, so those sit in each token's `$extensions`; the generator's docstring lists the keys.

The generator refuses a text and fill pair under 4.5:1 in either theme. `tests/unit/styles/test_design_tokens.py` runs the same check in the gate and fails a stale stylesheet.
