# `reference-link` — a name that opens what it names

The fleet's **inline reference link**: a script or definition id, a model name, a task title or a file name that is itself the tap target, inside a list, a table cell or running text. It replaces the local link-styled button classes that drew this one shape.

It is not an action. A control that *does* something takes a tier from [`button`](https://github.com/ferraroroberto/project-scaffolding/tree/main/app/webapp/static/_vendored/controls/button); a whole row that opens is an [`action-row`](https://github.com/ferraroroberto/project-scaffolding/tree/main/app/webapp/static/_vendored/controls/action-row).

## Files

| File | Role |
| --- | --- |
| `reference-link.css` | Visual contract: accent text, the 44px hit area, the focus ring, the truncating name. References design tokens only. |
| `reference-link.html` | Markup skeleton to copy and adapt. |

## How to vendor

1. Copy this `reference-link/` folder **verbatim** into your app's static dir (`app/webapp/static/_vendored/controls/reference-link/`). Do **not** edit `reference-link.css` per-app.
2. Link the CSS:
   ```html
   <link rel="stylesheet" href="/static/_vendored/controls/reference-link/reference-link.css">
   ```
3. Put the class on your element, keep its `data-track` id, and delete the local class.

## Markup contract

```html
<button type="button" class="reference-link" data-track="open-definition">Net revenue</button>

<a class="reference-link" data-track="open-issue" href="/issues/12">Issue 12</a>
```

- Use a `<button type="button">` when a script opens the target and an `<a href>` when a URL does.
- The text takes the size and weight of what surrounds it. An app may set `font-weight` or `font-family` from its own selector (a monospace file name); it does not restyle the colour, the underline or the hit area.
- A leading glyph or dot is a child before the text. Wrap the text in `.reference-link-text` then.
- A name that must stay on one line adds `reference-link-text--truncate` on that inner span. Give the full name in `title`. Never put `overflow: hidden` on the link itself: it would clip the hit area.
- A name with no spaces breaks anywhere rather than widen the page. A wrapped name is one block inside its sentence, since a button does not split across lines.
- A target that is not available is plain text, not a dimmed link.

- No pill, fill, border, padding or resting underline: the accent text and the leading glyph say it is a link, and hover or keyboard focus underlines it. In a row of fields, put the links in [`row-control`](https://github.com/ferraroroberto/project-scaffolding/tree/main/app/webapp/static/_vendored/controls/row-control)'s `.row-control-links`, where they end on the values' edge.

## Targets and spacing

The `::before` area is `--row-sm` (44px) tall and at least 44px wide, centred on the link, and takes no space: the line is as tall as it would be without the link. Two things follow.

- **One per row.** Links whose centres are closer than 44px have overlapping areas, and the later one takes the shared strip. In a list or a table, give each row at least 44px. Two links on neighbouring lines of one paragraph are the case text links are exempt from the floor for (WCAG 2.5.8, inline).
- **No clipping ancestor.** A cell or box with `overflow: hidden` cuts the area to its own edge. Give it the 44px height.

## Required design tokens

| Token | Light value | Used for |
| --- | --- | --- |
| `--accent-text` | `#0550ae` | text and its hover underline; `--accent` falls under 4.5:1 on a filled row in dark |
| `--accent` | `#0969da` | focus ring |
| `--row-sm` | `44px` | hit area |
| `--radius-sm` | `8px` | focus ring corners |
| `--space-xs` | `4px` | glyph ↔ text gap |

## Don't diverge

`reference-link.css` is vendored verbatim: to change the contract, change it **here in `project-scaffolding`** and re-vendor downstream. Streamlit POC spikes are exempt.
