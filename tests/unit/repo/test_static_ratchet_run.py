"""The gate's static-ratchet runner keeps jscpd's command line inside cmd.exe's limit."""

from __future__ import annotations

from pathlib import Path

from scripts import static_ratchet_run

FLEET_TOML = (Path(__file__).resolve().parents[3] / ".fleet.toml").read_text(encoding="utf-8")


def test_only_globs_the_vendored_exclude_covers_are_dropped():
    declared = static_ratchet_run.static_ratchet.vendored_globs(FLEET_TOML)
    kept = static_ratchet_run.uncovered_globs(FLEET_TOML)
    assert all("/_vendored/" in glob for glob in set(declared) - set(kept))
    # cmd.exe stops near 8,000 characters, npx's own expansion included.
    assert len(",".join(kept)) < 6500, "the jscpd ignore list is near the Windows limit again"
