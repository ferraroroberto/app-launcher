"""local-llm-hub's lane attribution: what each agent lane uses of the machine.

Two loopback reads, both owned by the hub: the sampled per-lane figures
(``GET /admin/api/diagnostics/lanes``, served from its memory) and the
on-demand process list (``GET /admin/api/machines/processes``). Joining a
lane to a launcher session is :mod:`src.monitoring.lane_load`'s job.
"""

from __future__ import annotations

from typing import Any

from src.clients import _loopback_http, llm

# The lane figures come from memory; the process list takes a sample first.
_LANES_TIMEOUT = 1.0
_PROCESSES_TIMEOUT = 6.0


class HubLanesError(_loopback_http.LoopbackError):
    """The hub did not answer a lane read."""


def _get(base_url: str, path: str, timeout: float) -> Any:
    return _loopback_http.request(
        "GET", f"{base_url.rstrip('/')}{path}", error=HubLanesError, service="local-llm-hub",
        timeout=timeout, allow_empty=False, headers=llm.client_headers("lane-load"),
    )


def lanes(base_url: str) -> Any:
    return _get(base_url, "/admin/api/diagnostics/lanes", _LANES_TIMEOUT)


def processes(base_url: str) -> Any:
    return _get(base_url, "/admin/api/machines/processes", _PROCESSES_TIMEOUT)
