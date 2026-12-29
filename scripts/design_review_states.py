"""The surface-map states the design-review synthetic instance seeds.

The design review's walk opens an entry whose ``walk`` names a ``state`` only
when the instance prints that name in its ``STATES=`` line, and it then clicks
the entry's trigger. The same control can do the real thing in another state,
so a name belongs in ``STATES`` only when the data written here (or the session
``design_review_synthetic.py`` launches) really holds it. A state that needs a
browser, UI or terminal stub is not seeded: an e2e test captures that surface.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List

from src import runtime_files

STATES = (
    "gate-host",
    "reply-names-files",
    "reply-names-folder",
    "saved-playbook",
    "telegram-bot",
    "telegram-session",
)

# No profile has this id, so no bot reads as running and the heal loop has nothing to restart.
CHANNEL_SESSION_LABEL = "telegram:visitor"

FILES_REPLY = "The summary is in `docs/summary.md`, next to the other notes in `docs/`."

GATE_HOSTS = [{"alias": "demo-gate", "destination": "demo@gate.invalid"}]


def _save(path: Path, text: str) -> None:
    runtime_files.make_dirs(path.parent)
    runtime_files.save_text(path, text)


def seed_states(*, app: Path, home: Path, project: Path, audit: Path, skill: str) -> None:
    """Write the file-backed states into the temp tree."""
    _save(project / "docs" / "summary.md", "# Summary\n\nA synthetic summary for the design review.\n")

    _save(audit / "briefs" / "playbooks.json", json.dumps({"synthetic-playbook": {
        "name": "Synthetic playbook", "text": "Read the README, then suggest one next step.",
        "source": "", "saved_at": 1.0}}))

    bot_dir = home / ".claude" / "channels" / "telegram-demo"
    runtime_files.make_dirs(bot_dir)
    _save(app / "config" / "channel_profiles.json", json.dumps({"profiles": [
        {"id": "demo", "label": "Demo bot", "skill": skill, "state_dir": str(bot_dir)}]}))


def reply_lines(base: Dict[str, object], timestamp: str) -> List[Dict[str, object]]:
    """The transcript reply that names a file and a folder of the demo project."""
    return [{**base, "type": "assistant", "timestamp": timestamp, "message": {
        "id": "msg-3", "role": "assistant", "content": [{"type": "text", "text": FILES_REPLY}]}}]
