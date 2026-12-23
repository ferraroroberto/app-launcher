"""Numbers fleet-config's chief enforces, read from the checkout it runs from.

Settings > Chief states them, and a copy here would drift the day fleet-config
changed one. The source is parsed, never imported or run; anything that cannot
be read is ``None`` (unknown), never a stand-in value.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_CHIEF_LIB = Path("skills") / "_lib" / "chief"
_HOOKS = Path("hooks")


def _whole_number(node: ast.expr) -> Optional[int]:
    """An int literal, or a product of them (``24 * 3600``); else ``None``."""
    if isinstance(node, ast.Constant):
        return node.value if type(node.value) is int else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        left, right = _whole_number(node.left), _whole_number(node.right)
        return None if left is None or right is None else left * right
    return None


def _read_constant(fleet_config_dir: str, module: Path, name: str) -> Optional[int]:
    if not str(fleet_config_dir or "").strip():
        logger.warning("⚠️ %s unknown: no fleet-config folder is set", name)
        return None
    path = Path(fleet_config_dir) / module
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, SyntaxError) as exc:
        logger.warning("⚠️ %s unknown: %s could not be read (%s)", name, path, exc)
        return None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name for target in node.targets
        ):
            value = _whole_number(node.value)
            if value is not None:
                return value
            break
    logger.warning("⚠️ %s unknown: %s does not assign it a plain number", name, path)
    return None


def compact_fresh_seconds(fleet_config_dir: str) -> Optional[int]:
    """How recent the handover log and plan must be for a self-compaction."""
    return _read_constant(fleet_config_dir, _CHIEF_LIB / "compact.py", "COMPACT_FRESH_SECONDS")


def mail_ttl_seconds(fleet_config_dir: str) -> Optional[int]:
    """The age at which a mailbox event is dropped."""
    return _read_constant(fleet_config_dir, _CHIEF_LIB / "mailbox.py", "INBOX_EVENT_TTL_SECONDS")


def turn_end_debounce_seconds(fleet_config_dir: str) -> Optional[int]:
    """How soon after a published turn end the hook drops the next one."""
    return _read_constant(fleet_config_dir, _HOOKS / "chief_inbox.py", "TURN_END_DEBOUNCE_SECONDS")
