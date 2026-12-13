"""Antigravity launches turn on agy's context indicator for a PTY only (#3095)."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.launching import launcher


def _spawned_flags(monkeypatch, tmp_path: Path, flags: str, kind: str) -> str:
    captured: dict = {}

    def fake_create_session(port, project_dir, name, flags, **kwargs):
        captured["flags"] = flags
        return {"session_id": "agy-test", "kind": kwargs["kind"]}

    monkeypatch.setattr(launcher.session_client, "create_session", fake_create_session)
    launcher.spawn_claude_session(tmp_path, "proj", flags, 8446, kind=kind, agent="antigravity")
    return captured["flags"]


@pytest.mark.parametrize("flags", ["", "--model gemini-4-neon --effort low", "--continue"])
def test_an_agy_pty_gets_the_context_indicator(monkeypatch, tmp_path, flags):
    expected = f"--settings {launcher.AGY_CONTEXT_SETTINGS} {flags}".strip()
    assert _spawned_flags(monkeypatch, tmp_path, flags, "pty") == expected


def test_a_detached_agy_console_is_left_alone(monkeypatch, tmp_path):
    """Its `cmd /c` strips the JSON's quotes, and agy then refuses to start."""
    assert _spawned_flags(monkeypatch, tmp_path, "--model gemini-4-neon", "remote") == "--model gemini-4-neon"
