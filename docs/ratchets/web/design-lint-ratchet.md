# Design lint ratchet

`scripts/design_lint_ratchet.py` is a baseline-and-ratchet stage of the gate. It runs `fleet-config`'s `design_lint` where the design spec applies and fails the change that adds a finding, so a design drift is blocked where it is made instead of found by the weekly `/design-sync` sweep.

## Why

`design_lint` is deterministic: the same tree and spec give the same rows. A check like that belongs in the gate. Run weekly, a non-canonical `data-state` value or an in-app edit of a vendored component lands, ships and is only then filed.

## Where it runs

Only where `fleet-config`'s `ux_surface.py applies` says the design spec applies (the `## UX surface` block). Elsewhere it prints "not applicable" and passes. The same answer names the surface: a web app is linted against `design.md` and `design.dark.md`, a static site against `design.web.md`.

It lints every file git tracks or does not ignore, staged or not. `design_lint` itself picks its files with `git ls-files`, so the stage runs it against a temporary copy of the index that also names the new files; the repo's own index is not written. Without this a freshly vendored component is read without the tokens it declares, and `--init` baselines a finding that is not there.

It needs a fleet machine. The config repo and `project-scaffolding` are found through the app's vendored `src/fleet_paths.py` ([fleet paths](https://github.com/ferraroroberto/project-scaffolding/blob/main/docs/shared-code/fleet-paths.md)); an app without it, or a machine with no answer there, falls back to `$FLEET_ROOT`, else the checkout that `~/.claude/skills/_lib` points at. A machine without them gets exit 3, never a pass.

## The rules

### `contract`

Every WARN or FAIL row of `design_lint contracts` is a finding, keyed by check id (and the evidence file, when the row names one). It fails when:

- the key is not in the baseline;
- a baselined WARN became a FAIL;
- the row names something the baseline does not.

What a row "names" depends on its text. A row that states totals (`23 arrow/shape character(s)`, `showing 6 of 9`) or ranked values (`18pxx3`) is held to those numbers, because its list of sites is cut off and shifts when one site is fixed. Any other row is held to its words, with line numbers removed, so a new stray value fails and an edit above a finding does not. The part of a row that only the component's publisher can fix (`fix upstream in project-scaffolding`) is ignored.

Two rows are printed and never counted: `spec-contrast`, a defect of the design spec rather than the app, and `accepted-exception`, a stale `[[design.accepted]]` entry that `/design-sync` reports.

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

There is no line marker.

## What is not checked

- `design_lint` cuts long site lists. In a row held to its words, a new item that sorts after a full list is not seen; fewer than the cap, every item is.
- A non-canonical `data-state` value is counted once however many elements use it, and only in an app that uses the lifecycle vocabulary at all.
- The `tokens`, `adoption` and `siblings` lenses, and the rendered leg: `/design-sync` and `/design-review` keep them.
- A sprite edit outside its `<symbol>` elements.
- A component folder removed whole: `design_lint` reads it as not adopted.

## What moves without a change in the app

The lint and the spec are read live from `fleet-config`, not vendored. A new check or a changed spec value there can fail an adopter's next gate. Fix the finding, or record it with `--update-baseline --allow-additions` so it shows in review.

## Exit codes

| Exit | Meaning |
|---|---|
| 0 | Pass, not enabled, or not applicable |
| 1 | A finding the baseline does not hold, the baseline is missing, or `--update-baseline` was refused |
| 2 | Bad configuration, baseline or arguments |
| 3 | **Not confirmed**: `fleet-config`, the scaffold checkout, the lint, the spec or git could not answer, the lint reports no `copy_state`, a vendored file cannot be read, or the scaffold is a shallow clone. A failure, never a pass |

## The baseline file

`.ratchets/design-lint.json`: `{"version": 1, "entries": [{"key": "contract: <check>" | "vendored: <component>/<file>", "items": {"<item>": N}}]}`, sorted, one entry per line. It only shrinks on its own.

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

`tests/ratchets/design_lint/test_design_lint_ratchet.py`: the comparison of contract rows, the not-confirmed paths, and, on a machine with the real `design_lint`, every vendored verdict against the lint's own answer and a seeded non-canonical state value and a seeded vendored edit each failing.
