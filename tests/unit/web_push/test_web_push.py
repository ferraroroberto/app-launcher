"""Web push: the encryption a browser can open, the VAPID token, the switches,
quiet hours, once per event, dead subscriptions and the canonical-only rule."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Tuple

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from src import instance_role, web_push
from src.safe_outbound import OutboundRefused
from src.web_push import crypto

# Taken at import, before conftest swaps ``_post`` for a sender that refuses everything.
_REAL_POST = web_push._post

NOON = datetime(2026, 12, 5, 12, 0)
MIDNIGHT = datetime(2026, 12, 5, 0, 30)


def _browser() -> Tuple[ec.EllipticCurvePrivateKey, Dict[str, object]]:
    """A fake browser's key pair and the subscription it would send."""
    private = ec.generate_private_key(ec.SECP256R1())
    raw = private.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    auth = b"0123456789abcdef"
    sub = {"endpoint": "https://push.example.test/send/abc",
           "keys": {"p256dh": crypto.b64url(raw), "auth": crypto.b64url(auth)}}
    return private, sub


def _decrypt(body: bytes, private: ec.EllipticCurvePrivateKey, sub: Dict[str, object]) -> bytes:
    """RFC 8291 from the receiving side, written out independently of the sender."""
    salt, keylen = body[:16], body[20]
    sender_raw, ciphertext = body[21:21 + keylen], body[21 + keylen:]
    ua_raw = crypto.b64url_decode(sub["keys"]["p256dh"])
    auth = crypto.b64url_decode(sub["keys"]["auth"])
    sender = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender_raw)
    shared = private.exchange(ec.ECDH(), sender)

    def hkdf(s: bytes, ikm: bytes, info: bytes, n: int) -> bytes:
        return HKDF(algorithm=hashes.SHA256(), length=n, salt=s, info=info).derive(ikm)

    ikm = hkdf(auth, shared, b"WebPush: info\x00" + ua_raw + sender_raw, 32)
    cek = hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    padded = AESGCM(cek).decrypt(nonce, ciphertext, None)
    assert padded.endswith(b"\x02")
    return padded[:-1]


class _Outbox:
    def __init__(self, status: int = 201) -> None:
        self.status = status
        self.sent: List[Tuple[str, Dict[str, str], bytes]] = []

    def __call__(self, endpoint: str, headers: Dict[str, str], body: bytes) -> int:
        self.sent.append((endpoint, headers, body))
        return self.status


@pytest.fixture
def canonical(monkeypatch):
    monkeypatch.setattr(instance_role, "canonical_instance", lambda: (True, "canonical"))


def test_a_browser_can_open_what_is_sent():
    private, sub = _browser()
    body = crypto.encrypt(b'{"title":"Board"}', sub["keys"]["p256dh"], sub["keys"]["auth"])
    assert _decrypt(body, private, sub) == b'{"title":"Board"}'


def test_the_vapid_token_verifies_against_the_public_key():
    pem, public = crypto.generate_vapid()
    header = crypto.vapid_header("https://push.example.test/send/abc", pem, public, now=1000)
    token, key = header.removeprefix("vapid t=").split(", k=")
    assert key == public
    head, claims, sig = token.split(".")
    assert json.loads(crypto.b64url_decode(claims)) == {
        "aud": "https://push.example.test", "exp": 1000 + crypto.JWT_LIFETIME_SECONDS,
        "sub": crypto.VAPID_SUBJECT,
    }
    raw = crypto.b64url_decode(sig)
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    verifier = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), crypto.b64url_decode(public))
    verifier.verify(der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))


def test_a_new_device_gets_the_default_switches_and_keeps_them_on_resubscribe():
    _, sub = _browser()
    prefs = web_push.subscribe(sub)
    assert prefs["kinds"] == web_push.KIND_DEFAULTS
    assert prefs["quiet"] == web_push.QUIET_DEFAULT
    web_push.update_prefs(sub["endpoint"], {"kinds": {"lane_merged": True}, "quiet": {"on": False}})
    again = web_push.subscribe(sub)
    assert again["kinds"]["lane_merged"] is True and again["quiet"]["on"] is False
    assert len(json.loads(web_push.CONFIG_FILE.read_text())["subscriptions"]) == 1


@pytest.mark.parametrize("bad", [
    {"endpoint": "http://push.example.test/x", "keys": {"p256dh": "AA", "auth": "AA"}},
    {"endpoint": "https://push.example.test/x", "keys": {"p256dh": "AA", "auth": "AA"}},
    "not a subscription",
])
def test_a_malformed_subscription_is_refused(bad):
    with pytest.raises(web_push.SubscriptionError):
        web_push.subscribe(bad)


