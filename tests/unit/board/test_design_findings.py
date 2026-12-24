"""Reading the open findings out of a ``design-review`` issue's body."""

from __future__ import annotations

from src.board import design_findings

BODY = """Intro.

## Findings

- [ ] **COMP-05** (P2, scaffold → app) — An icon button draws a fill — 28 screens, worst desktop-light-x · standard
- [x] **TYPE-02** (P0, app) — Ticked — 2 screens, worst a
- [ ] **SURF-01** (P2, app) — Surfaces carry no id — 9: a, b +1 more · doc
- [ ] **TOUCH-01** (P0, app) — Passes again — 1 screen, worst a _(fixed — passes since 2026-10-01 @ abcdef0)_

## Accepted

- **LAYOUT-05** (P2, app) — Accepted — accepted: why
"""


def test_only_open_findings_are_read():
    assert design_findings.open_findings(BODY) == [
        {"rule": "COMP-05", "severity": "P2", "summary": "An icon button draws a fill", "screens": 28,
         "worst_screen": "desktop-light-x"},
        {"rule": "SURF-01", "severity": "P2", "summary": "Surfaces carry no id", "screens": None,
         "worst_screen": None},
    ]


def test_a_body_without_a_findings_list_is_unknown():
    entry = design_findings.repo_entry({"repo": "demo-app", "number": 1, "body": "moved", "note": None})
    assert entry["findings"] == entry["state"] == "unknown"
