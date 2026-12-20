"""GET /api/documents and /api/documents/{id}: the allowlist and its gate.

Every name, title and file here is invented.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from src import documents
from src.middleware.routes import terminal_guard_level
from tests._pc_trust import treat_testclient_as_pc

PROJECT_ROOT = Path(__file__).resolve().parents[3]
_STATIC = PROJECT_ROOT / "app" / "webapp" / "static"
_OPENER_RE = re.compile(r"""data-open-document=["']([a-z0-9-]+)["']""")


@pytest.fixture
def docs_env(webapp_client, tmp_path):
    client, app, _ = webapp_client
    fleet = tmp_path / "fleet"
    (fleet / "alpha" / "docs").mkdir(parents=True)
    (fleet / "alpha" / "docs" / "guide.md").write_text(
        "# Guide\n\n```mermaid\ngraph TD\n  A --> B\n```\n", encoding="utf-8"
    )
    (fleet / "secret.md").write_text("not on the list", encoding="utf-8")
    cfg = app.state.webapp_config
    cfg.projects_dir = str(fleet)
    cfg.documents = [
        {"id": "guide", "title": "Guide", "repo": "alpha", "path": "docs/guide.md"},
        {"id": "gone", "title": "Gone", "repo": "alpha", "path": "docs/gone.md"},
        {"id": "escape", "title": "Escape", "repo": "alpha", "path": "../secret.md"},
        {"id": "worktree", "title": "Tree", "repo": "alpha-wt-9", "path": "docs/guide.md"},
    ]
    return client, cfg, fleet


@pytest.fixture
def docs_client(docs_env, monkeypatch):
    """The same, with the test client treated as the PC itself so the terminal
    gate steps aside and the endpoint logic is exercised; the gate has its own
    tests below."""

    treat_testclient_as_pc(monkeypatch)
    return docs_env


def test_the_list_carries_only_valid_rows_and_no_text(docs_client):
    client, _, _ = docs_client
    body = client.get("/api/documents").json()
    rows = body["documents"]
    assert [d["id"] for d in rows] == ["guide", "gone"]
    assert rows[0]["updated"] and rows[1]["updated"] is None
    assert "content" not in rows[0]


def test_an_empty_config_lists_nothing_though_the_built_ins_still_open(docs_client):
    client, cfg, _ = docs_client
    cfg.documents = []
    assert client.get("/api/documents").json() == {"documents": []}


def test_a_listed_document_is_served(docs_client):
    client, _, _ = docs_client
    resp = client.get("/api/documents/guide")
    assert resp.status_code == 200, resp.text
    assert "```mermaid" in resp.json()["content"]
    assert resp.json()["links"] == {}


@pytest.mark.parametrize(
    "doc_id",
    ["secret", "..%2Fsecret", "alpha%2Fdocs%2Fguide.md", "escape", "worktree"],
)
def test_an_id_off_the_list_or_dropped_by_validation_is_refused(docs_client, doc_id):
    client, _, _ = docs_client
    assert client.get(f"/api/documents/{doc_id}").status_code == 404


def test_a_path_in_the_url_reaches_no_file(docs_client):
    client, _, _ = docs_client
    assert client.get("/api/documents/docs/guide.md").status_code == 404
    assert client.get("/api/documents/../../secret.md").status_code == 404


def test_a_missing_file_is_not_found_with_its_own_wording(docs_client):
    client, _, _ = docs_client
    resp = client.get("/api/documents/gone")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "file not found"


def test_an_unlisted_id_names_the_cause_and_says_a_retry_cannot_help(docs_client):
    client, _, _ = docs_client
    resp = client.get("/api/documents/nothing")
    assert resp.status_code == 404
    assert resp.json() == {"detail": "This PC's settings don't list this document.", "kind": "unlisted"}
    # A missing file is a different condition: it carries no `kind`, so Retry stays.
    assert "kind" not in client.get("/api/documents/gone").json()


def test_an_oversize_file_is_413_not_truncated(docs_client):
    client, cfg, fleet = docs_client
    (fleet / "alpha" / "docs" / "big.md").write_bytes(b"x" * (512 * 1024 + 1))
    cfg.documents = [{"id": "big", "title": "Big", "repo": "alpha", "path": "docs/big.md"}]
    resp = client.get("/api/documents/big")
    assert resp.status_code == 413
    assert "limit" in resp.json()["detail"]


def test_the_text_is_passkey_gated_and_the_list_is_not():
    assert terminal_guard_level("/api/documents/guide") == "passkey"
    assert terminal_guard_level("/api/documents") is None


def test_off_the_tailnet_the_text_is_refused_and_the_list_is_not(docs_env):
    client, _, _ = docs_env
    assert client.get("/api/documents/guide").status_code == 403
    assert client.get("/api/documents").status_code == 200


def test_over_the_public_tunnel_the_text_is_refused(docs_env):
    client, _, _ = docs_env
    resp = client.get("/api/documents/guide", headers={"CF-Connecting-IP": "203.0.113.9"})
    assert resp.status_code == 403


def test_the_sample_config_serves_the_chief_prompt_and_links_its_notes(docs_client):
    client, cfg, fleet = docs_client
    cfg.documents = json.loads(
        (PROJECT_ROOT / "config" / "webapp_config.sample.json").read_text(encoding="utf-8")
    )["documents"]
    folder = fleet / "fleet-config" / ".claude" / "skills" / "chief"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "[notes](job-failed.md) [out](../other/SKILL.md)\n", encoding="utf-8"
    )
    resp = client.get("/api/documents/chief-prompt")
    assert resp.status_code == 200, resp.text
    assert resp.json()["links"] == {"job-failed.md": "chief-job-failed"}


