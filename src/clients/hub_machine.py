"""local-llm-hub's machine report and guarded actions, for the voice connector.

The hub owns the readings, the protection list, the single-use confirm, the
audit and the re-read after an action (its ``docs/operations/machine-actions.md``).
This client only asks, on the address Settings points at.

**A POST is sent once.** It goes over the pooled session without
:func:`~src.clients._loopback_http.pooled_request`'s reconnect retry, because a
dropped connection may come after the hub acted. The two ways a call can fail
are kept apart: :class:`HubUnreachable` (the hub never got it) and
:class:`HubOutcomeUnknown` (it may have).
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Mapping, Optional

import requests

from src.clients import _loopback_http, hub_url, llm
from src.webapp_config import WebappConfig, load_webapp_config

ROOT = "/admin/api/machines"
PROCESSES = "processes"
REPORT = "report"
FLAGS = "flags"

READ_TIMEOUT_S = 10.0
DRY_RUN_TIMEOUT_S = 25.0
# A Docker restart takes minutes and a prune runs three commands of up to ten
# minutes each; the hub finishes either way, this only waits to hear the end.
RUN_TIMEOUT_S = 1900.0


class HubError(_loopback_http.LoopbackError):
    """The hub did not give the answer asked for."""


class HubUnreachable(HubError):
    """Nothing reached the hub: it is off, has no usable address or refused the connection."""


class HubOutcomeUnknown(HubError):
    """The request may have reached the hub, and no usable answer came back."""


class HubRefused(HubError):
    """The hub answered no. ``kind`` is its refusal class, ``""`` when it named none."""

    def __init__(self, reason: str, status: int, kind: str = "") -> None:
        super().__init__(reason, status)
        self.kind = kind


def _refusal(resp: Any) -> HubRefused:
    try:
        detail = resp.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    if isinstance(detail, dict) and detail.get("reason"):
        return HubRefused(str(detail["reason"]), resp.status_code, str(detail.get("refused") or ""))
    return HubRefused(str(detail or f"HTTP {resp.status_code}"), resp.status_code)


class HubMachine:
    """The hub's machine routes. The address is read on every call, so the
    Settings switch and a moved hub apply without restarting the connector."""

    def __init__(self, load: Callable[[], WebappConfig] = load_webapp_config, *,
                 session: Optional[Any] = None) -> None:
        self._load = load
        self._session = session or _loopback_http.SESSION

    def _url(self, path: str) -> str:
        try:
            endpoint = hub_url.endpoint(self._load())
        except (OSError, ValueError) as exc:
            raise HubUnreachable(f"the hub's address could not be read: {exc}") from exc
        if not endpoint.url:
            raise HubUnreachable(endpoint.reason or "no hub address is set")
        return f"{endpoint.url.rstrip('/')}{ROOT}/{path}"

    def _call(self, method: str, path: str, timeout: float, body: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        url = self._url(path)
        try:
            # security-exempt: the hub address the owner set in Settings, checked to be loopback or LAN
            resp = self._session.request(method, url, timeout=timeout, json=body, allow_redirects=False,
                                         headers=llm.client_headers("voice-machine"))
        except (requests.ConnectTimeout, requests.exceptions.SSLError) as exc:
            raise HubUnreachable(exc.__class__.__name__) from exc
        except requests.ConnectionError as exc:
            never_sent = "NewConnectionError" in str(exc) or "refused" in str(exc).lower()
            raise (HubUnreachable if never_sent else HubOutcomeUnknown)(exc.__class__.__name__) from exc
        except requests.RequestException as exc:
            raise HubOutcomeUnknown(exc.__class__.__name__) from exc
        if resp.status_code >= 300:
            raise _refusal(resp)
        try:
            answer = resp.json()
        except ValueError:
            answer = None
        if not isinstance(answer, dict):
            raise HubOutcomeUnknown("the hub's answer could not be read")
        return answer

    def read(self, what: str) -> Dict[str, Any]:
        """One of :data:`PROCESSES`, :data:`REPORT` or :data:`FLAGS`. Blocking."""
        return self._call("GET", what, READ_TIMEOUT_S)

    def dry_run(self, action: str, target: Mapping[str, Any]) -> Dict[str, Any]:
        """What the action would take down, and the hub's confirm. Changes nothing."""
        return self._call("POST", "actions/dry-run", DRY_RUN_TIMEOUT_S,
                          {"action": action, "target": dict(target)})

    def run(self, action: str, target: Mapping[str, Any], confirm: str) -> Dict[str, Any]:
        """Spend the hub's confirm, once."""
        return self._call("POST", "actions/run", RUN_TIMEOUT_S,
                          {"action": action, "target": dict(target), "confirm": confirm})
