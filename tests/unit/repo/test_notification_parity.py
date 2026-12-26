"""Settings › Notifications holds the same rows here and in app-launcher-lite:
kinds, quiet hours and urgent kinds, with their labels and usage ids.

Lite is read at ``origin/main`` of the checkout beside this one, so another
session's work in progress there cannot redden this repo. A PC without that
checkout skips: parity is then unchecked, not confirmed.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from src.git_utils import run_git

_PANE = "app/webapp/static/views/settings-pane.html"
_REPO = Path(__file__).resolve().parents[3]
_LITE = _REPO.parent / "app-launcher-lite"

# Declared differences. Lite has no tunnels, and only this app pushes a red nightly.
_MAIN_ONLY_KINDS = {"tunnel_on"}
_OWN_WORDING = {("kind", "job_failed")}


def _rows(html: str) -> list[tuple[str, str, str, str, str]]:
    """``(role, key, label, usage id, aria label)`` per row, in page order."""
    group = re.search(r'<section [^>]*id="webPushGroup".*?</section>', html, re.S)
    assert group, "no notification group in the Settings pane"
    rows = []
    for attrs, body in re.findall(r'<label class="settings-row"([^>]*)>(.*?)</label>', group.group(0), re.S):
        keyed = re.search(r'data-web-push-(kind|urgent)="(\w+)"', attrs)
        role, key = keyed.groups() if keyed else ("row", re.search(r'id="(\w+)"', attrs).group(1))
        label = re.search(r'class="settings-row-label"[^>]*>([^<]+)<', body).group(1)
        track = re.search(r'data-track="([^"]+)"', body).group(1)
        aria = re.search(r'aria-label="([^"]+)"', body)
        if (role, key) in _OWN_WORDING:
            label, aria = "", None
        rows.append((role, key, label, track, aria.group(1) if aria else ""))
    return rows


def test_notification_rows_match_lite():
    shown = run_git(_LITE, ["show", f"origin/main:{_PANE}"]) if _LITE.is_dir() else None
    if shown is None:
        pytest.skip(f"parity not checked: no readable app-launcher-lite at {_LITE}")
    lite = _rows(shown)
    main = _rows((_REPO / _PANE).read_text(encoding="utf-8"))
    assert not _MAIN_ONLY_KINDS & {key for _, key, *_ in lite}, "a main-only kind reached Lite: drop the exception"
    assert [r for r in main if r[1] not in _MAIN_ONLY_KINDS] == lite