def test_the_sample_config_lists_the_grok_bot_directive(docs_client):
    client, cfg, fleet = docs_client
    sample = json.loads((PROJECT_ROOT / "config" / "webapp_config.sample.json").read_text(encoding="utf-8"))
    (fleet / "fleet-config" / "docs").mkdir(parents=True)
    raw = "# Directive\r\n\r\nBody \u2014 exact bytes.\r\n"
    (fleet / "fleet-config" / "docs" / "grok-bot-skill-pack.md").write_bytes(raw.encode("utf-8"))
    cfg.documents = sample["documents"]
    ids = [d["id"] for d in client.get("/api/documents").json()["documents"]]
    assert "grok-bot-skill-pack" in ids
    resp = client.get("/api/documents/grok-bot-skill-pack")
    assert resp.status_code == 200, resp.text
    assert resp.json()["content"] == raw


def _ids_a_button_opens() -> set[str]:
    found: set[str] = set()
    for path in _STATIC.rglob("*"):
        if path.suffix in (".html", ".js") and "vendor" not in path.parts:
            found.update(_OPENER_RE.findall(path.read_text(encoding="utf-8")))
    return found


def test_every_button_that_opens_a_document_resolves_with_an_empty_config(docs_client):
    """A config written before a button existed must still serve it."""
    client, cfg, fleet = docs_client
    ids = _ids_a_button_opens()
    assert {"chief-prompt", "grok-bot-skill-pack"} <= ids
    cfg.documents = []
    for ident in ids:
        built_in = next(d for d in documents.BUILTIN_DOCUMENTS if d.id == ident)
        target = fleet / built_in.repo / built_in.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(f"# {ident}\n".encode("utf-8"))
        resp = client.get(f"/api/documents/{ident}")
        assert resp.status_code == 200, (ident, resp.text)
        assert resp.json()["content"] == f"# {ident}\n"


def test_a_configured_row_replaces_the_built_in_of_its_id(docs_client):
    client, cfg, fleet = docs_client
    cfg.documents = [{"id": "chief-prompt", "title": "Mine", "repo": "alpha", "path": "docs/guide.md"}]
    resp = client.get("/api/documents/chief-prompt")
    assert resp.status_code == 200, resp.text
    assert resp.json()["title"] == "Mine"
    listed = [d["id"] for d in client.get("/api/documents").json()["documents"]]
    assert listed == ["chief-prompt"]
