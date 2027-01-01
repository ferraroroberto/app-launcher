# UX surface ratchet

`scripts/ux_surface_ratchet.py` is a stage of the pre-ship gate. It reads a web app's HTML and JS, the names its e2e tests give the surfaces they open, and its [UX surface map](https://github.com/ferraroroberto/project-scaffolding/blob/main/docs/ux-surface-map.md) (`docs/ux-surfaces.yaml`). **A surface with no id, an id with no entry and an entry with no walk always fail**: no baseline absorbs them. The other rules are counted per file and fail when a count rises above the committed baseline. It also renders the map on every run: the readable page (`docs/ux-surface-map.md`) is a build output that is never committed, so this is what proves one can still be made.

It holds the convention that the map and the code name the same surfaces:

> each surface root carries the same id as a constant `data-surface="<id>"`, a surface's entry and its attribute appear and disappear together, and every entry says how a walk opens it.

The map is only useful while it is complete. A surface added without an entry, an entry left behind when its surface goes, or one id on two surfaces each make the map wrong without anyone noticing; this stage makes each of them a gate failure in the PR that causes it.

It has the shape of the [usage track ratchet](https://github.com/ferraroroberto/project-scaffolding/blob/main/docs/ratchets/web/usage-track-ratchet.md): an opt-in `.fleet.toml` table, named rules, a committed baseline, the same flags, and exit 3 for "not confirmed". It reads JS through that ratchet's tokenizer, `scripts/usage_track_scan.py`, so the two read strings, templates, comments and blocks the same way; it reads and renders the map through `scripts/ux_surface_map.py`, the generator, so the ratchet and the page read the same file the same way. It is stdlib-only and imports nothing it scans.

## The rules

Every rule is on unless `rules` lists a subset.

| Rules | A hit |
|---|---|
| `unmarked-surface`, `invalid-surface-id`, `unmapped-surface`, `undeclared-walk` | **Always fails.** Never baselined: `--init` and `--update-baseline` write the baseline without it, name it and exit 1, and a count an older baseline still holds for one absorbs nothing |
| `stale-entry`, `duplicate-surface`, `dangling-link` | Counted per file against the baseline; fails when the count rises |
| `committed-page` | Never baselined; judged by whether the change touches the page (below) |

A genuine one-off in any rule but `committed-page` keeps a [reasoned exception](#exceptions).

### `unmarked-surface`

An element that is a surface by its markup, with no `data-surface`:

- a `<dialog>`;
- an element whose `role` is `dialog`, `alertdialog`, `menu` or `tabpanel`;
- an element with a `popover` attribute.

It is read in HTML (inline scripts included), in a JS string or template literal that holds markup, and from `document.createElement`: the variable it is assigned to is a surface root when its tag is `dialog`, or when `x.setAttribute('role', ...)`, `x.role =`, `x.setAttribute('popover', ...)` or `x.popover =` gives it one of the above later in the same block; it is marked when `x.dataset.surface =` or `x.setAttribute('data-surface', ...)` follows in that block.

An element in markup that carries `data-surface` and a constant `aria-hidden="true"` is a hit too: the id is there, and nothing that walks the page sees it. Drop the `aria-hidden`, or move the id to the element a person sees.

Screens, drill-ins and states are surfaces too, but nothing in their markup says so: they are held by the names the e2e tests give them (`unmapped-surface`), by the map and by the live walk.

### `invalid-surface-id`

Every surface id is a string literal matching `^[a-z0-9]+(?:[.-][a-z0-9]+)*$` (the e2e capture hook's name form), or a name bound to a module-level `const` string literal. Checked are a `data-surface` attribute in HTML or in a JS literal (a `${...}` hole or a Jinja `{{ ... }}` is a hit), `x.dataset.surface =` and `setAttribute('data-surface', ...)` values, the id of every map entry, and a name a test gives `surface(page, "<name>")`.

### `unmapped-surface`

An id no map entry lists, from either place that states one:

- **The code** declares it. The hit is on the code line: add the entry, or drop the attribute with the surface.
- **An e2e test** opens it: `surface(page, "<name>")`, the [capture hook](https://github.com/ferraroroberto/project-scaffolding/blob/main/tests/e2e/_surface.py). The hit is on the call. This is what catches a surface nothing in the markup announces: a state built at run time (`record.mic-silent`), a block JS builds with no role (`history.digest-summary`), a phone variant or a setting's variant under a name of its own (`history.take-menu-phone`). If it is a surface, give it an entry, with `root: none: <reason>` when it has no element of its own; if it is another surface in a different state, use that surface's id.

The name is read where the test states it: a literal, an f-string or a `+`, either side of a conditional, a loop over a literal table, every value of a literal dict the test looks up, and a call through a helper or a lambda in the same file that hands the name to the hook. Text known only at run time stands for anything, so `f"settings.{name}"` passes when some entry fits it and `f"settings.agent-{id}"` fails when none does. A name with nothing constant in it cannot be checked: the run prints how many there are.

### `undeclared-walk`

A map entry that does not say how the design review's walk opens it ([How a walk opens it](https://github.com/ferraroroberto/project-scaffolding/blob/main/docs/ux-surface-map.md#how-a-walk-opens-it)). The hit is on the entry's `- id:` line. An entry needs a `walk:` with one of:

- a `trigger` (what to click, optionally `from` another surface) or a `state` (a named app state or fixture);
- `none: <reason>`, for a surface no walk can open. A bare `none:` is a hit.

A `from` that names no entry, closes a circle, or names a surface whose own walk is `none` is a hit too. An unknown key, or `none` beside another key, makes the map invalid.

### `stale-entry`

A map entry whose id no element in the code carries. The hit is on the entry's `- id:` line: remove the entry with its surface, or, for a surface that has no element of its own (a gesture, a key, a state drawn inside another surface), say so with `root:` and `none: <reason>`. A bare `none:` with no reason still counts.

### `duplicate-surface`

An id declared on more than one element in the code, or listed by more than one map entry. Every site counts, so both copies are named. A surface drawn twice on purpose (one root for the mouse popover, another for the phone sheet) keeps one id and excepts the second root with `duplicate-surface-exempt: <reason>`.

### `dangling-link`

A `links` item whose `to:` id no map entry lists. The hit is on the link's `- to:` line: fix the id, add the entry, or drop the link with the surface it pointed at. The page draws such a link to a stub saying the entry is missing, so it is visible there too.

### `committed-page`

Git tracks the file named by `page`, or would add it because nothing ignores it. The page is generated from the map, so a committed copy only drags a regenerated file into every map edit. Add it to `.gitignore`; a tracked one goes with `git rm --cached`.

This rule is never baselined and has no exception. What it does depends on whether the change touches the page, measured from the merge base with `origin/main`:

| The page | Result |
|---|---|
| Added or edited by the change, or not yet tracked and not ignored | Fails, exit 1 |
| Committed earlier and left alone by the change | Listed on every run, not failing |
| Committed, with no merge base to measure from | **Not confirmed**, exit 3 |

The listed case is what lets the ratchet reach an app that still commits its page without turning its gate red. It is not a pass for the page: the app removes it, and from then on any change that brings it back fails.

## What it reads

- **Code:** every tracked or untracked-but-not-ignored file under `paths` with an HTML suffix (`.html`, `.htm`, `.jinja`, `.jinja2`, `.j2`) or a JS one (`.js`, `.mjs`), outside `exclude`, test folders, `node_modules`, `.venv`, `*.min.js` and every `[vendored]` destination. A surface a vendored component builds is stamped by the app's call site, which is scanned. A vendored file is read only for the ids it stamps itself (`build-watch`'s `app.update-banner`, `sign-in`'s `shared.login`): they keep a map entry from being stale, and no rule is applied to the vendored copy, since the app cannot edit it. A component served from the installed `fleet-helpers` package is read the same way, once a page or script of the app loads it. An app still lists such an id in its map; nothing fails if it does not.
- **The map:** the YAML file named by `map`, through the generator's strict subset reader and schema ([The map file](https://github.com/ferraroroberto/project-scaffolding/blob/main/docs/ux-surface-map.md#the-map-file)). Each `surfaces` item is an entry, counted on its `- id:` line. A map outside the subset or the schema (a tab, an anchor, an unknown key, an `area` not listed) fails the stage with its line, exit 1, and is never baselined: it has to be fixed before anything else can be counted.
- **The page:** only whether git has the file named by `page`; its content is never read.
- **The e2e tests:** every tracked or untracked-but-not-ignored `.py` file under `captures`, for its calls to the capture hook imported from `_surface`. The hook's own module is skipped. A file that does not parse is not confirmed.

## Exceptions

A single hit keeps its exception with a `<rule>-exempt: <reason>` comment (`//` in JS, `<!-- -->` in HTML, `#` in the map or a test) on the hit's own line or in the comment block right above it; in the map that is the block of `#` lines above the entry's `- id:` line or the link's `- to:` line. A marker with no reason exempts nothing.

## Configuration

```toml
[ux_surface_ratchet]
enabled  = true
baseline = ".ratchets/ux-surface.json"            # the default
map      = "docs/ux-surfaces.yaml"                         # the default: the source
page     = "docs/ux-surface-map.md"                        # the default: the build output, git-ignored
rules    = ["unmarked-surface", "invalid-surface-id", "unmapped-surface", "undeclared-walk", "stale-entry",
            "duplicate-surface", "dangling-link", "committed-page"]  # the default: all
paths    = ["app/webapp/static/**", "app/webapp/templates/**"]  # the default
captures = ["tests/e2e/**"]                                # the default: the Python tests that call surface()
exclude  = ["app/webapp/static/vendor/**"]
```

## Running it

| Command | What it does |
|---|---|
| `python scripts/ux_surface_ratchet.py` | Check: what the gate runs. |
| `--init` | Write the first baseline. Never overwrites an existing one; exits 1 while a never-baselined hit is left. |
| `--update-baseline` | Lower or drop entries. Refuses, and writes nothing, while anything rose. |
| `--update-baseline --allow-additions` | Raise or add entries of a baselined rule; shows in review. |
| `python scripts/ux_surface_map.py` | Write the page from the map, to read it (`--check` writes nothing and only proves the map renders). |

| Exit | Meaning |
|---|---|
| 0 | Pass, or the stage is not enabled |
| 1 | A never-baselined hit, a count rose, the change adds or edits a committed page, the map is missing or invalid, or the baseline is missing |
| 2 | Bad configuration, baseline or arguments; a `map` that names a Markdown file |
| 3 | **Not confirmed**: `git` could not list the tree, a file could not be read or is not UTF-8, a JS source's strings, comments or braces do not close, a test does not parse, or a committed page has no merge base to be measured from. Fails the gate; never a pass |

A missing map is not baselined: an app that enables the stage copies `docs/templates/ux-surfaces.yaml` first. A Markdown map from before the YAML source moves as [Moving a Markdown map](https://github.com/ferraroroberto/project-scaffolding/blob/main/docs/ux-surface-map.md#moving-a-markdown-map) says.

## Adopting it

1. Pin the [fleet-ratchets package](https://github.com/ferraroroberto/project-scaffolding/blob/main/docs/ratchets/general/ratchets-package.md); the stage runs after the usage track ratchet.
2. Copy the template to `docs/ux-surfaces.yaml`, walk the app ([Starting a map](https://github.com/ferraroroberto/project-scaffolding/blob/main/docs/ux-surface-map.md#starting-a-map)) and add `docs/ux-surface-map.md` to `.gitignore`.
3. Add the table and fix every unmarked, invalid, unmapped and undeclared hit: give the root its id, the id its entry, the entry its `walk`. None of them can be carried.
4. Run `--init` and commit the baseline: today's stale entries, duplicates and dangling links go in as debt. `--update-baseline` records each one fixed.

## Limits

- It sees surfaces that are surfaces by their markup, every surface that already carries an id and every surface a test names. A screen, drill-in or state with no `data-surface`, no entry and no test that captures it is invisible to it: nothing in the source says it is a surface. The design review's walk is the cross-check that reports one it opened.
- Whether an element that carries an id is drawn is not read. Two shapes the walk reports are out of reach for that reason:
  - An id on a wrapper the stylesheet gives no box (`display: contents`), or that stays empty while its children are drawn elsewhere (`lifeos.sources`). The markup, the map and the test all agree; only the rendered page shows that the element has no size. Put the id on the element that is drawn.
  - A capture taken while another surface is on screen (`today.detail-split`, captured while the drawer covered its placeholder). Which surface shows at that line depends on what the test did before it. Move the call to the moment the surface is open.
- An `aria-hidden` that JS sets or clears is not read, only a constant one in markup.
- A `walk` is checked for its shape, not run: a `trigger` that matches nothing, or a `state` nobody sets up, is for the walk to report.
- A `createElement` root marked in another function, after it was returned, is not seen: mark it where it is built, or except it with a reason.
- It holds ids and links, not contents: it does not check that an entry's `holds` or `does` still matches the controls on the surface.
