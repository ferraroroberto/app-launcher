"""Batch confirmation: one spoken "confirm" carries out every held routine
owner-check answer at once, instead of one read-back and one confirm each.

What may be batched is fixed here, in code: an owner check answered
Validated, Done or Pending. Everything else keeps its own read-back and its
own ``confirm_action``: a stop, a yolo dispatch, a permission answer, a chief
question, an app domain's write, and an owner-check answer the chief has to
act on (problem, pause, close).

The switch is Settings > Agents > Chief > Batch confirm by voice
(``chief_voice_batch_confirm``), read from the config file on every call, so
turning it off takes effect at once without restarting the connector. It is a
top-level field, not part of the ``voice_connector`` block, because a change to
that block restarts the connector. A
config file that cannot be read reads as off. The voice tool
``turn_off_batching`` can only turn it off, through the launcher route
:data:`OFF_ROUTE`; turning it back on is the owner's, in Settings.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Mapping

from src.voice_connector.answers import refused, write
from src.voice_connector.launcher import LauncherError, Post
from src.webapp_config import WebappConfig, load_webapp_config

#: The config field the switch saves to.
SETTING = "chief_voice_batch_confirm"
#: Where the owner finds the switch.
SETTINGS_PATH = "Settings › Agents › Chief › Batch confirm by voice"
#: The launcher route that turns batching off; it cannot turn it on.
OFF_ROUTE = "/api/voice-connector/batching-off"

#: The tool whose held answers may be batched, and the routine answers.
BATCH_TOOL = "answer_chief"
ROUTINE_OWNER_ANSWERS = ("validated", "done", "pending")


def batchable(tool: str, arguments: Mapping[str, Any]) -> bool:
    """Whether a held action is a routine owner-check answer."""
    if tool != BATCH_TOOL or arguments.get("kind") != "owner":
        return False
    answer = arguments.get("answer")
    return isinstance(answer, Mapping) and answer.get("answer") in ROUTINE_OWNER_ANSWERS


def is_on(cfg: WebappConfig) -> bool:
    """The switch as ``cfg`` holds it; an unreadable config reads as off."""
    return not cfg.load_error and getattr(cfg, SETTING, False) is True


def enabled(load: Callable[[], WebappConfig] = load_webapp_config) -> bool:
    """The switch as the config file holds it now."""
    try:
        return is_on(load())
    except Exception:  # noqa: BLE001 - a switch that cannot be read is off
        return False


TURNED_OFF = ("Batch confirm is off now: each answer is read back and confirmed on its own. Turn it back "
              f"on in {SETTINGS_PATH}.")
IS_OFF = ("Batch confirm is off, so nothing was done together. Confirm each answer on its own with its "
          f"confirm id, or turn batching back on in {SETTINGS_PATH}.")


def turn_off(post: Post) -> Dict[str, Any]:
    """Turn batching off through the launcher, so Settings shows it at once."""
    try:
        write(post, OFF_ROUTE, {})
    except LauncherError as exc:
        raise refused(exc) from exc
    return {"on": False, "message": TURNED_OFF, "verdict": "off"}
