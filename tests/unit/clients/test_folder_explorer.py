"""The folder-explorer status read (`src.clients.folder_explorer`): its four states,
with folder-explorer faked. Fake mail only: no test body carries a message."""

from __future__ import annotations

import pytest

from src import hub_endpoint
from src.clients import folder_explorer as fe


@pytest.fixture(autouse=True)
def _no_machine_address(monkeypatch, tmp_path):
    monkeypatch.delenv(hub_endpoint.env_var(fe.ENDPOINT_NAME), raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(hub_endpoint, "endpoints_path", lambda: tmp_path / "endpoints.toml")


def _answers(monkeypatch, body=None, raises=None):
    asked = []

    def fake(method, url, **kwargs):
        asked.append((method, url))
        if raises is not None:
            raise raises
        return body

    monkeypatch.setattr(fe._loopback_http, "request", fake)
    return asked


def _search_status(emails_state="ok", reason=None):
    return {
        "schema_version": 1, "state": "ok", "reason": None,
        "folders": {"state": "ok", "reason": None},
        "emails": {"state": emails_state, "reason": reason, "count": 3, "run": "ok"},
    }


def test_off_answers_without_asking_folder_explorer(monkeypatch):
    asked = _answers(monkeypatch, _search_status())
    got = fe.status(False)
    assert (got["enabled"], got["state"], got["reason"]) == (False, fe.OFF, "")
    assert asked == []


def test_an_ok_email_part_is_available(monkeypatch):
    asked = _answers(monkeypatch, _search_status())
    got = fe.status(True)
    assert (got["enabled"], got["state"], got["reason"]) == (True, fe.AVAILABLE, "")
    assert got["base_url"] == fe.DEFAULT_URL
    assert asked == [("GET", fe.DEFAULT_URL + fe.STATUS_PATH)]


def test_the_default_address_is_https_because_folder_explorer_serves_nothing_else():
    assert fe.DEFAULT_URL.startswith("https://")
    assert fe.base_url() == fe.DEFAULT_URL


@pytest.mark.parametrize("part_state", ["not-configured", "indexing", "error"])
def test_an_email_part_that_cannot_search_is_not_set_up_with_its_reason(monkeypatch, part_state):
    _answers(monkeypatch, _search_status(part_state, "no email folders are set"))
    got = fe.status(True)
    assert (got["state"], got["reason"]) == (fe.NOT_SET_UP, "no email folders are set")


def test_a_not_set_up_part_with_no_reason_still_says_why(monkeypatch):
    _answers(monkeypatch, _search_status("not-configured"))
    assert fe.status(True)["reason"]


def test_nothing_answering_is_unreachable_not_available(monkeypatch):
    _answers(monkeypatch, raises=fe.FolderExplorerError("refused", status=503))
    got = fe.status(True)
    assert got["state"] == fe.UNREACHABLE
    assert got["enabled"] is True
    assert "Is folder-explorer running?" in got["reason"]


@pytest.mark.parametrize("body", [{}, [], "ok", None, {"emails": "ok"}, {"emails": {}}, {"folders": {"state": "ok"}}])
def test_an_answer_that_is_not_folder_explorers_is_unreachable(monkeypatch, body):
    _answers(monkeypatch, body)
    assert fe.status(True)["state"] == fe.UNREACHABLE


def test_an_address_from_the_environment_is_the_one_asked(monkeypatch):
    monkeypatch.setenv(hub_endpoint.env_var(fe.ENDPOINT_NAME), "http://192.168.1.9:9999/")
    asked = _answers(monkeypatch, _search_status())
    got = fe.status(True)
    assert asked == [("GET", "http://192.168.1.9:9999" + fe.STATUS_PATH)]
    assert got["base_url"] == "http://192.168.1.9:9999"


def test_an_unusable_address_is_reported_and_nothing_is_asked(monkeypatch):
    monkeypatch.setenv(hub_endpoint.env_var(fe.ENDPOINT_NAME), "not a url")
    asked = _answers(monkeypatch, _search_status())
    got = fe.status(True)
    assert got["state"] == fe.UNREACHABLE and got["reason"]
    assert asked == []
    assert fe.status(False)["state"] == fe.OFF
