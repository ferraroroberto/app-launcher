"""Where a local LLM hub is on this machine.

Every hub client asks here instead of writing the hub's address, so moving a
hub (or running the hub-lite on the full hub's port on another computer) is
one edit to one ignored file plus app restarts: no commit, no tracked file.

Lookup order for one hub, highest precedence first:

1. ``saved`` -- the app's own setting, when the owner typed one in Settings.
2. ``FLEET_<NAME>_URL`` -- an environment variable (``FLEET_LOCAL_LLM_HUB_URL``,
   ``FLEET_LOCAL_LLM_HUB_LITE_URL``), for one-off runs and CI.
3. ``~/.fleet/endpoints.toml`` key ``<name>`` -- the machine's own answer,
   never committed: ``local_llm_hub = "http://127.0.0.1:8000"``.
4. Detection, only when the caller passes ``detect=True``: the well-known hub
   addresses (this hub's first) are asked ``/healthz``, and only an answer in
   a hub's shape counts, so another service on one of those ports is not the
   hub. No hub answering is ``unknown`` with the reason, never a default.
5. The committed default in :data:`DEFAULTS`.

A set-but-wrong value (a malformed file, a URL that is not http or https) is
``unknown`` with the reason; it never falls through to a later step, so a typo
surfaces instead of quietly reaching some other hub.

A probe is one short request per address, made only when someone asks and the
last result is older than :data:`CACHE_SECONDS`; nothing polls on its own. A
caller with its own pooled session passes ``fetch``; the default uses
``urllib``.

Vendor-verbatim: adopters copy this file byte-identical into their own
``src/`` (like ``src/fleet_root.py``). Stdlib-only and side-effect-free at
import; every call re-reads the environment and the file, so a test or a
long-lived process sees a change. Reading the file needs 3.11+ (``tomllib``).
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

LOCAL_LLM_HUB = "local_llm_hub"
LOCAL_LLM_HUB_LITE = "local_llm_hub_lite"

# The address each hub listens on when nothing else says otherwise; the only
# place a fleet repo writes a hub address.
DEFAULTS = {
    LOCAL_LLM_HUB: "http://127.0.0.1:8000",
    LOCAL_LLM_HUB_LITE: "http://127.0.0.1:8020",
}
# What ``/healthz`` names itself on a hub; any other answer is some other service.
HUB_SERVICES = frozenset({"local-llm-hub", "local-llm-hub-lite"})
# A hub on loopback answers ``/healthz`` in milliseconds.
PROBE_TIMEOUT_S = 1.0
# How long one probe result, found or not, is reused.
CACHE_SECONDS = 30.0
# ``off`` stops detection: a test run or a disposable server must never reach
# the hub that happens to be running on the machine.
ENV_DETECT = "FLEET_HUB_DETECT"

SOURCE_SAVED = "saved"
SOURCE_ENV = "env"
SOURCE_MACHINE = "machine"
SOURCE_DETECTED = "detected"
SOURCE_DEFAULT = "default"
SOURCE_UNKNOWN = "unknown"

# (status, parsed JSON body or None); raises OSError when nothing answers.
Fetch = Callable[[str, float], tuple[int, object]]


@dataclass(frozen=True)
class HubEndpoint:
    """An address and where it came from; ``url`` is empty only when ``unknown``."""

    url: str
    source: str
    reason: str = ""


def env_var(name: str) -> str:
    """The environment variable that overrides the machine file for ``name``."""
    return f"FLEET_{name.upper()}_URL"


def endpoints_path() -> Path:
    """The machine-local file of hub addresses, in the harness-neutral ``~/.fleet``."""
    return Path.home() / ".fleet" / "endpoints.toml"


def _checked(raw: str, source: str, where: str) -> HubEndpoint:
    url = raw.strip().rstrip("/")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return HubEndpoint("", SOURCE_UNKNOWN, f"{where} is not an http(s) URL: {raw!r}")
    return HubEndpoint(url, source)


def _from_machine_file(name: str) -> HubEndpoint | None:
    path = endpoints_path()
    if not path.is_file():
        return None
    import tomllib  # 3.11+: imported here so the module imports on older Pythons.

    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        return HubEndpoint("", SOURCE_UNKNOWN, f"cannot read {path}: {exc}")
    if name not in data:
        return None
    value = data[name]
    if not isinstance(value, str):
        return HubEndpoint("", SOURCE_UNKNOWN, f"{path} key {name!r} must be a string")
    return _checked(value, SOURCE_MACHINE, f"{path} key {name!r}")


def configured(name: str = LOCAL_LLM_HUB, saved: str = "") -> HubEndpoint | None:
    """The address a setting, the variable or the machine file gives; ``None`` when none does."""
    if (saved or "").strip():
        return _checked(saved, SOURCE_SAVED, "the saved hub address")
    from_env = os.environ.get(env_var(name), "")
    if from_env.strip():
        return _checked(from_env, SOURCE_ENV, env_var(name))
    return _from_machine_file(name)


def _urllib_fetch(url: str, timeout: float) -> tuple[int, object]:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:  # noqa: S310 -- http(s) checked by the caller
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise exc.reason from exc
        raise
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, None


def why_not_a_hub(base_url: str, fetch: Fetch = _urllib_fetch) -> str:
    """Empty when ``base_url`` answers ``/healthz`` as a hub does, else why not."""
    try:
        status, body = fetch(f"{base_url}/healthz", PROBE_TIMEOUT_S)
    except TimeoutError:
        return f"took the connection but did not answer in {PROBE_TIMEOUT_S:.0f} s"
    except OSError as exc:
        return f"nothing answered ({type(exc).__name__})"
    if status != 200:
        return f"answered HTTP {status} at /healthz, not a local hub"
    if isinstance(body, dict) and body.get("ok") is True and str(body.get("service")) in HUB_SERVICES:
        return ""
    return "answered, but not as a local hub"


def candidates(name: str = LOCAL_LLM_HUB) -> tuple[str, ...]:
    """The addresses detection asks, ``name``'s own default first."""
    first = DEFAULTS.get(name)
    rest = [url for key, url in DEFAULTS.items() if key != name]
    return tuple([first] + rest if first else rest)


