"""One read-only list of every setting the voice connector and batch confirm
read: each one's value now and where in Settings it is set.

Settings › Chief › How the chief works shows it (``app/webapp/chief_explainer.py``),
and docs/interaction/voice-connector.md lists the same settings. A config file that cannot
be read makes every value unknown, never a default.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from src.voice_connector.guard import armed, batching
from src.voice_connector.standing import pacing
from src.voice_connector.standing.config import parse
from src.voice_connector.standing.switches import VENDOR_LABELS
from src.webapp_config import WebappConfig

VOICE_PATH = "Settings › Security › Voice connector"
_UNKNOWN = "unknown"
_NOTIFY_WORDS = {"turn_ended": "turns ended", "message": "new questions", "action": "prompts waiting"}


def _on_off(on: bool) -> str:
    return "on" if on else "off"


def voice_settings(cfg: WebappConfig, armed_path: Optional[Path] = None) -> List[Dict[str, str]]:
    """``[{key, text, path}]``, in the order the owner meets them."""
    readable = not cfg.load_error
    vc = parse(cfg.voice_connector)
    window = armed.describe(armed_path)
    pace = pacing.parse(cfg.voice_connector)

    def item(key: str, label: str, value: str, path: str = VOICE_PATH) -> Dict[str, str]:
        return {"key": key, "text": f"{label}: {value if readable else _UNKNOWN}", "path": path}

    assistants = ", ".join(VENDOR_LABELS[v] for v in sorted(vc.vendors)) or "none"
    updates = ", ".join(_NOTIFY_WORDS[k] for k in sorted(vc.notify)) or "off"
    left = f"armed, {armed.left_words(window['seconds_left'])} left" if window["armed"] else "not armed"
    return [
        item("enabled", "Voice connector", _on_off(vc.enabled)),
        item("vendors", "Assistants switched on", assistants),
        # The window is its own file, readable whatever the config says.
        {"key": "armed", "text": f"Write tools: {left}", "path": VOICE_PATH},
        item("reply_timeout_s", "Reply wait", f"{vc.reply_timeout_s} s"),
        item("show_steps", "Intermediate steps", _on_off(vc.show_steps)),
        item(pacing.HOLD_KEY, "New steps reported after", f"{pace.hold_s} s"),
        item(pacing.GAP_KEY, "Gap between still-working updates", f"{pace.gap_s} s"),
        item("notify", "Proactive updates", updates),
        item("domains", "App domains", ", ".join(sorted(vc.domains)) or "none"),
        item("log_retention_days", "Call log keeps", f"{vc.log_retention_days} days"),
        item(batching.SETTING, "Batch confirm by voice", _on_off(batching.is_on(cfg)),
             batching.SETTINGS_PATH),
        {"key": "batchable", "path": "fixed, cannot be changed",
         "text": "Confirmed together: owner checks answered " + ", ".join(
             a.capitalize() for a in batching.ROUTINE_OWNER_ANSWERS)},
    ]
