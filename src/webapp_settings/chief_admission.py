"""The chief's admission limits: default, range and unit for each.

fleet-config's admission rule (``skills/_lib/chief/admission.py``) reads
these from ``GET /api/board/chief/settings`` under the same names and takes
its own default for an absent key; the defaults here are the rule's, so a
config that never set one behaves exactly as before.
"""

from __future__ import annotations

from typing import Dict

from src.webapp_settings.chief_timings import ChiefTiming, check_whole_numbers

CHIEF_ADMISSION: Dict[str, ChiefTiming] = {
    # Heavy lanes that may run at once; past it only light work starts.
    "admission_heavy_max": ChiefTiming(3, 1, 20, "lanes"),
    # Past the heavy limit, light work starts only while CPU use is at most this.
    "admission_cpu_max_pct": ChiefTiming(75, 10, 100, "percent"),
    # The same, for free memory.
    "admission_free_mem_min_gb": ChiefTiming(4, 1, 256, "GB"),
}


def check_chief_admission(cfg: object) -> None:
    """Raise ValueError unless every admission limit is a whole number in its range."""
    check_whole_numbers(cfg, CHIEF_ADMISSION)


def chief_admission_payload(cfg: object) -> Dict[str, int]:
    """The admission limits as stored, keyed by setting name."""
    return {name: getattr(cfg, name) for name in CHIEF_ADMISSION}
