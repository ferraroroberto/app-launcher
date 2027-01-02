"""The sessions list's context figure: the statusline's per-conversation file."""

from __future__ import annotations

import pytest

from src.session_view.context_snapshot import read_percent


@pytest.mark.parametrize("body, expected", [
    ('{"used_percentage": 30}', 30),
    ('{"used_percentage": 5.84}', 6),
    ('{"used_percentage": 0}', 0),
    # Early in a session and right after /compact: not reported, never zero.
    ('{"used_percentage": null}', None),
    ('{"used_percentage": "30"}', None),
    ('{}', None),
    ('[]', None),
    ('{"used_perc', None),
])
def test_the_figure_or_unknown(tmp_path, body, expected):
    folder = tmp_path / "session-context"
    folder.mkdir()
    (folder / "conv-1.json").write_text(body, encoding="utf-8")
    assert read_percent(tmp_path / "sessions-state.json", "conv-1") == expected


def test_no_file_or_an_unsafe_id_is_unknown(tmp_path):
    (tmp_path / "secret.json").write_text('{"used_percentage": 9}', encoding="utf-8")
    for conversation in ("", "gone", "../secret"):
        assert read_percent(tmp_path / "sessions-state.json", conversation) is None
