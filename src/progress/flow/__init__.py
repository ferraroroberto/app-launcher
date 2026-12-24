"""The Coding page's work-flow data: one row per issue, merge and lane, and what they show.

``store`` keeps the rows in SQLite, ``lanes`` reads the fleet's lane files,
``refresh`` fills the store, ``timeline`` joins an issue to its lanes and
``analysis`` answers ``GET /api/coding-flow``.
"""
