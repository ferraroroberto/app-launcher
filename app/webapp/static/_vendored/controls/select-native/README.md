# `select-native` — the native select at control height

The fleet's canonical **native `<select>`**: whose visible control is the `control` token (36px) inside a 44px hit box, so a row of inline controls (select / input / toggle) lines up on one line — canvas-subtle fill, `control-border` border, `rounded.md` corners, label-size text. Contract: the fleet design system → "Base UI" → **Select** (sized to `control`, 36px), and the `control` component token. Normalized from a shipped `styles.css` `.select-native`.

Inside a list, a settings group, a drawer or a sheet a field has no box: use [`row-control`](https://github.com/ferraroroberto/project-scaffolding/tree/main/app/webapp/static/_vendored/controls/row-control). This box is for a control that stands on its own, outside any row.

## Files

| File | Role |
| --- | --- |
| `select-native.css` | Visual contract — the `control`-height native select. References design tokens only. |
| `select-native.html` | Markup skeleton to copy and adapt. |

## How to vendor

1. Copy this `select-native/` folder **verbatim** into your app's static dir (`app/webapp/static/_vendored/controls/select-native/`). Do **not** edit `select-native.css` per-app.
2. Link the CSS:
   ```html
   <link rel="stylesheet" href="/static/_vendored/controls/select-native/select-native.css">
   ```
3. Paste the skeleton, adapt the `<option>`s, give it a stable `id`/`name`, and wire change handling in your own JS.

## Markup contract

```html
<select class="select-native" aria-label="…">
  <option value="a">Option A</option>
  <option value="b">Option B</option>
</select>
```

- The `.select-native` class is the whole contract — a bare native `<select>`, no wrapper required.
- Height comes from an explicit `height: var(--hit-min, 44px)`. **Never** give a `<select>` its height via `min-height` or padding: iOS Safari ignores `min-height` on a bare `<select>` and renders it at its stubby intrinsic height, and a padding-derived height drifts off the 36px `control` lockstep. This gotcha — encoded once here — is why per-app selects kept rendering stubby.
- **The box is the 44px hit floor on every pointer**, real geometry rather than a hit-area expansion, because a native `<select>` or `<input>` has no `::before` to grow. The visible 36px control is the padding box inside a transparent vertical band (derived inside the component from `--hit-min` and `--control-h`), and its 1px boundary is an inset shadow. Inline controls beside it centre on the taller box.
- **The select drops its native look (`appearance: none`).** WebKit renders a select whose border band is transparent as its native menulist and discards the inset-shadow ring, so the boundary would vanish on iOS; with `appearance: none` the ring draws in every engine, a touch device still opens its native picker, and the chevron is two `--ink` gradients with `padding-right` left for it. `.input-native` keeps the native input and needs none of this.
- Width is unconstrained (a bare `<select>` sizes to content); set `width: 100%` in your own layout context (e.g. a stacked field or a grid cell) when you want it to fill.
- `.input-native` (a text input at the same control height) shares this one rule. The **modal** component (`_vendored/surfaces/modal/`) links this file for its row controls instead of re-declaring them, so an app vendoring `modal/` must vendor `select-native/` too.

## Required design tokens

| Token | Light value | Used for |
| --- | --- | --- |
| `--control-h` | `36px` | the visible control height (the `control` lockstep) |
| `--hit-min` (fallback `44px`) | `44px` | the select's box height (`hit-target.min`) |
| `--font-label` | `0.875rem` | option/label text |
| `--radius-md` | `12px` | corners |
| `--control-border` | `#818b98` (dark `#6e7681`) | border (WCAG 1.4.11 control boundary) |
| `--input-bg` | `var(--card-off)` (dark `#21262d`, the `border-muted` value) | fill — the control fill, never true black inside a dark card (project-scaffolding#356) |
| `--ink` | `#1f2328` | text |

## Don't diverge

`select-native.css` is vendored verbatim — to change the contract, change it **here in `project-scaffolding`** and re-vendor downstream. In particular, never re-introduce a `min-height`-based or padding-derived select height (the stubby-on-iOS regression this component exists to prevent). If your own CSS declares the same selector this file touches, use longhand properties or a disjoint media condition — a shorthand property at equal specificity is decided by source order, and can silently override a rule you didn't intend to touch. Streamlit POC spikes are exempt.
