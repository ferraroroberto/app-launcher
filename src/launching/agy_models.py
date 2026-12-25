"""The Antigravity CLI's model catalog, read from ``agy models``.

Every other catalog (``model_catalog.py``) is authored in this repo. agy's is
not: its model list changes with the account and the CLI build, so the launcher
asks the CLI and keeps the answer for a few minutes instead of copying ids.

``agy models`` prints one ``<id>\\t<label>`` row per *effort-suffixed* model
(``gemini-4-neon-xhigh``). The CLI's launch grammar, probed on 1.5.25, is
``--model <family> --effort <level>``: ``gemini-4-neon`` with ``xhigh`` runs,
a level the family lacks is refused, and a suffixed id with a different
``--effort`` is refused as a conflict. A model with no suffix
(``gemini-pro-orchestrator-neon``) takes no ``--effort`` at all. So rows are
grouped into families and the catalog offers a family with the efforts its
suffixed rows list.

The pickers do not offer every row: the owner runs Claude on the Claude agent, so
only :data:`OFFERED_FAMILIES` are offered (:func:`antigravity_specs`). The cache
keeps the whole read, so :func:`model_label` still names a model a saved preset or
a running session picked before it was hidden.

The webapp's page reads never wait for the CLI: they answer from the last read
and refresh behind the reply (:func:`read_now`, driven by the config router's
snapshot). A launch or a preset save, which acts on the list, still reads it
through :func:`antigravity_specs`.

A read that fails is reported as such (:func:`last_error`), never as an empty
catalog that looks like "agy has no models".
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import threading
import time
from typing import Any, Dict, Optional, Tuple

from src.env_path import effective_path
from src.subprocess_flags import NO_WINDOW

logger = logging.getLogger(__name__)

AGENT_ID = "antigravity"

# agy's ``--effort`` ladder, low to high; the order a family's efforts list in.
EFFORT_LADDER: Tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")

# The only families the pickers offer, in display order. A family agy stops
# listing stays in the catalog as an unavailable row instead of vanishing.
OFFERED_FAMILIES: Tuple[str, ...] = ("gemini-4-neon", "gemini-pro-orchestrator-neon")

# Long enough that the Settings and Coding pickers, which both read the catalog
# on every config load, share one subprocess; short enough that a model the
# account gains shows up without a restart.
TTL_SECONDS = 600.0
# ``agy models`` fetches over the network (it prints "Fetching available models").
_READ_TIMEOUT_SECONDS = 20.0

# After a failed read the next one waits this long: every config load asks, and a
# missing or hung agy would otherwise cost each of them a full timeout.
RETRY_SECONDS = 60.0

_lock = threading.Lock()
_cache: Optional[Tuple[float, Dict[str, Dict[str, Any]]]] = None
_last_error = ""
_retry_at = 0.0


def parse_models(output: str) -> Dict[str, Dict[str, Any]]:
    """The family catalog of ``agy models`` output; rows without a tab are skipped."""
    families: Dict[str, Dict[str, Any]] = {}
    for line in output.splitlines():
        model_id, tab, label = line.partition("\t")
        model_id, label = model_id.strip(), label.strip()
        if not tab or not model_id or " " in model_id:
            continue
        head, dash, suffix = model_id.rpartition("-")
        if dash and suffix in EFFORT_LADDER:
            family, effort = head, suffix
            name = label.rpartition(" (")[0] or label
        else:
            family, effort, name = model_id, "", label
        spec = families.setdefault(
            family, {"label": name, "efforts": [], "available": True}
        )
        if effort and effort not in spec["efforts"]:
            spec["efforts"].append(effort)
    for spec in families.values():
        spec["efforts"] = tuple(e for e in EFFORT_LADDER if e in spec["efforts"])
        # The preset form's starting pick, not a claim about agy's own default.
        if spec["efforts"]:
            spec["default_effort"] = "high" if "high" in spec["efforts"] else spec["efforts"][-1]
    return families


def _read() -> Dict[str, Dict[str, Any]]:
    """Run ``agy models``; raises :class:`RuntimeError` naming why it could not."""
    exe = shutil.which("agy", path=effective_path())
    if not exe:
        raise RuntimeError("agy is not installed")
    try:
        done = subprocess.run(
            [exe, "models"], capture_output=True, timeout=_READ_TIMEOUT_SECONDS,
            creationflags=NO_WINDOW, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"agy models timed out after {_READ_TIMEOUT_SECONDS:.0f}s") from exc
    except OSError as exc:
        raise RuntimeError(f"agy models could not run: {exc}") from exc
    text = done.stdout.decode("utf-8", errors="replace")
    families = parse_models(text)
    if done.returncode != 0 or not families:
        tail = done.stderr.decode("utf-8", errors="replace").strip()[-200:]
        raise RuntimeError(f"agy models gave no model list (exit {done.returncode}) {tail}".strip())
    return families


def _offered(families: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """The :data:`OFFERED_FAMILIES` of a full read; one agy lacks is unavailable."""
    return {
        family: families.get(family)
        or {
            "label": family,
            "efforts": (),
            "available": False,
            "unavailable_reason": "agy does not list this model",
        }
        for family in OFFERED_FAMILIES
    }


def antigravity_specs(*, refresh: bool = True) -> Dict[str, Dict[str, Any]]:
    """The family catalog the pickers offer; ``{}`` while it has never been read."""
    full = _read_cached(refresh=refresh)
    return _offered(full) if full else {}


def read_now() -> Dict[str, Dict[str, Any]]:
    """Read the catalog now, however fresh the last one is, and return what the
    pickers offer. Blocking; raises :class:`RuntimeError` when the read fails,
    which keeps the previous catalog."""
    with _lock:
        return _offered(_load(time.monotonic()))


def _load(now: float) -> Dict[str, Dict[str, Any]]:
    """One ``agy models`` read, recorded; the caller holds ``_lock``."""
    global _cache, _last_error, _retry_at
    try:
        families = _read()
    except RuntimeError as exc:
        if str(exc) != _last_error:
            logger.warning("⚠️ Antigravity model catalog not read: %s", exc)
        _last_error = str(exc)
        _retry_at = now + RETRY_SECONDS
        raise
    _last_error = ""
    _cache = (now, families)
    logger.info("ℹ️ Antigravity model catalog read: %d model families", len(families))
    return families


def _read_cached(*, refresh: bool) -> Dict[str, Dict[str, Any]]:
    """The cached full catalog (every family agy lists); ``{}`` while never read.

    Blocking (a subprocess on a cold or expired cache): callers off the event
    loop. ``refresh=False`` never spawns and returns what was last read, for the
    sync validators that run after the route has awaited one refresh; a cache
    past its age is still served there, only a refresh replaces it. A failed
    read keeps the previous catalog and records :func:`last_error`.
    """
    if not refresh:
        # No lock: a refresh holds it across the subprocess, and the event loop
        # reads this path.
        cached = _cache
        return cached[1] if cached else {}
    with _lock:
        now = time.monotonic()
        if _cache and now - _cache[0] < TTL_SECONDS:
            return _cache[1]
        if now < _retry_at:
            return _cache[1] if _cache else {}
        try:
            return _load(now)
        except RuntimeError:
            return _cache[1] if _cache else {}


def never_read() -> bool:
    """Whether no read has been tried yet, so no model has a name to show."""
    return _cache is None and not _last_error


def last_error() -> str:
    """Why the last read failed, ``""`` when it did not."""
    return _last_error


def model_label(model_id: str) -> Optional[str]:
    """The display name of a launched ``--model`` value, ``None`` when unknown.

    Accepts a family or a suffixed id (``gemini-4-neon-xhigh``) so a session
    whose model came from agy itself resolves the same name.
    """
    specs = _read_cached(refresh=False)
    value = model_id.strip().lower()
    spec = specs.get(value)
    if spec is None:
        head, _dash, suffix = value.rpartition("-")
        spec = specs.get(head) if suffix in EFFORT_LADDER else None
    return str(spec["label"]) if spec else None


def forget() -> None:
    """Drop the cache (tests)."""
    global _cache, _last_error, _retry_at
    with _lock:
        _cache, _last_error, _retry_at = None, "", 0.0

