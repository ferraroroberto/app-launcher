"""History as a pluggable source, so no skill-repo tab assumes one harness.

A source reads conversation captures for the tab. The app registers each one
under a name (``"index"``: the Claude/Codex captures the fleet's shared parser
reads; ``"copilot"``: :mod:`src.skill_repo.copilot_history`) and a tab opens the
one it wants with :func:`open_source`. A harness with no source yet is
registered when its source exists; an unknown name is an error that lists the
known ones, never a silent empty history.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Protocol


class HistorySource(Protocol):
    def read(self, paths: List[Optional[Path]], refusals: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """One result per path, in order; a ``None`` path gets its refusal reason."""
        ...


_factories: Dict[str, Callable[..., HistorySource]] = {}


def register_source(name: str, factory: Callable[..., HistorySource]) -> None:
    """Register ``factory`` under ``name``; a second registration replaces the first."""
    _factories[name] = factory


def open_source(name: str, **config: Any) -> HistorySource:
    """The source registered as ``name``, built from ``config``."""
    factory = _factories.get(name)
    if factory is None:
        raise KeyError(f"no history source {name!r}; registered: {', '.join(sorted(_factories)) or 'none'}")
    return factory(**config)
