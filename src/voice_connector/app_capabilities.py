"""Sibling apps' voice domains: which apps publish a capability manifest,
reading that manifest, and calling one of its capabilities.

The contract is project-scaffolding's ADR "Apps publish a capability manifest
and the voice connector only routes" (docs/voice-connector.md, "App domains").
An app opts in with a ``[capabilities]`` table in its ``.fleet.toml``
(``domain``, ``summary``) and answers ``GET /api/capabilities`` on the card's
``port`` with ``{"contract": 1, "domain": ..., "capabilities": [...]}``.

The connector holds no per-app code and never calls a host a manifest names:
every request goes to ``127.0.0.1`` on the port from ``.fleet.toml``, to a
path under ``/api/``, with the method a capability's kind fixes (a read is a
GET, a write a POST). Every request says ``X-Automation-Source: voice``, so
the app records voice as the actor.

A manifest is bounded: over :data:`MAX_MANIFEST_BYTES` it is refused, past
:data:`MAX_CAPABILITIES` entries it is cut with a warning, and an entry that
breaks the contract is dropped with a log line, never sent.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import jsonschema
import requests

from src.clients._loopback_http import pooled_request
from src.fleet_root import FleetRootError, fleet_root
from src.voice_connector.config import DOMAIN_NAME

logger = logging.getLogger(__name__)

#: The manifest contract version this connector speaks.
CONTRACT = 1
#: Where every app publishes its manifest.
MANIFEST_PATH = "/api/capabilities"
#: Every capability path sits under this prefix.
PATH_PREFIX = "/api/"
#: The header every call carries, and its value.
ACTOR_HEADER = "X-Automation-Source"
ACTOR = "voice"

ID_RE = re.compile(r"^[a-z0-9_.-]{1,64}$")
#: One spoken line, for a domain summary and a capability description alike.
DESCRIPTION_MAX = 200
#: The most capabilities one app may publish; past it the list is cut.
MAX_CAPABILITIES = 200
#: A manifest larger than this is refused outright.
MAX_MANIFEST_BYTES = 256 * 1024
#: How long a fetched manifest is reused before the app is asked again.
CACHE_S = 60.0
#: A manifest read or a read capability is quick or the app is wedged.
READ_TIMEOUT_S = 10.0
#: A write may wait on a device; still bounded so the voice model is answered.
WRITE_TIMEOUT_S = 30.0

_METHOD_OF_KIND = {"read": "GET", "write": "POST"}


class AppUnreachable(Exception):
    """Nothing answered on the app's port, or it answered unreadably."""


class AppError(Exception):
    """The app answered with an error status."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"app answered {status}: {detail}")
        self.status = status
        self.detail = detail


class AppOutcomeUnknown(Exception):
    """A write went out and no answer came back: it may have happened."""


@dataclass(frozen=True)
class Domain:
    """One app's opt-in, read from its ``.fleet.toml``."""

    name: str
    summary: str
    port: int
    repo: str


@dataclass(frozen=True)
class Capability:
    id: str
    kind: str
    description: str
    method: str
    path: str
    args: Dict[str, Any]


@dataclass(frozen=True)
class Manifest:
    capabilities: Tuple[Capability, ...]
    # Entries dropped for breaking the contract, and whether the list was cut.
    dropped: int = 0
    truncated: bool = False
    published: int = 0


# ------------------------------------------------------------------ discovery

