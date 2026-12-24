"""Settings > Data structure: the configured databases and the route over them."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing

import pytest

from src.data_structure import parse_databases
from src.runtime_data import app_dir_env_var
from src.webapp_config import load_webapp_config

_GOOD = {"id": "jobs", "label": " Job runs ", "file": "_index.sqlite"}


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv(app_dir_env_var("app-launcher"), str(tmp_path))
    return tmp_path


def test_a_row_resolves_under_the_runtime_folder(data_dir):
    (database,) = parse_databases([_GOOD])
    assert (database.id, database.label, database.path) == ("jobs", "Job runs", data_dir / "_index.sqlite")


@pytest.mark.parametrize("row", [
    "jobs", {}, {**_GOOD, "id": "Not A Slug"}, {**_GOOD, "label": "  "}, {**_GOOD, "label": 3},
    {**_GOOD, "file": "../other/data.db"}, {**_GOOD, "file": "sub/data.db"}, {**_GOOD, "file": "sub\\data.db"},
    {**_GOOD, "file": "C:data.db"}, {**_GOOD, "file": ".."}, {**_GOOD, "file": ""}, {**_GOOD, "file": None},
])
def test_a_row_that_does_not_fit_is_dropped_and_the_rest_load(data_dir, row):
    kept = {"id": "usage", "label": "Usage log", "file": "usage.sqlite3"}
    assert [database.id for database in parse_databases([row, kept])] == ["usage"]


def test_an_id_is_used_once(data_dir):
    assert len(parse_databases([_GOOD, {**_GOOD, "label": "Again"}])) == 1


def test_the_default_config_names_the_launchers_own_databases(tmp_path, data_dir):
    saved = tmp_path / "webapp_config.json"
    for document in (None, "{}", '{"data_structure": []}', '{"data_structure": "usage"}'):
        if document is not None:
            saved.write_text(document, encoding="utf-8")
        rows = load_webapp_config(saved).data_structure
        assert [database.path.name for database in parse_databases(rows)] == [
            "_index.sqlite", "usage.sqlite3", "perf.sqlite3", "coding-flow.sqlite3",
        ]


def test_a_configured_list_replaces_the_default(tmp_path, data_dir):
    saved = tmp_path / "webapp_config.json"
    saved.write_text(json.dumps({"data_structure": [_GOOD]}), encoding="utf-8")
    assert load_webapp_config(saved).data_structure == [_GOOD]


def test_the_route_sends_the_structure_and_no_row(webapp_client, data_dir):
    client, app, _overrides = webapp_client
    with closing(sqlite3.connect(data_dir / "usage.sqlite3")) as conn:
        conn.execute("CREATE TABLE visits (id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE taps (visit_id INTEGER, control TEXT)")
        conn.execute("INSERT INTO taps VALUES (1, 'a-value-from-a-row')")
        conn.commit()
    app.state.webapp_config.data_structure = [
        {"id": "usage", "label": "Usage log", "file": "usage.sqlite3"},
        {"id": "gone", "label": "Gone", "file": "gone.sqlite3"},
    ]
    reply = client.get("/api/schema")
    assert reply.status_code == 200 and reply.headers["cache-control"] == "no-store"
    usage, gone = reply.json()["databases"]
    assert [table["name"] for table in usage["tables"]] == ["taps", "visits"]
    assert [(link["from"], link["to"], link["kind"]) for link in usage["links"]] == [("taps", "visits", "inferred")]
    assert (gone["state"], gone["reason"], gone["tables"]) == ("unknown", "missing", None)
    assert "a-value-from-a-row" not in reply.text and json.dumps(str(data_dir))[1:-1] not in reply.text
    assert not (data_dir / "gone.sqlite3").exists()
