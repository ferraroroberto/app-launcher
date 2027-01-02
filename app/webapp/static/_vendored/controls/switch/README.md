# `switch` — the one boolean control

The fleet's canonical **switch** (shadcn Switch shape): a compact 44×26 track + 20px sliding thumb, no text label — state is read from thumb position + track color, with `role="switch"` + `aria-checked` for assistive tech. **The on-track is the accent (`accent-fill`)**, never green — a switch sits in the same palette as the buttons and tabs beside it (`design.md` `switch.trackOn`). A **state** toggle (alarm armed, a destructive mode) may substitute `danger` / `attention` where that state carries its own meaning; `success` is never a switch's on-colour. One canonical size everywhere; never a native checkbox for on/off. Contract: the fleet design system → `switch` token block + "Components" prose.

## Files

| File | Role |
| --- | --- |
| `switch.css` | Visual contract: track, thumb, on/disabled states, the 44px tap-target extension. References design tokens only. |
| `switch.js` | ESM builder — `switchEl(on, opts)` + `setSwitch(btn, on)`, the one write path so class and `aria-checked` can never drift apart. |
| `switch.html` | Static markup skeleton (prefer the builder). |

## How to vendor

1. Copy this `switch/` folder **verbatim** into your app's static dir. Do **not** edit `switch.css` / `switch.js` per-app.
2. Link the CSS:
   ```html
   <link rel="stylesheet" href="/static/_vendored/controls/switch/switch.css">
   ```
3. Build from JS:
   ```js
   import { switchEl, setSwitch } from '/static/_vendored/controls/switch/switch.js';
   const sw = switchEl(device.on, {
     label: 'Power ' + device.name,
     onToggle: (next, btn) => applyPower(device, next),  // you confirm, then:
   });
   row.appendChild(sw);
   // …after the backend confirms:
   setSwitch(sw, confirmedState);
   ```
   `onToggle` receives the *requested* state — optimistic flips are the caller's choice. Guard against double-taps with a busy flag while the request is in flight.

## Markup contract

```html
<button type="button" class="toggle [on]" role="switch"
        aria-checked="true|false" aria-label="Power Desk lamp">
  <span class="knob"></span><span class="toggle-label">ON|OFF</span>
</button>
```

- The `.toggle-label` is visually hidden by contract (`display: none`) — the label text exists for legacy/robustness only; ARIA carries the state.
- Disabled: set the `disabled` attribute (opacity recipe in the CSS).
- `aria-checked="true"` paints the accent on-track by itself, with or without the `on` class, so a switch written by hand or by a script that sets only the attribute is never drawn in the off colour while it reads as on (design-review `COLOR-04`). `setSwitch()` still writes both.
- The visible track is 26px; a `::before` extends the tap target to the 44px floor.

## Required design tokens

| Token | Light value | Used for |
| --- | --- | --- |
| `--control-border` | `#818b98` (dark `#6e7681`) | off-track fill: a control boundary, 3:1+ against `card` ; `--line` was about 1.4:1. `--toggle-track` is no longer read. |
| `--toggle-knob` | `#ffffff` (light) / `var(--ink)` (dark) | thumb fill |
| `--accent-fill` | `#0969da` (dark `#1f6feb`) | on-track fill; white thumb holds 4.63:1 in dark, track 3.73:1 against `card` |
| `--radius-pill` | `9999px` | track corners |
| `--segment-shadow` | `0 1px 3px rgba(31,35,40,0.18)` (dark `0 1px 3px rgba(1,4,9,0.6)`) | the thumb's raise; optional, falls back to the light value |

## Don't diverge

`switch.css` / `switch.js` are vendored verbatim — to change the contract, change it **here in `project-scaffolding`** and re-vendor downstream. In particular, don't re-inline the four-line render snippet per view file (the duplication this builder removes) and don't turn the on-track green again — the accent is the recorded design decision (it reversed the earlier green-on one). A state toggle that needs `danger` / `attention` overrides `background` on its own modifier class in the app, with the toggle's `.on` selector as specificity, rather than editing this file; an app that still declares its own `--on` is carrying a dead token to delete. If your own CSS declares the same selector this file touches (e.g. `.app`, `.card`), use longhand properties or a disjoint media condition — a shorthand property at equal specificity is decided by source order, and can silently override a rule you didn't intend to touch. Streamlit POC spikes are exempt.
