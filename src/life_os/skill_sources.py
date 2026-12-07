"""The skill sources beside Life OS, and the arguments a launch may carry.

A skill source is one folder of skills with the working folder its sessions start
in. Life OS is always the first source, built from ``life_os_dir`` and
``life_os_packs`` exactly as before (its conversations, recap and calendar
features belong to it alone). ``skill_sources`` in the config holds the others;
an install that never set it reads as one source and its file is never rewritten.
``skills_dir`` is a checkout root whose ``.claude/skills`` holds the skills, the
same meaning ``life_os_dir`` has.

A launch's ``args`` ride after ``/<skill>`` inside the launch line the session
host splits, so :func:`validate_args` refuses anything a shell or the quoting
could read as more than text, one message per cause.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

# The id and label of the Life OS source, which no saved row may take.
LIFE_OS_SOURCE_ID = "life_os"
LIFE_OS_SOURCE_LABEL = "Life OS"

# A phone's groups stay a short list; the cap also bounds a hand-edited file.
MAX_SOURCES = 8
MAX_LABEL_LENGTH = 40
# One line of arguments, not a script.
MAX_ARGS_LENGTH = 300

# Safe in a URL path.
_SOURCE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
# What a shell or the launch line's own quoting would read as syntax.
_METACHARACTERS = "&|;<>^%$`'\""
# Besides letters and digits, the only characters the session host carries in a
# launch line (its own allowlist, less the quote that wraps the prompt and the
# ``;`` refused above), so a character it would reject is refused here with a 400.
_PLAIN_CHARACTERS = " .,:()[]{}_-/#?=@"
_FIELDS = ("id", "label", "skills_dir", "cwd")


class SourceError(ValueError):
    """A refused skill-source write; the message names the row and what is wrong."""


class ArgsError(ValueError):
    """Launch arguments that were refused; the message says why."""


@dataclass(frozen=True)
class SkillSource:
    """One folder of skills and the folder its sessions start in."""

    id: str
    label: str
    skills_dir: str
    cwd: str

    def as_dict(self) -> Dict[str, str]:
        return {"id": self.id, "label": self.label, "skills_dir": self.skills_dir, "cwd": self.cwd}


def load_skill_sources(raw: Dict[str, Any]) -> List[Dict[str, str]]:
    """The saved rows: every one with all four text fields, others dropped.

    Lenient on purpose: a folder moved since it was saved keeps its row, so a
    load never deletes the owner's entry. :func:`checked_skill_sources` is the
    strict reader of a Settings write.
    """
    value = raw.get("skill_sources")
    if not isinstance(value, list):
        return []
    rows: List[Dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        row = {key: item.get(key) for key in _FIELDS}
        if all(isinstance(text, str) and text.strip() for text in row.values()):
            rows.append({key: str(text).strip() for key, text in row.items()})
    return rows


def other_sources(cfg: Any) -> List[SkillSource]:
    """The saved sources beside Life OS, in saved order.

    A row repeating an earlier id, or taking Life OS's, is ignored, so every id
    the API takes names one source. Read from ``cfg`` at each call, never cached.
    """
    seen = {LIFE_OS_SOURCE_ID}
    sources: List[SkillSource] = []
    for row in load_skill_sources({"skill_sources": list(cfg.skill_sources or [])}):
        if row["id"] in seen or not _SOURCE_ID_RE.match(row["id"]):
            continue
        seen.add(row["id"])
        sources.append(SkillSource(**row))
    return sources


def life_os_source(cfg: Any) -> SkillSource:
    """Life OS as a source: both folders are ``life_os_dir``."""
    return SkillSource(LIFE_OS_SOURCE_ID, LIFE_OS_SOURCE_LABEL, cfg.life_os_dir, cfg.life_os_dir)


def find_other_source(cfg: Any, source_id: str) -> Optional[SkillSource]:
    """The saved source named ``source_id``; ``None`` for Life OS and for an unknown id."""
    return next((s for s in other_sources(cfg) if s.id == source_id), None)


def validate_args(raw: Any) -> str:
    """``raw`` as one line of launch arguments, ``""`` for none; an :class:`ArgsError` otherwise."""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ArgsError("arguments must be text")
    if "\n" in raw or "\r" in raw:
        raise ArgsError("arguments must be one line, with no line break")
    text = raw.strip()
    if len(text) > MAX_ARGS_LENGTH:
        raise ArgsError(f"arguments are at most {MAX_ARGS_LENGTH} characters, this has {len(text)}")
    for char in text:
        if char in _METACHARACTERS:
            raise ArgsError(f"arguments cannot contain {char!r}: a shell would read it as syntax")
        if ord(char) < 32 or ord(char) == 127:
            raise ArgsError("arguments cannot contain a control character")
        if not (char.isalnum() or char in _PLAIN_CHARACTERS):
            raise ArgsError(
                f"arguments cannot contain {char!r}: use letters, digits, spaces and "
                f"{_PLAIN_CHARACTERS.strip()}"
            )
    return text


def checked_skill_sources(value: Any) -> List[Dict[str, str]]:
    """``value`` as a clean source list, or a :class:`SourceError` naming the fault.

    Both folders must exist now, which is checked on a write and not on a load,
    where a folder gone since it was saved must not take the file down.
    """
    if not isinstance(value, list):
        raise SourceError("skill_sources must be a list")
    if len(value) > MAX_SOURCES:
        raise SourceError(f"at most {MAX_SOURCES} skill sources")
    rows: List[Dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict):
            raise SourceError("each skill source must be an object")
        rows.append(_checked_source(item))
    for field in ("id", "label"):
        seen = {LIFE_OS_SOURCE_ID if field == "id" else LIFE_OS_SOURCE_LABEL.casefold()}
        for row in rows:
            key = row[field].casefold()
            if key in seen:
                raise SourceError(f"{row[field]}: that {field} is already used")
            seen.add(key)
    return rows


def _checked_source(item: Dict[str, Any]) -> Dict[str, str]:
    label = " ".join(str(item.get("label") or "").split())
    if not label:
        raise SourceError("a skill source needs a label")
    if len(label) > MAX_LABEL_LENGTH:
        raise SourceError(f"a label is at most {MAX_LABEL_LENGTH} characters")
    source_id = str(item.get("id") or "").strip() or _slug(label)
    if not _SOURCE_ID_RE.match(source_id):
        raise SourceError(f"{label}: the id must be lowercase letters, digits, - or _ (at most 40)")
    row = {"id": source_id, "label": label}
    for field, what in (("skills_dir", "skills folder"), ("cwd", "working folder")):
        folder = str(item.get(field) or "").strip().strip('"').strip()
        if not folder:
            raise SourceError(f"{label}: give the {what}")
        if not Path(folder).is_dir():
            raise SourceError(f"{label}: the {what} does not exist: {folder}")
        row[field] = folder
    return {key: row[key] for key in _FIELDS}


def _slug(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", label.casefold()).strip("-")[:40]
