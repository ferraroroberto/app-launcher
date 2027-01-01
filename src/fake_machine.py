"""Invented machine readings for the disposable test instances.

The gate's webapp and the design-review synthetic instance set
``LAUNCHER_FAKE_MACHINE=1`` so the listening-ports list, the CPU reading and the
private address come from here, never from the box running them: two captures of
one commit then show the same rows and the same load.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List

from src.diagnostics import PortOwner

FAKE_MACHINE_ENV = "LAUNCHER_FAKE_MACHINE"

PRIVATE_IP = "192.0.2.10"

_APPS = ((8601, "sample-notes"), (8602, "sample-board"), (8603, "sample-gallery"))


def enabled() -> bool:
    return os.environ.get(FAKE_MACHINE_ENV) == "1"


def port_owners() -> List[PortOwner]:
    return [
        PortOwner(
            pid=4100 + i, port=port, name="python.exe", exe="/demo/bin/python",
            cwd=f"/demo/apps/{slug}", cmdline=["python.exe", "-m", "uvicorn", slug],
            addresses=("127.0.0.1",),
        )
        for i, (port, slug) in enumerate(_APPS)
    ]


def machine_cpu() -> Dict[str, Any]:
    """A calm, fixed hub machine reading, shaped like ``lane_load.machine``."""
    split = {"lane": 6, "job": 1, "app": 3, "other": 2, "idle": 88}
    return {"state": "ok", "percent": 12, "owners": [{"id": k, "percent": v} for k, v in split.items()]}


def load_reading() -> Dict[str, Any]:
    """A calm, fixed sampler reading, shaped like ``system_load.read``."""
    return {
        "level": "normal",
        "reason": None,
        "cpu_percent": 12.0,
        "memory": {"used_bytes": 8 * 2**30, "total_bytes": 16 * 2**30, "percent": 50.0},
        "top": [
            {"name": "sample-browser", "cores": 0.4, "count": 6, "owner": None},
            {"name": "sample-editor", "cores": 0.2, "count": 2, "owner": None},
            {"name": "sample-indexer", "cores": 0.1, "count": 1, "owner": None},
        ],
        "other_cores": 0.3,
        "cores": 8,
        "age_seconds": 1.0,
    }