class Detector:
    """The hub found among ``urls``, each result cached for :data:`CACHE_SECONDS`."""

    def __init__(
        self, urls: Sequence[str], fetch: Fetch = _urllib_fetch,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.urls = tuple(urls)
        self._fetch = fetch
        self._clock = clock
        self._lock = threading.Lock()
        self._last: tuple[HubEndpoint, float] | None = None

    def cached(self) -> tuple[HubEndpoint | None, bool]:
        """The last result (``None`` before the first probe) and whether it is still fresh. Never blocks."""
        last = self._last
        if last is None:
            return None, False
        return last[0], self._clock() - last[1] < CACHE_SECONDS

    def detect(self) -> HubEndpoint:
        """The fresh cached result, else a probe. Blocking; one probe at a time."""
        with self._lock:
            found, fresh = self.cached()
            if found is not None and fresh:
                return found
            result = self._probe()
            self._last = (result, self._clock())
            return result

    def reset(self) -> None:
        with self._lock:
            self._last = None

    def _probe(self) -> HubEndpoint:
        if os.environ.get(ENV_DETECT, "").strip().lower() == "off":
            return HubEndpoint("", SOURCE_UNKNOWN, f"hub detection is off ({ENV_DETECT}=off)")
        misses = []
        for base_url in self.urls:
            why = why_not_a_hub(base_url, self._fetch)
            if not why:
                return HubEndpoint(base_url, SOURCE_DETECTED)
            misses.append(f"{base_url} {why}")
        return HubEndpoint("", SOURCE_UNKNOWN, f"no hub found on this machine: {'; '.join(misses)}")


_DETECTORS: dict[str, Detector] = {}
_DETECTORS_LOCK = threading.Lock()


def detector(name: str = LOCAL_LLM_HUB) -> Detector:
    """The shared detector for ``name``, so every caller reuses one cache."""
    with _DETECTORS_LOCK:
        if name not in _DETECTORS:
            _DETECTORS[name] = Detector(candidates(name))
        return _DETECTORS[name]


def resolve(
    saved: str = "", *, name: str = LOCAL_LLM_HUB, detect: bool = False,
    detector_fn: Callable[[], HubEndpoint] | None = None,
) -> HubEndpoint:
    """The hub to use for ``name``, following the module's lookup order.

    With ``detect`` and nothing configured, this blocks on a probe when the last
    one is old; a caller that must not block passes ``detector_fn`` returning a
    result it already holds, and a caller with a pooled session builds its own
    :class:`Detector` with ``fetch`` and passes ``detector.detect``.
    """
    found = configured(name, saved)
    if found is not None:
        return found
    if detect or detector_fn is not None:
        return (detector_fn or detector(name).detect)()
    if name in DEFAULTS:
        return HubEndpoint(DEFAULTS[name], SOURCE_DEFAULT)
    return HubEndpoint("", SOURCE_UNKNOWN, f"no address configured for {name!r} and no default")


def speech(
    speech_base_url: str, saved_hub_url: str = "", *, name: str = LOCAL_LLM_HUB, detect: bool = False,
    detector_fn: Callable[[], HubEndpoint] | None = None,
) -> HubEndpoint:
    """Where audio goes: the speech base URL when set, else the hub's ``/v1``."""
    if (speech_base_url or "").strip():
        return _checked(speech_base_url, SOURCE_SAVED, "the saved speech address")
    hub = resolve(saved_hub_url, name=name, detect=detect, detector_fn=detector_fn)
    return replace(hub, url=f"{hub.url}/v1") if hub.url else hub
