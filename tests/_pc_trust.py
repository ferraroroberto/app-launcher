"""Make Starlette's ``TestClient`` count as the PC itself.

``TestClient``'s peer is the string ``testclient``, which the vendored
``src.local_caller.is_local_caller`` refuses (it is not an address), so a test
that drives the PC's own path maps that one peer to loopback. Every other rule
holds as in production: a forwarding header still means the caller is not the
PC.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Optional

import pytest

from src import local_caller
from src.middleware import trust


def treat_testclient_as_pc(monkeypatch: pytest.MonkeyPatch) -> None:
    def _is_local_caller(peer: Optional[str], headers: Mapping[str, str]) -> bool:
        return local_caller.is_local_caller(
            "127.0.0.1" if peer == "testclient" else peer, headers
        )

    monkeypatch.setattr(trust, "is_local_caller", _is_local_caller)


def treat_testclient_as_remote(monkeypatch: pytest.MonkeyPatch) -> None:
    """Undo :func:`treat_testclient_as_pc` for one test whose fixture applied it."""
    monkeypatch.setattr(trust, "is_local_caller", local_caller.is_local_caller)
