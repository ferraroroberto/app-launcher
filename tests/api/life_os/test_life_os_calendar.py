"""Settings > Life OS > Google Calendar: the three keys the Life OS helper reads,
the connection row's route and the writable-calendar list. Google is faked
throughout: no test reads a real token or reaches the network."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from src.life_os import google_calendar
from src.webapp_config import load_webapp_config

_KEYS = ("life_os_calendar_allow_create", "life_os_calendar_allow_delete", "life_os_calendar_write_ids")


def _off(cfg) -> bool:
    return [getattr(cfg, key) for key in _KEYS] == [False, False, []]


@pytest.mark.parametrize("document", [
    None,  # no file
    "{ not json",
    "[]",
    "{}",
    json.dumps({_KEYS[0]: "true", _KEYS[1]: 1, _KEYS[2]: "primary"}),
    json.dumps({_KEYS[0]: None, _KEYS[1]: "false", _KEYS[2]: {"primary": True}}),
])
def test_a_setting_that_cannot_be_read_is_off(tmp_path, document):
    target = tmp_path / "webapp_config.json"
    if document is not None:
        target.write_text(document, encoding="utf-8")
    assert _off(load_webapp_config(target))


def test_switches_start_off_and_only_real_values_are_saved(webapp_client):
    client, _app, overrides = webapp_client
    body = client.get("/api/config").json()
    assert [body[key] for key in _KEYS] == [False, False, []]

    for bad in ({_KEYS[0]: "true"}, {_KEYS[1]: 1}, {_KEYS[2]: "primary"}, {_KEYS[2]: [7]}):
        assert client.post("/api/config", json=bad).status_code == 400, bad

    saved = {_KEYS[0]: True, _KEYS[1]: True, _KEYS[2]: [" primary ", "team@example.invalid", "primary", ""]}
    assert client.post("/api/config", json=saved).status_code == 200
    # The helper reads the file itself, so the file is what is asserted.
    written = json.loads(overrides["tmp_webapp_cfg_path"].read_text(encoding="utf-8"))
    assert [written[key] for key in _KEYS] == [True, True, ["primary", "team@example.invalid"]]


def _token(path, scopes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"token": "SECRET-VALUE", "scopes": list(scopes)}), encoding="utf-8")


@pytest.mark.parametrize("content, state", [
    (None, "missing"),
    ("not a token", "unknown"),
    # Events alone: the helper would work, but the calendars cannot be listed.
    (json.dumps({"scopes": [google_calendar.SCOPES[0]]}), "missing"),
])
def test_connection_row_reads_the_life_os_token_and_leaks_nothing(
    webapp_client, tmp_path, monkeypatch, content, state,
):
    client, app, _overrides = webapp_client
    monkeypatch.delenv(google_calendar.TOKEN_ENV, raising=False)
    app.state.webapp_config.life_os_dir = str(tmp_path / "skill-repo")
    if content is not None:
        token = tmp_path / "skill-repo" / google_calendar.TOKEN_REL
        token.parent.mkdir(parents=True)
        token.write_text(content, encoding="utf-8")

    resp = client.get("/api/google/connection")
    assert resp.headers["Cache-Control"] == "no-store"
    [row] = resp.json()["connections"]
    assert (row["id"], row["state"]) == ("calendar", state)
    assert row["consent_command"].endswith("--scope calendar.events --scope calendar.readonly")
    assert str(tmp_path) not in resp.text and "google_token.json\"" not in resp.text


class _Calendars:
    """The two Google calls the picker makes, answering from canned pages."""

    def __init__(self, pages):
        self.pages, self.asked = list(pages), []

    def calendarList(self):
        return self

    def list(self, **kwargs):
        self.asked.append(kwargs)
        page = self.pages.pop(0)
        if isinstance(page, Exception):
            raise page
        return SimpleNamespace(execute=lambda: page)


def _list(tmp_path, monkeypatch, service):
    token = tmp_path / "token.json"
    _token(token, google_calendar.SCOPES)
    monkeypatch.setenv(google_calendar.TOKEN_ENV, str(token))
    return google_calendar.writable_calendars(
        "unused",
        credential_loader=lambda data, scopes: SimpleNamespace(valid=True, refresh_token=None),
        request_factory=lambda: None,
        service_builder=lambda api, version, credentials: service,
    )


def test_picker_lists_writable_calendars_with_primary_first_and_unnamed(tmp_path, monkeypatch):
    service = _Calendars([
        {"items": [{"id": "b-id", "summary": "Zoo"}], "nextPageToken": "more"},
        {"items": [{"id": "owner@example.invalid", "summary": "owner@example.invalid", "primary": True},
                   {"id": "a-id", "summary": "ignored", "summaryOverride": "Club"}]},
    ])
    answer = _list(tmp_path, monkeypatch, service)
    assert answer["available"] is True
    assert [(c["id"], c["name"]) for c in answer["calendars"]] == [
        ("primary", "Primary calendar"), ("a-id", "Club"), ("b-id", "Zoo")]
    assert [a["minAccessRole"] for a in service.asked] == ["writer", "writer"]
    assert "owner@example.invalid" not in json.dumps(answer)


def test_an_unreadable_list_is_unavailable_and_says_why(tmp_path, monkeypatch):
    failed = _list(tmp_path, monkeypatch, _Calendars([RuntimeError("quoted response SECRET-VALUE")]))
    assert failed == {"available": False, "reason": "The calendars could not be read from Google.",
                      "calendars": []}
    monkeypatch.setenv(google_calendar.TOKEN_ENV, str(tmp_path / "absent.json"))
    absent = google_calendar.writable_calendars("unused")
    assert (absent["available"], absent["reason"]) == (False, "Google Calendar is not connected yet.")
