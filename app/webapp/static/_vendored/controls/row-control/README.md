# `row-control` — a field inside a row

The fleet's **borderless field**: a picker, number, text, date, link or add row in a list, a settings group, a drawer or a sheet. The label is on the left, the value is muted text on the right, and the row's hairlines are the only edges. The whole row is the target. It extends the [`settings-group`](https://github.com/ferraroroberto/project-scaffolding/tree/main/app/webapp/static/_vendored/surfaces/settings-group) row.

Two fields keep their capsule: a message or comment **composer** and a **search** field. A primary action such as Send stays a filled button. A control that stands alone, outside any row, is [`select-native`](https://github.com/ferraroroberto/project-scaffolding/tree/main/app/webapp/static/_vendored/controls/select-native).

## Files

| File | Role |
| --- | --- |
| `row-control.css` | Visual contract: the six kinds of row, the group outline and the edit surface. References design tokens only. |
| `row-control.html` | Markup skeleton, one row of each kind. |
| `number-row.js` | `bindNumberRow(input, onSave)`, `showNumberRow(input, value)`, `readNumberRow(input)` and the pure `parseNumber(text, rule)`. |
| `date-row.js` | `bindDateRow(row, onPick)`. |

## How to vendor

1. Copy this `row-control/` folder **verbatim** into your app's static dir (`app/webapp/static/_vendored/controls/row-control/`), with `settings-group/` beside it. Do **not** edit the files per-app.
2. Link the CSS after `settings-group.css`:
   ```html
   <link rel="stylesheet" href="/static/_vendored/controls/row-control/row-control.css">
   ```
3. Paste the rows you need, give each field its `data-track` id, and name the container's surface.
4. Switch on `row-box` in the app's [design lint ratchet](https://github.com/ferraroroberto/project-scaffolding/blob/main/docs/ratchets/web/design-lint-ratchet.md), which fails the next boxed field.

## Markup contract

| Row | Element | After the label |
| --- | --- | --- |
| Picker | `<label class="settings-row row-control">` | `select.settings-row-select`, then a chevron-down |
| Number | the same | `.settings-row-number` holding `input.settings-row-input` and `.settings-row-unit`, a pencil on a settings surface, then `.row-control-error` |
| Text | the same | `input.row-control-input` |
| Date | `<div class="settings-row row-control row-control-dated">` | `input.row-control-input`, a calendar `.icon-button`, then `input.row-control-date` |
| Links | `<div class="settings-row row-control">` | `.row-control-links` holding [`reference-link`](https://github.com/ferraroroberto/project-scaffolding/tree/main/app/webapp/static/_vendored/controls/reference-link)s |
| Add | `<button>` or `<label>` with `row-control-add` | a plus, then the words, or an `input.row-control-input` |

- **One fill, no ring.** Hover, press and keyboard focus fill the whole row with `--state-hover`. Nothing in the row draws an outline.
- **The glyph says what the row does**, so colour is never the only cue. Glyphs are inline Lucide SVG with `aria-hidden`.
- **A number is text with a keypad**: `type="text"` with `inputmode="numeric"` or `"decimal"`, its limits in `data-min` and `data-max`. `type="number"` changes its value on a wheel scroll. It is checked when the field is left; a refused one stays, with the reason under the row, and is not saved. Show a stored value with `showNumberRow`, which is also what Escape puts back.
- **A short fixed set of numbers is a picker**, and a continuous range is a slider with its value beside it.
- **A date row opens the native picker** from anywhere on it, and the keyboard still types into the text input. The app parses what is typed.
- In a drawer or a sheet, wrap a run of rows in `.row-control-group`, which draws the hairline box. Place it on `--card`: on `--card-2` the fill hardly shows.

## Surfaces

The container carries `data-row-surface`:

| Value | For | Rule |
| --- | --- | --- |
| `settings` | a Settings page | Every editable row ends in exactly one glyph: chevron-down, a switch or a pencil |
| `edit` | a drawer or sheet where nearly every row is a field | 44px rows, no pencil; values share one right edge |
| `read` | a screen that is mostly read | One Edit / Done toggle in the header may turn the rows editable |

Read-only facts go in a group of their own labelled **Info**, last. A destructive action stands alone below it.

## Required design tokens

Those of `settings-group`, and:

| Token | Light value | Used for |
| --- | --- | --- |
| `--number-row-width` (optional, fallback `6ch`) | `6ch` | a number's width |
| `--state-hover`, `--state-focus` (optional, falls back to `--card-2`) | `#eaeef2` | the filled row |
| `--card-2` | `#f6f8fa` | the filled row where the state tokens are not defined |
| `--danger-text` | `#a40e26` | a refused number and its reason |
| `--line`, `--radius` | `#d1d9e0` / `16px` | the group's outline |
| `--space-xs`, `--row-sm` | `4px` / `44px` | value ↔ unit gap, the edit surface's row height |

`settings-group.css` sets `--row-muted-hover`, the muted colour on a filled row in dark.

## Don't diverge

The files are vendored verbatim: to change the contract, change it **here in `project-scaffolding`** and re-vendor downstream. An app does not restyle a field class; the `row-box` contract fails a border, fill, shadow or outline put back on one. Streamlit POC spikes are exempt.
