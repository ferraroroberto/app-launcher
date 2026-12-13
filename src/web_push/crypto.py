"""Web push's two pieces of cryptography, on the ``cryptography`` package alone.

* **VAPID** (RFC 8292): one P-256 key pair per install. Its public half is the
  ``applicationServerKey`` a browser subscribes with; its private half signs a
  short-lived ES256 JWT that the push service checks on every send.
* **Message encryption** (RFC 8291, ``aes128gcm`` from RFC 8188): the body is
  encrypted to the subscription's own ``p256dh`` key and ``auth`` secret, so the
  push service relays bytes it cannot read.

Written here rather than pulled in as ``pywebpush``, which would add three
packages for about a hundred lines over a library the app already ships.
"""

from __future__ import annotations

import base64
import json
import os
import struct
import time
from typing import Tuple
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

#: How long one signed VAPID token is good for; RFC 8292 caps it at 24 hours.
JWT_LIFETIME_SECONDS = 12 * 3600
#: The record size the header declares; one notification fits in one record.
RECORD_SIZE = 4096
#: RFC 8292 asks for a contact; a generic one, since it reaches the push service.
VAPID_SUBJECT = "mailto:web-push@app-launcher.invalid"


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _raw_public(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def generate_vapid() -> Tuple[str, str]:
    """A new key pair as ``(private_pem, public_b64url)``."""
    # security-exempt: VAPID (RFC 8292) mandates P-256; browsers' push services accept no other curve
    private = ec.generate_private_key(ec.SECP256R1())
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    return pem, b64url(_raw_public(private.public_key()))


def load_private(pem: str) -> ec.EllipticCurvePrivateKey:
    key = serialization.load_pem_private_key(pem.encode("ascii"), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise ValueError("the VAPID key is not an EC key")
    return key


def vapid_header(endpoint: str, private_pem: str, public_b64: str, *, now: float | None = None) -> str:
    """The ``Authorization`` header value for one send to ``endpoint``."""
    parts = urlsplit(endpoint)
    claims = {
        "aud": f"{parts.scheme}://{parts.netloc}",
        "exp": int((now if now is not None else time.time()) + JWT_LIFETIME_SECONDS),
        "sub": VAPID_SUBJECT,
    }
    head = b64url(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    body = b64url(json.dumps(claims, separators=(",", ":")).encode())
    signing_input = f"{head}.{body}".encode("ascii")
    der = load_private(private_pem).sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    signature = b64url(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    return f"vapid t={head}.{body}.{signature}, k={public_b64}"


def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(ikm)


def encrypt(plaintext: bytes, p256dh_b64: str, auth_b64: str) -> bytes:
    """``plaintext`` as one ``aes128gcm`` body for the subscription's keys."""
    ua_public_raw = b64url_decode(p256dh_b64)
    auth_secret = b64url_decode(auth_b64)
    ua_public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public_raw)
    # security-exempt: Web Push encryption (RFC 8291) mandates a P-256 ECDH key
    sender = ec.generate_private_key(ec.SECP256R1())
    sender_raw = _raw_public(sender.public_key())
    shared = sender.exchange(ec.ECDH(), ua_public)
    ikm = _hkdf(auth_secret, shared, b"WebPush: info\x00" + ua_public_raw + sender_raw, 32)
    salt = os.urandom(16)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    # 0x02 marks the last (here the only) record.
    ciphertext = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)
    header = salt + struct.pack("!IB", RECORD_SIZE, len(sender_raw)) + sender_raw
    return header + ciphertext
