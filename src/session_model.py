"""The model a live session runs, as a short display name.

Derived on the webapp side from fields the session-host already reports --
the spawn ``flags`` (Antigravity's catalog is read from its CLI) and, for Codex, its OSC ``live_title`` -- plus, for Claude,
the ``transcript_model`` the webapp reads from the session's transcript
(:func:`src.board.live.sessions.attach_transcript_model`). Never from a new
session-host field: a change to the session-host's import closure is not live
until ``:8446`` restarts, and that restart kills every live session.
A Claude switch the webapp has confirmed also counts until the transcript
reports a model (:func:`remember_switch`).

Never guesses. A session launched on the agent's default model carries no
``--model`` flag and no model in its title, so until it has answered it gets
``None`` (no pill), not a plausible-looking wrong name.
"""

from __future__ import annotations

import shlex
from typing import Any, Dict, List, Mapping, Optional

from src.launching import agy_models
from src.launching.model_catalog import (
    CLAUDE_SESSION_MODEL_SPECS,
    CODEX_MODEL_SPECS,
    PI_MODEL_SPECS,
)


def _flag_value(flags: str, name: str) -> Optional[str]:
    """The value following ``name`` in a flags string, or ``None``."""
    try:
        tokens = shlex.split(flags or "", posix=False)
    except ValueError:
        tokens = (flags or "").split()
    for index, token in enumerate(tokens[:-1]):
        if token == name:
            return tokens[index + 1].strip("\"'")
    return None


def _catalog_label(specs: Mapping[str, Mapping[str, Any]], value: str) -> Optional[str]:
    spec = specs.get(value.strip().lower())
    return str(spec["label"]) if spec else None


def _codex_title_label(live_title: str) -> Optional[str]:
    """Codex titles its window ``<folder> | <model>``; the model is the live
    truth (an in-session ``/model`` switch lands here, the spawn flags don't)."""
    if "|" not in (live_title or ""):
        return None
    tokens = live_title.rsplit("|", 1)[1].split()
    return _catalog_label(CODEX_MODEL_SPECS, tokens[0]) if tokens else None


def _claude_id_label(model_id: str) -> Optional[str]:
    """Display name for a full Claude model id (``claude-opus-5-6``): the
    catalog family named as a whole hyphen-delimited segment, else ``None``."""
    segments = model_id.strip().lower().split("-")
    for family, spec in CLAUDE_SESSION_MODEL_SPECS.items():
        if family in segments:
            return str(spec["label"])
    return None


def session_model_label(session: Mapping[str, Any]) -> Optional[str]:
    """Display name ("Opus", "Sol") of the session's model, or ``None``."""
    agent = str(session.get("agent") or "claude").lower()
    flags = str(session.get("flags") or "")
    value = _flag_value(flags, "--model")
    if agent == "claude":
        answered = str(session.get("transcript_model") or "")
        if answered:
            # The model that last answered is the truth, so an id the catalog
            # lacks is not covered for by the spawn flag, which may be stale.
            return _claude_id_label(answered)
        return _catalog_label(CLAUDE_SESSION_MODEL_SPECS, value) if value else None
    if agent == "codex":
        from_title = _codex_title_label(str(session.get("live_title") or ""))
        if from_title:
            return from_title
        return _catalog_label(CODEX_MODEL_SPECS, value) if value else None
    if agent == "antigravity" and value:
        # From the spawn flag: an in-session `/model` switch is not seen here.
        return agy_models.model_label(value)
    if agent == "pi" and value:
        for spec in PI_MODEL_SPECS.values():
            if spec["model_arg"] == value:
                return str(spec["label"])
    return None


def on_neon(session: Mapping[str, Any]) -> bool:
    """Whether an Antigravity session was launched on a Neon model family.

    From the spawn ``--model`` flag, like :func:`session_model_label`: an
    in-session ``/model`` switch is not seen here.
    """
    if str(session.get("agent") or "claude").lower() != "antigravity":
        return False
    value = _flag_value(str(session.get("flags") or ""), "--model")
    return "neon" in (value or "").lower()


# Confirmed in-session switches the session's transcript does not report yet,
# by session id. A session with no prompt sent has no state row, so its model
# would otherwise fall back to the spawn flag and undo the switch on screen.
_SWITCHED: Dict[str, str] = {}


def remember_switch(session_id: str, label: str) -> None:
    """Hold ``label`` as the session's model until its transcript reports one."""
    _SWITCHED[str(session_id)] = label


def attach_models(sessions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Each session plus a ``model`` field (a display name or ``None``).

    Returns new dicts; the inputs are never mutated.
    """
    out: List[Dict[str, Any]] = []
    for sess in sessions:
        sid = str(sess.get("session_id") or "")
        if sess.get("transcript_model"):
            _SWITCHED.pop(sid, None)
        out.append({**sess, "model": _SWITCHED.get(sid) or session_model_label(sess)})
    return out
