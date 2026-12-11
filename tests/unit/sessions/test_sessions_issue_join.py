"""``GET /api/claude-code/sessions`` carries each session's ``issue``, the
``repo#N`` of the active-issue marker it owns, as the Board card does, so the
shared ``sessionTitle()`` names a shell-titled session the same on both tabs."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


def test_a_session_owning_an_issue_marker_carries_its_repo_and_number(webapp_client):
    client, app, overrides = webapp_client
    overrides["session"].list_sessions.return_value = [
        {"session_id": "s1", "kind": "pty", "agent": "antigravity", "alive": True,
         "project_dir": "C:/<root>/proj", "live_title": "C:\\Windows\\system32\\cmd.EXE"},
        {"session_id": "s2", "kind": "pty", "agent": "claude", "alive": True,
         "project_dir": "C:/<root>/proj"},
    ]
    Path(app.state.webapp_config.sessions_state_file).with_name("active-issues.json").write_text(
        json.dumps({"proj#7": {
            "repo": "proj", "number": 7, "branch": "feat/7-x",
            "started_at": datetime.now(timezone.utc).isoformat(), "owner_session_id": "s1",
        }}), encoding="utf-8")
    issues = {s["session_id"]: s["issue"] for s in client.get("/api/claude-code/sessions").json()["sessions"]}
    assert issues == {"s1": "proj#7", "s2": None}
