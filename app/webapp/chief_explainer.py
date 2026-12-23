"""What Settings > Chief says about the chief's loop, as one payload.

The plain-words steps, the asks and never lists and the fixed rules live here,
beside the doorbell and fallback code that enforces them. Every number comes
from the constant or setting the runtime reads, never from the text itself. A
value that cannot be read is said to be unknown, never replaced by a default.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from app.webapp import chief_doorbell, chief_fallback
from app.webapp.routers.board import board_chief
from src.board.live import transcript
from src.chief import fleet_constants
from src.chief import pointer as chief_pointer
from src.voice_connector.standing.settings_map import voice_settings
from src.webapp_config import MAX_CHIEF_WORKER_CAP, MIN_CHIEF_WORKER_CAP, WebappConfig

#: The loop, left to right: ``(id, label, one sentence)``.
STEPS = (
    ("lane-ends", "Lane ends",
     "A worker finishes a turn, asks something or exits, and leaves one event in the chief's mailbox."),
    ("doorbell", "Doorbell",
     "The launcher types one fixed line, with no data in it, into the idle chief to say mail is waiting."),
    ("inbox", "Inbox",
     "The chief claims the waiting events; one it never finishes is offered to it again."),
    ("verify", "Verify",
     "It checks a worker's claim of being done before it trusts it."),
    ("stop-and-plan", "Stop and plan",
     "Once the issue is merged and checked, it stops that worker and updates its plan."),
    ("drain-next", "Drain next",
     "With auto-drain on, a free worker slot goes to the next queued plan item that can start."),
)

ASKS = (
    "A decision is yours to make.",
    "A worker needs your own word before it goes on.",
    "Work would destroy something that cannot be recreated.",
)

NEVER = (
    "Restarts the session-host, which would end every session.",
    "Approves a permission prompt.",
    "Touches a session of yours that you did not ask about.",
)

_UNKNOWN = "unknown"


def _span(seconds: float) -> str:
    """``600`` -> ``10 minutes``. A single day stays in hours (``24 hours``)."""
    total = int(seconds)
    for size, unit, floor in ((86400, "day", 172800), (3600, "hour", 3600), (60, "minute", 60)):
        if total >= floor and total % size == 0:
            count = total // size
            break
    else:
        count, unit = total, "second"
    return f"{count} {unit}{'' if count == 1 else 's'}"


def _on_off(value: bool) -> str:
    return "on" if value else "off"


def right_now(cfg: WebappConfig) -> List[Dict[str, Any]]:
    """The live settings, each with the id of the control that changes it. An
    unreadable settings file leaves ``cfg`` holding defaults, so every value
    is unknown then."""
    readable = not cfg.load_error

    def item(
        key: str, label: str, setting: str,
        read: Callable[[], Any], words: Callable[[Any], str],
    ) -> Dict[str, Any]:
        value = read() if readable else None
        shown = _UNKNOWN if value is None else words(value)
        return {"key": key, "value": value, "text": f"{label} {shown}", "setting": setting}

    compact_off = readable and cfg.chief_auto_compact_threshold == 0
    return [
        item("chief_worker_cap", "Worker cap", "chiefWorkerCap",
             lambda: cfg.chief_worker_cap, str),
        item("chief_doorbell", "Doorbell", "chiefDoorbellToggle",
             lambda: chief_doorbell.doorbell_on(cfg), _on_off),
        item("chief_fallback_minutes", "Fallback ring", "chiefFallbackMinutes",
             lambda: chief_fallback.fallback_minutes(cfg),
             lambda v: f"after {v} min" if v else "off"),
        item("chief_auto_drain", "Auto-drain", "chiefAutoDrainToggle",
             lambda: cfg.chief_auto_drain, _on_off),
        # Off disables the percent field, so the switch is what can be focused.
        item("chief_auto_compact_threshold", "Compact",
             "chiefAutoCompactToggle" if compact_off else "chiefAutoCompactThreshold",
             lambda: cfg.chief_auto_compact_threshold,
             lambda v: f"at {v}%" if v else "off"),
        item("chief_rering_seconds", "Re-ring", "chiefReringSeconds",
             lambda: int(chief_doorbell.rering_seconds(cfg)), lambda v: f"after {v} s"),
        item("chief_reoffer_minutes", "Re-offer mail", "chiefReofferMinutes",
             lambda: chief_doorbell.claim_stale_ms(cfg) // 60_000, lambda v: f"after {v} min"),
        item("chief_hold_minutes", "Turn-end hold", "chiefHoldMinutes",
             lambda: cfg.chief_hold_minutes, lambda v: f"once per {v} min"),
        item("chief_stall_minutes", "Stall watchdog", "chiefStallMinutes",
             lambda: cfg.chief_stall_minutes, lambda v: f"{v} min"),
    ]


def _compact_rule(fresh: Optional[int]) -> str:
    when = f"in the last {_span(fresh)}" if fresh is not None else f"recently (how recently: {_UNKNOWN})"
    return (
        "The chief compacts itself only when its handover notes and plan were written "
        f"{when}, so nothing is lost."
    )


def _mail_rule(ttl: Optional[int]) -> str:
    dropped = (
        f"Mail older than {_span(ttl)} is dropped." if ttl is not None
        else f"Old mail is dropped (age limit: {_UNKNOWN})."
    )
    return (
        f"{dropped} A worker start still pending after "
        f"{_span(transcript.STALLED_DISPATCH_AFTER.total_seconds())} shows as stalled on the Board."
    )


def fixed_rules(fleet_config_dir: str) -> List[str]:
    """The detailed safety rules, none of them changeable from the app."""
    return [
        f"The doorbell looks every {_span(chief_doorbell.TICK_SECONDS)} and rings only after the "
        f"reason has held for {_span(chief_doorbell.DEBOUNCE_SECONDS)}, so workers that finish "
        "together cause one ring.",
        "It types only into a chief idle at its prompt with nothing half-typed, and its line "
        "carries no data. A chief that says it is working but has printed nothing for "
        f"{_span(chief_doorbell.STALE_WORKING_SECONDS)} counts as idle.",
        f"The fallback check looks every {_span(chief_fallback.TICK_SECONDS)}.",
        "A message sent to a worker is resent only when its conversation shows it never arrived, "
        "and never after every send failed, because a repeated message could run a merge twice.",
        "One live session per repo. The chief itself never counts against the worker cap "
        f"({MIN_CHIEF_WORKER_CAP} to {MAX_CHIEF_WORKER_CAP}).",
        "A yolo start needs an explicit confirmation.",
        "One session per Telegram bot.",
        f"A chief restart waits up to {_span(board_chief.CHIEF_STOP_WAIT_S)} for the old chief "
        "to quit, so two chiefs never run.",
        _compact_rule(fleet_constants.compact_fresh_seconds(fleet_config_dir)),
        _mail_rule(fleet_constants.mail_ttl_seconds(fleet_config_dir)),
        "Resume offers a chief conversation up to "
        f"{_span(chief_pointer.POINTER_STALE_AFTER.total_seconds())} old.",
    ]


def explainer_payload(cfg: WebappConfig) -> Dict[str, Any]:
    """The whole panel. Reads two fleet-config files: call it off the loop."""
    return {
        "steps": [{"id": key, "label": label, "text": text} for key, label, text in STEPS],
        "now": right_now(cfg),
        "voice": voice_settings(cfg),
        "asks": list(ASKS),
        "never": list(NEVER),
        "rules": fixed_rules(cfg.fleet_config_dir),
    }
