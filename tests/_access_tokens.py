"""A fake Cloudflare Access team for the voice connector tests: a locally made
RSA key, its published key set, and tokens signed with it. Nothing here calls
Cloudflare."""

from __future__ import annotations

import json
import time
from typing import Any, Dict, Optional

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from src.voice_connector.guard.access import AccessVerifier

TEAM_DOMAIN = "example-team.cloudflareaccess.com"
ISSUER = f"https://{TEAM_DOMAIN}"
AUDIENCE = "fake-audience-tag"
OWNER = "owner@example.test"
KID = "fake-key-1"


def new_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def key_set(private_key: rsa.RSAPrivateKey, kid: str = KID) -> Dict[str, Any]:
    public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    public.update({"kid": kid, "alg": "RS256", "use": "sig"})
    return {"keys": [public]}


def sign(
    private_key: rsa.RSAPrivateKey,
    *,
    kid: str = KID,
    email: str = OWNER,
    audience: Any = None,
    issuer: str = ISSUER,
    expires_in: int = 300,
    extra: Optional[Dict[str, Any]] = None,
) -> str:
    now = int(time.time())
    claims = {
        "aud": [AUDIENCE] if audience is None else audience,
        "iss": issuer,
        "email": email,
        "iat": now - 5,
        "exp": now + expires_in,
        "sub": "fake-subject",
        "type": "app",
    }
    claims.update(extra or {})
    return jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": kid})


class FakeKeySource:
    """A key-set fetcher that counts its calls."""

    def __init__(self, document: Dict[str, Any]) -> None:
        self.document = document
        self.calls = 0

    def __call__(self) -> Dict[str, Any]:
        self.calls += 1
        return self.document


def verifier(source: FakeKeySource, clock=time.monotonic) -> AccessVerifier:
    return AccessVerifier(
        issuer=ISSUER, audience=AUDIENCE, owner_email=OWNER, fetch_keys=source, clock=clock
    )