def _port(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip().lstrip(":")
        value = int(value) if value.isdigit() else None
    return value if isinstance(value, int) and 1 <= value <= 65535 else None


def domain_of(card: Mapping[str, Any], repo: str) -> Optional[Domain]:
    """The domain a ``.fleet.toml`` card declares, or ``None`` when it
    declares none or declares one that breaks the contract (logged)."""
    table = card.get("capabilities")
    if not isinstance(table, dict):
        return None
    name = str(table.get("domain") or "")
    summary = " ".join(str(table.get("summary") or "").split())
    port = _port(card.get("port"))
    if not DOMAIN_NAME.match(name) or not summary or len(summary) > DESCRIPTION_MAX or port is None:
        logger.warning(f"⚠️ voice connector: {repo}'s [capabilities] is incomplete or invalid; skipped")
        return None
    return Domain(name=name, summary=summary, port=port, repo=repo)


def discover(root: Path) -> List[Domain]:
    """Every app under ``root`` that opts in, one per domain name, sorted.
    A worktree (``<repo>-wt-*``) is a copy of its repo, never an app."""
    found: Dict[str, Domain] = {}
    try:
        folders = sorted(p for p in root.iterdir() if p.is_dir() and "-wt-" not in p.name)
    except OSError as exc:
        logger.warning(f"⚠️ voice connector: could not list the fleet folder: {exc}")
        return []
    for folder in folders:
        card_path = folder / ".fleet.toml"
        if not card_path.is_file():
            continue
        try:
            card = tomllib.loads(card_path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            logger.warning(f"⚠️ voice connector: could not read {folder.name}'s .fleet.toml: {exc}")
            continue
        domain = domain_of(card, folder.name)
        if domain is None:
            continue
        if domain.name in found:
            logger.warning(f"⚠️ voice connector: domain {domain.name} is declared by {found[domain.name].repo} "
                           f"and {domain.repo}; {domain.repo} is skipped")
            continue
        found[domain.name] = domain
    return [found[name] for name in sorted(found)]


def discover_fleet() -> List[Domain]:
    """:func:`discover` over the fleet folder; none when it cannot be resolved."""
    try:
        root = fleet_root()
    except FleetRootError as exc:
        logger.warning(f"⚠️ voice connector: no app domains, the fleet folder is unknown: {exc}")
        return []
    return discover(root)


# ------------------------------------------------------------------- manifest

def _entry_problem(raw: Any) -> Optional[str]:
    """Why one manifest entry breaks the contract; ``None`` when it does not."""
    if not isinstance(raw, dict):
        return "not an object"
    if not isinstance(raw.get("id"), str) or not ID_RE.match(raw["id"]):
        return "bad id"
    kind = raw.get("kind")
    if kind not in _METHOD_OF_KIND:
        return "kind is not read or write"
    if raw.get("method") != _METHOD_OF_KIND[kind]:
        return f"a {kind} must be {_METHOD_OF_KIND[kind]}"
    path = raw.get("path")
    if not isinstance(path, str) or not path.startswith(PATH_PREFIX) or ".." in path or "?" in path or "#" in path:
        return f"path must sit under {PATH_PREFIX}"
    description = raw.get("description")
    if not isinstance(description, str) or not description.strip() or len(description) > DESCRIPTION_MAX \
            or "\n" in description:
        return f"description must be one line of 1 to {DESCRIPTION_MAX} characters"
    args = raw.get("args", {"type": "object"})
    if not isinstance(args, dict) or args.get("type") != "object":
        return "args must be a JSON Schema object"
    try:
        jsonschema.Draft202012Validator.check_schema(args)
    except jsonschema.SchemaError:
        return "args is not a valid JSON Schema"
    return None


def parse_manifest(body: Any, domain: str) -> Manifest:
    """The capabilities in an app's answer. A body that is not this
    contract's manifest for ``domain`` raises :class:`AppError`; a bad entry
    is dropped and logged; past :data:`MAX_CAPABILITIES` the list is cut."""
    if not isinstance(body, dict) or body.get("contract") != CONTRACT:
        raise AppError(200, f"the manifest is not contract {CONTRACT}")
    if body.get("domain") != domain:
        raise AppError(200, f"the manifest names domain {body.get('domain')!r}, not {domain!r}")
    entries = body.get("capabilities")
    if not isinstance(entries, list):
        raise AppError(200, "the manifest has no capability list")
    kept: List[Capability] = []
    seen = set()
    dropped = 0
    for raw in entries:
        problem = _entry_problem(raw)
        if problem is None and raw["id"] in seen:
            problem = "duplicate id"
        if problem is not None:
            dropped += 1
            ident = raw.get("id") if isinstance(raw, dict) else None
            logger.warning(f"⚠️ voice connector: {domain} capability {ident!r} dropped: {problem}")
            continue
        seen.add(raw["id"])
        kept.append(Capability(id=raw["id"], kind=raw["kind"], description=raw["description"].strip(),
                               method=raw["method"], path=raw["path"],
                               args=dict(raw.get("args", {"type": "object"}))))
    truncated = len(kept) > MAX_CAPABILITIES
    if truncated:
        logger.warning(f"⚠️ voice connector: {domain} publishes {len(kept)} capabilities; "
                       f"only the first {MAX_CAPABILITIES} are used")
    return Manifest(capabilities=tuple(kept[:MAX_CAPABILITIES]), dropped=dropped, truncated=truncated,
                    published=len(entries))


# --------------------------------------------------------------------- client

def _detail(resp: requests.Response) -> str:
    try:
        body = resp.json()
        return str(body.get("detail") or "") if isinstance(body, dict) else ""
    except ValueError:
        return ""


class AppClient:
    """Calls to one app on ``127.0.0.1:<port>``. The app may serve HTTPS
    (a remote-access certificate) or plain HTTP; the first call finds out
    and the answer is kept. A fixed ``base_url`` (tests) skips that."""

    def __init__(self, port: int, *, base_url: Optional[str] = None) -> None:
        self._port = port
        self._base = base_url
        self._lock = threading.Lock()

    def _request(self, method: str, path: str, *, timeout: float, **kwargs: Any) -> requests.Response:
        headers = {ACTOR_HEADER: ACTOR, "Accept": "application/json"}
        with self._lock:
            base = self._base
        if base is not None:
            # security-exempt: loopback to a sibling app whose certificate names the tailnet host
            return pooled_request(method, base + path, timeout=timeout, verify=False, headers=headers, **kwargs)
        https = f"https://127.0.0.1:{self._port}"
        try:
            # security-exempt: loopback to a sibling app whose certificate names the tailnet host
            resp = pooled_request(method, https + path, timeout=timeout, verify=False, headers=headers, **kwargs)
            chosen = https
        except requests.exceptions.SSLError:
            # The app speaks plain HTTP: the TLS handshake failed before any request was sent.
            chosen = f"http://127.0.0.1:{self._port}"
            # security-exempt: loopback to a sibling app that serves plain HTTP
            resp = pooled_request(method, chosen + path, timeout=timeout, verify=False, headers=headers, **kwargs)
        with self._lock:
            self._base = chosen
        return resp

    def manifest(self) -> Any:
        try:
            resp = self._request("GET", MANIFEST_PATH, timeout=READ_TIMEOUT_S)
        except requests.RequestException as exc:
            raise AppUnreachable(exc.__class__.__name__) from exc
        if resp.status_code >= 400:
            raise AppError(resp.status_code, _detail(resp) or f"HTTP {resp.status_code}")
        if len(resp.content) > MAX_MANIFEST_BYTES:
            raise AppError(resp.status_code, f"the manifest is larger than {MAX_MANIFEST_BYTES // 1024} KB")
        try:
            return resp.json()
        except ValueError as exc:
            raise AppError(resp.status_code, "the manifest is not JSON") from exc

    def call(self, method: str, path: str, args: Mapping[str, Any]) -> Dict[str, Any]:
        """One capability call; ``args`` go in the query of a GET and as the
        JSON body of a POST. Only a GET or POST under :data:`PATH_PREFIX`."""
        if method not in ("GET", "POST") or not path.startswith(PATH_PREFIX):
            raise ValueError(f"the voice connector may not {method} {path}")
        try:
            if method == "GET":
                resp = self._request("GET", path, timeout=READ_TIMEOUT_S, params=dict(args))
            else:
                resp = self._request("POST", path, timeout=WRITE_TIMEOUT_S, json=dict(args))
        except (requests.ConnectTimeout, requests.exceptions.SSLError) as exc:
            raise AppUnreachable(exc.__class__.__name__) from exc
        except requests.ConnectionError as exc:
            if method == "GET" or "NewConnectionError" in str(exc) or "refused" in str(exc).lower():
                raise AppUnreachable(exc.__class__.__name__) from exc
            raise AppOutcomeUnknown(exc.__class__.__name__) from exc
        except requests.RequestException as exc:
            if method == "GET":
                raise AppUnreachable(exc.__class__.__name__) from exc
            raise AppOutcomeUnknown(exc.__class__.__name__) from exc
        if resp.status_code >= 400:
            raise AppError(resp.status_code, _detail(resp) or f"HTTP {resp.status_code}")
        try:
            body = resp.json()
        except ValueError:
            body = {}
        return body if isinstance(body, dict) else {"result": body}


# --------------------------------------------------------------------- source

#: ``fetch() -> raw manifest body``; the real one is :meth:`AppClient.manifest`.
ManifestFetch = Callable[[], Any]
#: ``call(method, path, args) -> body``; the real one is :meth:`AppClient.call`.
CapabilityCall = Callable[[str, str, Mapping[str, Any]], Dict[str, Any]]


@dataclass
class DomainSource:
    """One switched-on domain: its opt-in, how to reach its app, and its
    manifest, reused for :data:`CACHE_S` seconds."""

    domain: Domain
    fetch: ManifestFetch
    call: CapabilityCall
    clock: Callable[[], float] = time.monotonic
    # Told once per fetch that cut or dropped entries, for the call log.
    on_problem: Optional[Callable[[str, str], None]] = None
    _cached: Optional[Tuple[float, Manifest]] = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    @classmethod
    def for_domain(cls, domain: Domain, **kwargs: Any) -> "DomainSource":
        client = AppClient(domain.port)
        return cls(domain=domain, fetch=client.manifest, call=client.call, **kwargs)

    def manifest(self) -> Manifest:
        now = self.clock()
        with self._lock:
            if self._cached is not None and now - self._cached[0] < CACHE_S:
                return self._cached[1]
        manifest = parse_manifest(self.fetch(), self.domain.name)
        with self._lock:
            self._cached = (now, manifest)
        if self.on_problem is not None:
            if manifest.truncated:
                self.on_problem("manifest-truncated", f"{manifest.published} published, "
                                                      f"{MAX_CAPABILITIES} kept")
            if manifest.dropped:
                self.on_problem("manifest-dropped", f"{manifest.dropped} entries broke the contract")
        return manifest
