"""The voice connector's Cloudflare Access token check, against a fake team."""

from __future__ import annotations

import pytest

from tests import _access_tokens as fake


@pytest.fixture(scope="module")
def key():
    return fake.new_key()


@pytest.fixture
def source(key):
    return fake.FakeKeySource(fake.key_set(key))


def test_valid_owner_token_passes(key, source):
    verdict = fake.verifier(source).verify(fake.sign(key))
    assert verdict.ok and verdict.email == fake.OWNER


def test_missing_token_is_401(source):
    for token in (None, ""):
        verdict = fake.verifier(source).verify(token)
        assert (verdict.ok, verdict.status, verdict.reason) == (False, 401, "no-token")
    assert source.calls == 0


def test_malformed_token_is_403(source):
    verdict = fake.verifier(source).verify("not-a-jwt")
    assert (verdict.status, verdict.reason) == (403, "malformed")


def test_expired_token_is_403(key, source):
    verdict = fake.verifier(source).verify(fake.sign(key, expires_in=-600))
    assert (verdict.status, verdict.reason) == (403, "expired")


def test_wrong_audience_is_403(key, source):
    verdict = fake.verifier(source).verify(fake.sign(key, audience=["another-app"]))
    assert (verdict.status, verdict.reason) == (403, "wrong-audience")


def test_wrong_issuer_is_403(key, source):
    token = fake.sign(key, issuer="https://other-team.cloudflareaccess.com")
    verdict = fake.verifier(source).verify(token)
    assert (verdict.status, verdict.reason) == (403, "wrong-issuer")


def test_wrong_identity_is_403(key, source):
    verdict = fake.verifier(source).verify(fake.sign(key, email="someone@example.test"))
    assert (verdict.status, verdict.reason) == (403, "not-owner")


def test_owner_identity_is_case_insensitive(key, source):
    assert fake.verifier(source).verify(fake.sign(key, email=fake.OWNER.upper())).ok


def test_token_signed_by_another_key_with_the_same_kid_is_403(source):
    verdict = fake.verifier(source).verify(fake.sign(fake.new_key()))
    assert (verdict.status, verdict.reason) == (403, "bad-signature")


def test_unknown_key_id_refetches_once_then_refuses(key, source):
    check = fake.verifier(source)
    assert check.verify(fake.sign(key)).ok
    assert source.calls == 1
    verdict = check.verify(fake.sign(key, kid="rotated-away"))
    assert (verdict.status, verdict.reason) == (403, "unknown-key")
    # The first fetch was moments ago: no second fetch inside the floor.
    assert source.calls == 1


def test_unknown_key_id_picks_up_a_rotated_key(key):
    now = [0.0]
    source = fake.FakeKeySource(fake.key_set(key))
    check = fake.verifier(source, clock=lambda: now[0])
    assert check.verify(fake.sign(key)).ok
    rotated = fake.new_key()
    source.document = fake.key_set(rotated, kid="key-2")
    now[0] += 60
    assert check.verify(fake.sign(rotated, kid="key-2")).ok
    assert source.calls == 2


def test_known_key_is_served_from_cache(key, source):
    check = fake.verifier(source)
    for _ in range(3):
        assert check.verify(fake.sign(key)).ok
    assert source.calls == 1


def test_key_set_failure_is_its_own_refusal(key):
    def broken():
        raise OSError("network down")

    check = fake.verifier(broken)
    verdict = check.verify(fake.sign(key))
    assert (verdict.status, verdict.reason) == (503, "keys-unavailable")


def test_refusals_carry_distinct_messages(key, source):
    check = fake.verifier(source)
    missing = check.verify(None)
    bad = check.verify(fake.sign(key, email="someone@example.test"))
    assert missing.message != bad.message