def test_one_push_per_event_honouring_the_switch(canonical):
    private, sub = _browser()
    web_push.subscribe(sub)
    outbox = _Outbox()
    assert web_push.notify("chief_question", "q1", "Board: the chief asks", "my-app#66: ship?",
                           "/?board=chief", local_now=NOON, transport=outbox) == 1
    assert web_push.notify("chief_question", "q1", "again", "again", local_now=NOON, transport=outbox) == 0
    payload = json.loads(_decrypt(outbox.sent[0][2], private, sub))
    assert payload == {"title": "Board: the chief asks", "body": "my-app#66: ship?",
                       "url": "/?board=chief", "tag": "chief_question:q1", "kind": "chief_question"}
    assert outbox.sent[0][1]["Content-Encoding"] == "aes128gcm"
    # Lane merged is off by default, so nothing goes.
    assert web_push.notify("lane_merged", "r1", "t", "b", local_now=NOON, transport=outbox) == 0
    assert len(outbox.sent) == 1


def test_quiet_hours_hold_until_they_end_unless_the_kind_is_urgent(canonical):
    _, sub = _browser()
    web_push.subscribe(sub)
    outbox = _Outbox()
    assert web_push.notify("job_failed", "j1", "t", "b", local_now=MIDNIGHT, transport=outbox) == 0
    assert outbox.sent == []
    assert web_push.flush_held(local_now=MIDNIGHT, transport=outbox) == 0
    assert web_push.flush_held(local_now=NOON, transport=outbox) == 1
    assert web_push.flush_held(local_now=NOON, transport=outbox) == 0
    web_push.update_prefs(sub["endpoint"], {"urgent": ["job_failed"]})
    assert web_push.notify("job_failed", "j2", "t", "b", local_now=MIDNIGHT, transport=outbox) == 1


@pytest.mark.parametrize("quiet, moment, held", [
    ({"on": True, "start": "23:00", "end": "06:30"}, "23:30", True),
    ({"on": True, "start": "23:00", "end": "06:30"}, "06:30", False),
    ({"on": True, "start": "13:00", "end": "14:00"}, "13:15", True),
    ({"on": False, "start": "23:00", "end": "06:30"}, "23:30", False),
])
def test_in_quiet(quiet, moment, held):
    assert web_push.in_quiet(quiet, datetime.fromisoformat(f"2026-12-05T{moment}")) is held


def test_a_gone_subscription_is_dropped(canonical):
    _, sub = _browser()
    web_push.subscribe(sub)
    assert web_push.notify("chief_question", "q", "t", "b", local_now=NOON, transport=_Outbox(410)) == 0
    assert web_push.device_view(sub["endpoint"]) is None


def test_a_refused_or_failed_send_keeps_the_device(canonical):
    _, sub = _browser()
    web_push.subscribe(sub)
    assert web_push.notify("chief_question", "q1", "t", "b", local_now=NOON, transport=_Outbox(500)) == 0
    # conftest's transport raises, as a network failure would.
    assert web_push.notify("chief_question", "q2", "t", "b", local_now=NOON) == 0
    assert web_push.device_view(sub["endpoint"]) is not None


@pytest.mark.parametrize("endpoint", [
    "https://169.254.169.254/latest/meta-data",
    "https://127.0.0.1:8445/api/token",
    "https://192.168.1.10/push",
])
def test_an_endpoint_naming_this_pc_the_lan_or_metadata_is_refused(endpoint):
    with pytest.raises(OutboundRefused):
        _REAL_POST(endpoint, {}, b"")


def test_a_refused_endpoint_is_a_failed_send_not_a_request(canonical):
    _, sub = _browser()
    sub["endpoint"] = "https://169.254.169.254/latest/meta-data"
    web_push.subscribe(sub)
    assert web_push.notify("chief_question", "q", "t", "b", local_now=NOON, transport=_REAL_POST) == 0
    assert web_push.device_view(sub["endpoint"]) is not None


def test_a_non_canonical_instance_sends_nothing(monkeypatch):
    monkeypatch.setattr(instance_role, "canonical_instance", lambda: (False, "linked-worktree"))
    _, sub = _browser()
    web_push.subscribe(sub)
    outbox = _Outbox()
    assert web_push.notify("chief_question", "q", "t", "b", local_now=NOON, transport=outbox) == 0
    assert outbox.sent == [] and not web_push.STATE_FILE.exists()



def test_every_kind_has_its_own_push_open_usage_id():
    """The page counts a notification open by kind; a kind it does not name
    would be counted without one."""
    source = (Path(__file__).resolve().parents[3] / "app/webapp/static/push/push-open.js").read_text(encoding="utf-8")
    named = dict(re.findall(r"case '(\w+)': usage\.track\('push\.open\.(\w+)'\)", source))
    assert named == {kind: kind for kind in web_push.KIND_DEFAULTS}
