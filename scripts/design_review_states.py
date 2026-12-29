"""The surface-map states the design-review synthetic instance seeds.

The design review's walk opens an entry whose ``walk`` names a ``state`` only
when the instance prints that name in its ``STATES=`` line, and it then clicks
the entry's trigger. The same control can do the real thing in another state,
so a name belongs in ``STATES`` only when the data written here (or the session
``design_review_synthetic.py`` launches) really holds it. A state that needs a
browser or terminal stub is not seeded: an e2e test captures that surface.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List

from src import runtime_files

STATES = (
    "gate-host",
    "ideas-to-triage",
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

# The ideas card loads this module out of the fleet-config folder, as it does the real skill's.
_SOURCES_MODULE = '''"""A stand-in for the inspiration-scan skill's ``sources`` module."""
from pathlib import Path


class ConfigError(Exception):
    pass


def state_root():
    return Path(__file__).resolve().parents[3] / "state"


def sources_path():
    return state_root() / "sources.toml"


def parse_config(text):
    raise ConfigError("the synthetic instance has no sources")
'''


def _save(path: Path, text: str) -> None:
    runtime_files.make_dirs(path.parent)
    runtime_files.save_text(path, text)


def seed_states(*, app: Path, home: Path, project: Path, audit: Path, fleet_config: Path, skill: str) -> None:
    """Write the file-backed states into the temp tree."""
    _save(project / "docs" / "summary.md", "# Summary\n\nA synthetic summary for the design review.\n")

    scan = fleet_config / ".claude" / "skills" / "inspiration-scan"
    _save(scan / "sources.py", _SOURCES_MODULE)
    idea: Dict[str, object] = {
        "id": "synthetic-idea", "title": "A synthetic idea to triage", "summary": "Nothing real; try the demo.",
        "source": {"name": "Demo feed", "kind": "rss"}, "published": "2026-09-01", "score": 0.8,
    }
    _save(fleet_config / "state" / "ideas.json",
          json.dumps({"digest": "2026-09-01", "ideas": [idea]}))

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
