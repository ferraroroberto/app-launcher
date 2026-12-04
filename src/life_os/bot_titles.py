"""A stable owner title for a Life OS bot chat's conversation.

A Telegram bot chat is one long-running conversation, and its history row shows
the digest topic, which the indexer regenerates on every refresh. This gives the
row a fixed name per skill instead, written through the same owner-title writer
as a rename, so a later rename of the row always wins (only an untitled row is
ever named here).

A conversation is a bot chat when a live session holding it carries a
``telegram:<profile>`` label; that label is the one marker the session host
stamps at spawn. Normal sessions, launcher-started ones included, carry none.
The label ends with the session, so :func:`bot_rule` also reads two markers that
outlive it: the capture's own channel turns and the fixed title written here.

Blocking work: callers run it off the event loop.
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Any, Dict, Iterable, List, Set

from src.launching.channel_profiles import label_profile_id
from src.life_os.index import read_index_entry
from src.life_os.layout import LifeOsLayout
from src.life_os.title import run_title_cli
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)

BOT_TITLE_PREFIX = "Telegram bot - "

RULE_LIVE_LABEL = "live-label"
RULE_BOT_TITLE = "bot-title"

# Capture files already logged as reclassified, so a list refresh does not repeat the line.
_reclassified_files: Set[str] = set()


def bot_title(skill_id: str) -> str:
    """The fixed owner title of a bot chat in ``skill_id``."""
    return f"{BOT_TITLE_PREFIX}{skill_id}"


def bot_conversation_ids(groups: Dict[str, List[Dict[str, Any]]]) -> Set[str]:
    """Conversation ids (lower-case) that a ``telegram:*`` session holds.

    ``groups`` is :func:`src.life_os.delete.group_by_conversation`'s map.
    """
    return {conversation for conversation, owners in groups.items()
            if any(label_profile_id(owner.get("label")) for owner in owners)}


def _log_owner_reclassified(row: Dict[str, Any], rule: str) -> None:
    """Log once per capture file that an owner title overrode a capture marker.

    Names the rule and the file only: the title is the owner's own text.
    """
    file = str(row.get("file") or "")
    if file in _reclassified_files:
        return
    _reclassified_files.add(file)
    logger.info("ℹ️ Life OS row listed as the owner's: owner title outranks rule=%s file=%s",
                rule, file)


def bot_rule(row: Dict[str, Any], bots: Set[str]) -> str:
    """The rule that makes ``row`` a Telegram bot's own conversation, or ``""``:
    a live ``telegram:*`` session holds it, its capture shows a bot chat
    (``bot_chat_rule``), or it carries the fixed bot title written while the
    chat was live (which outlives the session).

    A title that is not the fixed bot title is the owner's own rename, so it
    outranks the capture marker: the chat began with the bot but the owner took
    it over. A live ``telegram:*`` label still wins, because the bot is talking
    in that chat right now.
    """
    if str(row.get("sid") or "").lower() in bots:
        return RULE_LIVE_LABEL
    title = str(row.get("title") or "")
    if title and not title.startswith(BOT_TITLE_PREFIX):
        if row.get("bot_chat"):
            _log_owner_reclassified(row, str(row.get("bot_chat_rule") or "bot-chat"))
        return ""
    if row.get("bot_chat"):
        return str(row.get("bot_chat_rule") or "bot-chat")
    if str(row.get("title") or "").startswith(BOT_TITLE_PREFIX):
        return RULE_BOT_TITLE
    return ""


def split_system_rows(
    rows: Iterable[Dict[str, Any]], bots: Set[str],
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """``(normal, system)``: ``rows`` apart by whether :func:`bot_rule` names one.

    Order is kept in both lists. Nothing is dropped: the system rows are the
    bot chats the Life tab lists under System instead of among the owner's own.
    """
    normal: List[Dict[str, Any]] = []
    system: List[Dict[str, Any]] = []
    for row in rows:
        (system if bot_rule(row, bots) else normal).append(row)
    return normal, system


def pending_bot_rows(
    rows: Iterable[Dict[str, Any]], bot_ids: Set[str],
) -> List[Dict[str, Any]]:
    """Rows of a bot conversation that have no owner title and a readable capture."""
    return [row for row in rows
            if not row.get("title") and row.get("path") and row.get("skill")
            and str(row.get("sid") or "").lower() in bot_ids]


def _has_owner_title(path: Path) -> bool:
    """Whether the index row already carries a title; unreadable counts as titled.

    Re-read just before the write so an owner rename that landed since the list
    was built is never overwritten; when the index cannot be read, leaving the
    row alone is the safe answer.
    """
    row = read_index_entry(path)["index_json_row"]
    return row is None or bool(row.get("title"))


def apply_bot_titles(
    cfg: WebappConfig, rows: List[Dict[str, Any]], bot_ids: Set[str],
) -> int:
    """Write the fixed title onto each untitled bot row and mirror it into ``rows``.

    Best-effort: a missing or failing writer is logged and leaves that row on
    its digest topic. Returns the number of rows titled.
    """
    titled = 0
    layout = LifeOsLayout.from_config(cfg)
    for row in pending_bot_rows(rows, bot_ids):
        path = layout.resolve(str(row["path"]))
        title = bot_title(row["skill"])
        try:
            if path is None or _has_owner_title(path):
                continue
            proc = run_title_cli(cfg, row["skill"], row["file"], title)
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("⚠️ Life OS bot chat title not written: %s", exc)
            continue
        if proc.returncode != 0:
            logger.warning("⚠️ Life OS bot chat title writer exited %s: %s",
                           proc.returncode, (proc.stderr or "").strip()[:300])
            continue
        row["title"] = title
        titled += 1
    if titled:
        logger.info("ℹ️ Life OS bot chat titled: count=%d", titled)
    return titled
