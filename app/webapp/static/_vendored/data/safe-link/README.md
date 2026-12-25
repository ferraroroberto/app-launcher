# `safe-link` — text and links from data, safe in the page

Two functions for a page script that shows what somebody else wrote. Escaping keeps a value from opening a tag, but not a link from running code: `javascript:...` holds no character that HTML escapes. So a link target has its own check. The server half is `src/safe_files/safe_markup.py` (manifest key `safe_markup`).

## Files

| File | Role |
| --- | --- |
| `safe-link.js` | `esc(value)` and `safeUrl(value, fallback?)`. No markup, no styles. |

## Contract

- **`esc(value)`** returns the value as text for between two tags or inside a quoted attribute. `null` and `undefined` are empty.
- **`safeUrl(value, fallback = '#')`** returns the address when it is `http`, `https`, `mailto`, `tel` or relative, and `fallback` for anything else (`javascript:`, `data:`, `file:`, an empty value). It drops what a browser drops before it reads the scheme, so `java\nscript:` does not pass. The result is not escaped: set it on a property as it is, wrap it in `esc()` inside a template string.
- A link that opens a new tab also carries `rel="noopener noreferrer"`.
- An address the page made itself (`URL.createObjectURL`) needs no check, and `safeUrl` refuses `blob:`.

The security ratchet's `dom-link-without-scheme-check`, `html-link-without-scheme-check` and `html-sink-escaped` rules hold a page to it.

## How to vendor

1. Copy this `safe-link/` folder **verbatim** into `app/webapp/static/_vendored/data/safe-link/`.
2. Import it where data becomes a link or markup:
   ```js
   import { esc, safeUrl } from './_vendored/data/safe-link/safe-link.js';

   link.href = safeUrl(item.url);
   link.target = '_blank';
   link.rel = 'noopener noreferrer';
   list.innerHTML = `<li><a href="${esc(safeUrl(item.url))}">${esc(item.title)}</a></li>`;
   ```

## Required design tokens

None.
