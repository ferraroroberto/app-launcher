"""Which saved capture a running session's conversation is, for Live now's Pin.

The conversation index lags a running session, so the captures themselves are
read: each header carries its session id. A capture's head is read once per
modification, and a match is verified by the same parser the list uses, so a
pin lands on the row the list shows. Blocking file IO.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Dict, Iterator, Set, Tuple

from src.life_os.history import MAX_HEADER_BYTES, history_source
from src.life_os.layout import LifeOsLayout, skill_file
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)
_HEAD_SID_RE = re.compile(rb'sid="([0-9A-Za-z-]+)"')

# Both keyed on the path: the ids its head names, as of one mtime; and the
# verified capture of a session id, which never changes while the file exists.
_heads: Dict[Path, Tuple[int, Set[str]]] = {}
_found: Dict[str, Tuple[str, Path]] = {}


def _captures(cfg: WebappConfig) -> Iterator[Tuple[str, Path]]:
    for skill in LifeOsLayout.from_config(cfg).skills():
        for parts in (("conversations",), ("conversations", "archive")):
            folder = skill_file(skill, *parts)
            if folder is None or not folder.is_dir():
                continue
            for entry in folder.glob("*.md"):
                path = skill_file(skill, *parts, entry.name)
                if path is not None and entry.name != "index.md":
                    yield skill.id, path


def _head_sids(path: Path) -> Set[str]:
    stamp = path.stat().st_mtime_ns
    cached = _heads.get(path)
    if cached is None or cached[0] != stamp:
        with path.open("rb") as handle:
            head = handle.read(MAX_HEADER_BYTES)
        cached = (stamp, {sid.decode().lower() for sid in _HEAD_SID_RE.findall(head)})
        _heads[path] = cached
    return cached[1]


def saved_captures(cfg: WebappConfig, sids: Set[str]) -> Dict[str, Tuple[str, str]]:
    """``{sid: (skill id, capture file)}`` for those of ``sids`` already saved.

    A missing id means Life OS has not recorded that conversation. The newest
    capture wins when several carry one id. Raises ``OSError`` when that could
    not be established, which the caller must not read as "not saved".
    """
    found = {sid: _found[sid] for sid in sids if sid in _found and _found[sid][1].is_file()}
    missing = sids - found.keys()
    if missing:
        named = [(skill, path, _head_sids(path) & missing) for skill, path in _captures(cfg)]
        named = sorted((c for c in named if c[2]), key=lambda c: c[1].stat().st_mtime_ns)
        sources = history_source(cfg).read([path for _, path, _ in named]) if named else []
        for (skill, path, _), source in zip(named, sources):
            if "sid" not in source:
                raise OSError(f"a capture's header could not be verified: {source.get('reason')}")
            sid = str(source["sid"]).lower()
            if sid in missing:
                found[sid] = _found[sid] = (skill, path)
    return {sid: (skill, path.name) for sid, (skill, path) in found.items()}
