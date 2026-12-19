"""Security contract: the HTTP check job refuses a redirect to a cloud metadata address.

Contract: docs/security-ratchet.md ("Safe remote control"); the checks: tests/security/_security_contract.py.
"""

from __future__ import annotations

import pytest

from src.jobs_kinds import http_check_probe
from src.safe_outbound import OutboundRefused, fetch
from tests.security._security_contract import (
    assert_redirect_to_metadata_refused,
    redirecting_server,
)


def test_a_redirect_to_the_metadata_address_is_refused() -> None:
    assert_redirect_to_metadata_refused(lambda url: fetch(url, allow_loopback=True), refused=OutboundRefused)


def test_the_http_check_probe_refuses_a_redirect_to_the_metadata_address(capsys: pytest.CaptureFixture[str]) -> None:
    with redirecting_server("http://169.254.169.254/latest/meta-data/") as url:
        code = http_check_probe.main(["--url", url, "--allow-loopback"])
    out = capsys.readouterr().out
    assert code == 1
    assert "refused (metadata_address)" in out


def test_the_http_check_probe_refuses_a_redirect_to_the_lan(capsys: pytest.CaptureFixture[str]) -> None:
    with redirecting_server("http://192.168.1.1/") as url:
        code = http_check_probe.main(["--url", url, "--allow-loopback"])
    assert code == 1
    assert "refused (private_address)" in capsys.readouterr().out
