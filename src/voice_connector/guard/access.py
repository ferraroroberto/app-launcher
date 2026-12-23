"""Proof that a request came through Cloudflare Access as the owner.

cloudflared dials loopback, so every public request reaches the connector from
``127.0.0.1``: the address proves nothing. What counts is the signed token
Access adds in ``Cf-Access-Jwt-Assertion``, checked here for signature (against
the team's published keys), issuer, audience, expiry and the owner's identity.
"""

from __future__ import annotations

import http.client
import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, Optional

import jwt

from src.safe_outbound import OutboundRefused, fetch
from src.voice_connector.standing.config import VoiceConnectorConfig

logger = logging.getLogger(__name__)

HEADER = "cf-access-jwt-assertion"

# An unknown key id triggers a refetch, but not more often than this: Access
# rotates keys rarely, and a flood of forged key ids must not become a flood
# of requests to Cloudflare.
MIN_REFETCH_SECONDS = 30.0

# Allowed clock difference between this PC and Cloudflare when reading exp/nbf/iat.
LEEWAY_SECONDS = 30


@dataclass(frozen=True)
class Verdict:
    """The token check's answer. ``status`` is the HTTP code to refuse with."""

    ok: bool
    status: int
    reason: str
    message: str
    email: str = ""


def _refuse(status: int, reason: str, message: str) -> Verdict:
    return Verdict(ok=False, status=status, reason=reason, message=message)


class KeySetUnavailable(Exception):
    """The team's published keys could not be read."""


KeyFetcher = Callable[[], dict]


class AccessVerifier:
    """Checks Access tokens against one team, audience and owner."""

    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        owner_email: str,
        fetch_keys: KeyFetcher,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._issuer = issuer
        self._audience = audience
        self._owner = owner_email.strip().lower()
        self._fetch_keys = fetch_keys
        self._clock = clock
        self._keys: Dict[str, jwt.PyJWK] = {}
        self._fetched_at: Optional[float] = None
        self._lock = threading.Lock()

    @classmethod
    def for_config(cls, cfg: VoiceConnectorConfig) -> "AccessVerifier":
        return cls(
            issuer=cfg.issuer,
            audience=cfg.audience,
            owner_email=cfg.owner_email,
            fetch_keys=lambda: fetch_key_set(cfg.certs_url),
        )

    def _refresh(self) -> None:
        document = self._fetch_keys()
        keys: Dict[str, jwt.PyJWK] = {}
        for entry in document.get("keys", []) if isinstance(document, dict) else []:
            try:
                key = jwt.PyJWK.from_dict(entry)
            except (jwt.PyJWTError, KeyError, TypeError, ValueError) as exc:
                logger.warning(f"⚠️ voice connector: skipped an unusable Access key: {exc}")
                continue
            if key.key_id:
                keys[key.key_id] = key
        self._keys = keys
        self._fetched_at = self._clock()
        logger.info(f"ℹ️ voice connector: loaded {len(keys)} Access signing key(s)")

    def _key(self, kid: str) -> Optional[jwt.PyJWK]:
        with self._lock:
            if kid in self._keys:
                return self._keys[kid]
            due = (
                self._fetched_at is None
                or self._clock() - self._fetched_at >= MIN_REFETCH_SECONDS
            )
            if due:
                self._refresh()
            return self._keys.get(kid)

    def verify(self, token: Optional[str]) -> Verdict:
        """Check one request's token. Blocking: it may fetch the key set."""
        if not token:
            return _refuse(401, "no-token", "No Cloudflare Access token on the request.")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            return _refuse(403, "malformed", "The Cloudflare Access token is malformed.")
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            return _refuse(403, "malformed", "The Cloudflare Access token names no key.")
        try:
            key = self._key(kid)
        except Exception as exc:  # noqa: BLE001 -- any fetch failure is "keys unknown"
            logger.warning(f"⚠️ voice connector: Access key set unavailable: {exc}")
            return _refuse(503, "keys-unavailable", "The Cloudflare Access keys could not be read.")
        if key is None:
            return _refuse(403, "unknown-key", "The Cloudflare Access token's key is not the team's.")
        try:
            claims = jwt.decode(
                token,
                key=key,
                algorithms=["RS256"],
                audience=self._audience,
                issuer=self._issuer,
                leeway=LEEWAY_SECONDS,
                options={"require": ["exp", "iat", "iss", "aud"]},
            )
        except jwt.ExpiredSignatureError:
            return _refuse(403, "expired", "The Cloudflare Access token has expired.")
        except jwt.InvalidAudienceError:
            return _refuse(403, "wrong-audience", "The Cloudflare Access token is for another application.")
        except jwt.InvalidIssuerError:
            return _refuse(403, "wrong-issuer", "The Cloudflare Access token is from another team.")
        except jwt.InvalidSignatureError:
            return _refuse(403, "bad-signature", "The Cloudflare Access token's signature does not verify.")
        except jwt.PyJWTError:
            return _refuse(403, "invalid", "The Cloudflare Access token is not valid.")
        email = str(claims.get("email") or "").strip().lower()
        if not email or email != self._owner:
            return _refuse(403, "not-owner", "The Cloudflare Access token is not the owner's.")
        return Verdict(ok=True, status=200, reason="ok", message="", email=email)


# Bound on one key-set fetch: the published keys are a few hundred bytes.
FETCH_TIMEOUT_S = 10


def fetch_key_set(url: str) -> dict:
    """The team's published signing keys.

    The host is the owner's configured team domain, but it is still a setting,
    so the fetch goes through ``safe_outbound``: a value that names this PC or
    the LAN, or a redirect to one, is refused rather than trusted as a key source.
    """
    try:
        response = fetch(url, timeout=FETCH_TIMEOUT_S)
    except OutboundRefused as exc:
        raise KeySetUnavailable(f"{url} refused ({exc.reason})") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise KeySetUnavailable(f"{url} unreachable: {type(exc).__name__}") from exc
    if response.status != 200:
        raise KeySetUnavailable(f"{url} answered {response.status}")
    try:
        return json.loads(response.body)
    except ValueError as exc:
        raise KeySetUnavailable(f"{url} did not return JSON") from exc
