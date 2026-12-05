"""Chat file chips: which named files may be shown, and the routes serving them.

The guards are the outbox's (test_session_outbox.py covers them in depth);
these pin what this feature adds: the worktree and machine-temp roots, the
text fallback for unlisted extensions, the refusal of secret files and of
every path the folder view hides, a probe that never reads the file asked
about, and the two routes behind the passkey gate.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List

import pytest

from src.session_view import file_peek
from src.session_view import outbox as session_outbox
from src.session_view.outbox import OutboxRefusal

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    return root


@pytest.fixture
def machine_tmp(tmp_path: Path, monkeypatch) -> Path:
    folder = tmp_path / "machine-tmp"
    folder.mkdir()
    monkeypatch.setattr(file_peek, "machine_tmp_root", lambda: str(folder))
    return folder


def _roots(proj: Path) -> List[Path]:
    return file_peek.roots_for(str(proj), [])


def _probe(path: Any, proj: Path) -> Dict[str, Any]:
    return file_peek.probe(str(path), str(proj), _roots(proj))


def _read_refusal(path: Any, proj: Path) -> str:
    with pytest.raises(OutboxRefusal) as info:
        file_peek.read(str(path), str(proj), _roots(proj))
    return info.value.reason


# ------------------------------------------------------------------ roots


def test_a_file_in_the_session_folder_is_shown_by_relative_or_absolute_path(proj: Path, machine_tmp: Path):
    (proj / "docs").mkdir()
    (proj / "docs" / "notes.md").write_bytes(b"# Notes\n")
    for asked in ("docs/notes.md", str(proj / "docs" / "notes.md")):
        got = _probe(asked, proj)
        assert got["ok"] and got["kind"] == "markdown" and got["name"] == "notes.md", asked
    resolved, data, kind, media = file_peek.read("docs/notes.md", str(proj), _roots(proj))
    assert (data, kind, media) == (b"# Notes\n", "markdown", session_outbox.TEXT_MEDIA)


def test_the_machine_temp_folder_is_a_root(tmp_path: Path, proj: Path, machine_tmp: Path):
    (machine_tmp / "report.html").write_text("<p>hi</p>", encoding="utf-8")
    assert _probe(machine_tmp / "report.html", proj)["ok"]


def test_the_machine_temp_root_is_the_system_drive_tmp_folder_on_windows(monkeypatch):
    monkeypatch.setattr(file_peek.sys, "platform", "win32")
    assert file_peek.machine_tmp_root() == "%SystemDrive%/tmp"
    monkeypatch.setattr(file_peek.sys, "platform", "linux")
    assert file_peek.machine_tmp_root() == "/tmp"


def test_a_worktree_of_the_session_folder_is_a_root(tmp_path: Path, proj: Path, machine_tmp: Path):
    tree = tmp_path / "proj-wt-12"
    (tree / "src").mkdir(parents=True)
    (tree / "src" / "app.py").write_bytes(b"print('x')\n")
    got = _probe(tree / "src" / "app.py", proj)
    assert got["ok"] and got["kind"] == "text"
    assert file_peek.read(str(tree / "src" / "app.py"), str(proj), _roots(proj))[1] == b"print('x')\n"


@pytest.mark.parametrize("name", ["proj-evil", "proj-wt-", "proj-wt-1x", "proj-wtf-1", "other-wt-1"])
def test_a_sibling_that_only_looks_like_a_worktree_is_out_of_root(
    tmp_path: Path, proj: Path, machine_tmp: Path, name: str
):
    sibling = tmp_path / name
    sibling.mkdir()
    (sibling / "x.txt").write_text("not yours", encoding="utf-8")
    got = _probe(sibling / "x.txt", proj)
    assert (got["ok"], got["reason"]) == (False, "out_of_root")
    assert _read_refusal(sibling / "x.txt", proj) == "out_of_root"


# ---------------------------------------------------------------- escapes


def test_dotdot_out_of_the_session_folder_is_refused(tmp_path: Path, proj: Path, machine_tmp: Path):
    (tmp_path / "secret.txt").write_text("not yours", encoding="utf-8")
    assert _probe("../secret.txt", proj)["reason"] == "out_of_root"
    assert _read_refusal("../secret.txt", proj) == "out_of_root"
    # Through a worktree name too: the `..` resolves before the worktree check.
    (tmp_path / "proj-wt-3").mkdir()
    assert _read_refusal(tmp_path / "proj-wt-3" / ".." / "secret.txt", proj) == "out_of_root"


def test_a_symlink_out_of_the_session_folder_is_refused(tmp_path: Path, proj: Path, machine_tmp: Path):
    outside = tmp_path / "outside.txt"
    outside.write_text("private", encoding="utf-8")
    link = proj / "inside.txt"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot create a symlink here: {exc}")
    assert _probe(link, proj)["reason"] == "out_of_root"
    assert _read_refusal(link, proj) == "out_of_root"


def _junction(target: Path, link: Path) -> None:
    _winapi = pytest.importorskip("_winapi")
    try:
        _winapi.CreateJunction(str(target), str(link))
    except OSError as exc:  # pragma: no cover - a filesystem without junctions
        pytest.skip(f"cannot create a junction here: {exc}")


def test_a_junction_out_of_the_session_folder_is_refused(tmp_path: Path, proj: Path, machine_tmp: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keys.txt").write_text("private", encoding="utf-8")
    _junction(outside, proj / "looks-local")
    assert _probe(proj / "looks-local" / "keys.txt", proj)["reason"] == "out_of_root"
    assert _read_refusal(proj / "looks-local" / "keys.txt", proj) == "out_of_root"


def test_a_worktree_named_junction_pointing_out_is_refused(tmp_path: Path, proj: Path, machine_tmp: Path):
    # The worktree root comes from the resolved path, so a `proj-wt-N`
    # junction to another folder never makes that folder a root.
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "keys.txt").write_text("private", encoding="utf-8")
    _junction(outside, tmp_path / "proj-wt-7")
    assert _probe(tmp_path / "proj-wt-7" / "keys.txt", proj)["reason"] == "out_of_root"
    assert _read_refusal(tmp_path / "proj-wt-7" / "keys.txt", proj) == "out_of_root"


# ------------------------------------------------------------- the probe


def test_a_missing_file_says_so(proj: Path, machine_tmp: Path):
    got = _probe("nope/missing.md", proj)
    assert (got["ok"], got["reason"]) == (False, "not_found") and got["message"]


def test_the_probe_never_opens_a_file(proj: Path, machine_tmp: Path, monkeypatch):
    (proj / "a.txt").write_text("x", encoding="utf-8")

    def _no_open(*_a, **_k):
        raise AssertionError("the probe opened a file")

    monkeypatch.setattr(Path, "open", _no_open)
    monkeypatch.setattr("builtins.open", _no_open)
    assert _probe("a.txt", proj)["ok"]


def test_an_unlisted_extension_is_text_when_its_bytes_are(proj: Path, machine_tmp: Path):
    (proj / "data.json").write_text('{"a": 1}', encoding="utf-8")
    (proj / "blob.bin").write_bytes(b"\x00\x01\x02")
    assert _probe("data.json", proj)["kind"] == "text"
    assert file_peek.read("data.json", str(proj), _roots(proj))[3] == session_outbox.TEXT_MEDIA
    # The stat can't tell; the bytes do, so only the read refuses it.
    assert _probe("blob.bin", proj)["ok"]
    assert _read_refusal("blob.bin", proj) == "content_mismatch"


# ----------------------------------------------------------- secret files


# The names app-launcher-lite refuses too.
_SECRET_NAMES = [
    ".env", ".env.local", "server.key", "cert.PEM", "credentials", "credentials.json",
    ".credentials.json", "client_credentials.yaml", ".git-credentials",
]


@pytest.mark.parametrize("name", _SECRET_NAMES)
def test_a_secret_file_is_refused_without_a_read(proj: Path, machine_tmp: Path, monkeypatch, name: str):
    (proj / name).write_text("TOKEN=x", encoding="utf-8")

    def _no_open(*_a, **_k):
        raise AssertionError("a secret file was opened")

    monkeypatch.setattr(Path, "open", _no_open)
    got = _probe(name, proj)
    assert (got["ok"], got.get("reason")) == (False, "secret_file") and got["message"]
    assert _read_refusal(name, proj) == "secret_file"


@pytest.mark.parametrize("name", ["env.md", "keys.txt", "monkey.py", "credentials.py", "pem.log"])
def test_a_name_that_only_resembles_a_secret_is_shown(proj: Path, machine_tmp: Path, name: str):
    (proj / name).write_text("x", encoding="utf-8")
    assert _probe(name, proj)["ok"]
    assert file_peek.read(name, str(proj), _roots(proj))[1] == b"x"


def test_a_link_to_a_secret_file_is_still_that_file(proj: Path, machine_tmp: Path):
    (proj / ".env").write_text("TOKEN=x", encoding="utf-8")
    try:
        os.symlink(proj / ".env", proj / "notes.txt")
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot create a symlink here: {exc}")
    assert _read_refusal("notes.txt", proj) == "secret_file"


@pytest.mark.windows_only
@pytest.mark.parametrize("spelling", [".ENV", ".env.", ".env::$DATA"])
def test_a_windows_alias_of_a_secret_file_is_refused(proj: Path, machine_tmp: Path, spelling: str):
    (proj / ".env").write_text("TOKEN=x", encoding="utf-8")
    assert _read_refusal(spelling, proj) == "secret_file"


# ----------------------------------------- the folder view's hidden paths

_DECLARED = '[install.migrate]\ncopy = []\nsecrets = ["data/web_push.bin", "certs"]\n'

# One of each way the folder view hides a path: a name on the secret scan's
# list, a password data file, a file below a hidden folder, and a repo's
# declared secret (the file, a backup of it, a file below a declared folder).
_FOLDER_VIEW_HIDES = [
    "secrets.py", "api-token.json", "webapp_config.json", "config.yaml", "passwords.txt",
    "secrets/plain.txt", ".env.d/plain.txt", "data/web_push.bin", "data/web_push.bin.bak-1",
    "certs/chain.txt",
]


def _write(proj: Path, name: str, text: str = "x") -> None:
    (proj / name).parent.mkdir(parents=True, exist_ok=True)
    (proj / name).write_text(text, encoding="utf-8")


@pytest.mark.parametrize("name", _FOLDER_VIEW_HIDES)
def test_a_path_the_folder_view_hides_is_refused_by_a_chip(proj: Path, machine_tmp: Path, name: str):
    _write(proj, ".fleet.toml", _DECLARED)
    _write(proj, name)
    with pytest.raises(OutboxRefusal) as folder_view_says:
        file_peek.resolve_for_folder_view(name, str(proj), _roots(proj))
    assert folder_view_says.value.reason == "secret_file"
    got = _probe(name, proj)
    assert (got["ok"], got.get("reason")) == (False, "secret_file")
    assert _read_refusal(name, proj) == "secret_file"


def test_a_sample_copy_and_an_undeclared_neighbour_stay_open_to_a_chip(proj: Path, machine_tmp: Path):
    _write(proj, ".fleet.toml", _DECLARED)
    for name in ("config.sample.json", "data/plain.json"):
        _write(proj, name, "{}")
        assert _probe(name, proj)["ok"], name
        assert file_peek.read(name, str(proj), _roots(proj))[1] == b"{}"


def test_an_unreadable_secret_declaration_refuses_a_chip(proj: Path, machine_tmp: Path):
    _write(proj, ".fleet.toml", "[install.migrate\n")
    _write(proj, "a.txt")
    assert _probe("a.txt", proj)["reason"] == "secret_file"
    assert _read_refusal("a.txt", proj) == "secret_file"


def test_a_batch_of_chips_reads_each_declaration_once(proj: Path, machine_tmp: Path, monkeypatch):
    _write(proj, ".fleet.toml", _DECLARED)
    for name in ("a.txt", "b.txt", "c.txt"):
        _write(proj, name)
    reads: List[Path] = []
    real = file_peek.read_fleet_toml
    monkeypatch.setattr(file_peek, "read_fleet_toml", lambda root: reads.append(root) or real(root))
    found = file_peek.probe_many(["a.txt", "b.txt", "c.txt"], str(proj), [])
    assert all(f["ok"] for f in found.values())
    assert reads == [proj.resolve()]


# ---------------------------------------------------------------- routes


@pytest.fixture
def _bypass_gate(monkeypatch):
    from src import middleware
    monkeypatch.setattr(
        middleware.trust, "LOOPBACK_HOSTS",
        frozenset({"testclient", "127.0.0.1", "::1", "localhost"}),
    )


def _live(proj: Path, sid: str = "s1") -> Dict[str, Any]:
    return {"session_id": sid, "kind": "pty", "agent": "claude", "alive": True,
            "project_dir": str(proj), "started_at": 1_789_000_000}


def test_both_routes_are_passkey_gated():
    from src.middleware import _terminal_guard_level

    for path in ("/api/claude-code/sessions/s1/files/probe", "/api/claude-code/sessions/s1/files/raw"):
        assert _terminal_guard_level(path) == "passkey", path


def test_off_the_tailnet_the_routes_are_not_reachable(webapp_client):
    client, _, _ = webapp_client
    assert client.get("/api/claude-code/sessions/s1/files/raw?path=a.txt").status_code == 403
    assert client.post("/api/claude-code/sessions/s1/files/probe", json={"paths": []}).status_code == 403


def test_probe_then_open_and_download(webapp_client, _bypass_gate, proj: Path, machine_tmp: Path):
    client, _, overrides = webapp_client
    overrides["session"].list_sessions.return_value = [_live(proj)]
    (proj / "chart.png").write_bytes(PNG)
    res = client.post(
        "/api/claude-code/sessions/s1/files/probe", json={"paths": ["chart.png", "../x.txt"]},
    )
    assert res.status_code == 200, res.text
    files = res.json()["files"]
    assert files["chart.png"]["ok"] and files["chart.png"]["kind"] == "image"
    assert files["../x.txt"]["ok"] is False
    got = client.get("/api/claude-code/sessions/s1/files/raw", params={"path": "chart.png"})
    assert got.status_code == 200 and got.content == PNG
    assert got.headers["content-type"] == "image/png"
    assert got.headers["x-content-type-options"] == "nosniff"
    assert got.headers["content-disposition"].startswith("inline;")
    dl = client.get("/api/claude-code/sessions/s1/files/raw", params={"path": "chart.png", "download": "1"})
    assert dl.headers["content-disposition"] == "attachment; filename*=UTF-8''chart.png"


def test_an_html_file_is_served_sandboxed(webapp_client, _bypass_gate, proj: Path, machine_tmp: Path):
    client, _, overrides = webapp_client
    overrides["session"].list_sessions.return_value = [_live(proj)]
    (proj / "r.html").write_text("<script>fetch('/api/board')</script>", encoding="utf-8")
    got = client.get("/api/claude-code/sessions/s1/files/raw", params={"path": "r.html"})
    assert got.headers["content-security-policy"] == session_outbox.HTML_CSP


def test_a_refused_read_names_its_reason(webapp_client, _bypass_gate, tmp_path: Path, proj: Path, machine_tmp: Path):
    client, _, overrides = webapp_client
    overrides["session"].list_sessions.return_value = [_live(proj)]
    (tmp_path / "secret.txt").write_text("no", encoding="utf-8")
    got = client.get("/api/claude-code/sessions/s1/files/raw", params={"path": "../secret.txt"})
    assert got.status_code == 403 and got.json()["detail"]["reason"] == "out_of_root"


@pytest.mark.parametrize("name", [".env", "api-token.json", "certs/chain.txt"])
def test_a_secret_file_is_neither_opened_nor_downloaded(
    webapp_client, _bypass_gate, proj: Path, machine_tmp: Path, name: str
):
    client, _, overrides = webapp_client
    overrides["session"].list_sessions.return_value = [_live(proj)]
    _write(proj, ".fleet.toml", _DECLARED)
    _write(proj, name, "TOKEN=x")
    probed = client.post("/api/claude-code/sessions/s1/files/probe", json={"paths": [name]})
    assert probed.json()["files"][name].get("reason") == "secret_file"
    for extra in ({}, {"download": "1"}):
        got = client.get("/api/claude-code/sessions/s1/files/raw", params={"path": name, **extra})
        assert got.status_code == 403 and got.json()["detail"]["reason"] == "secret_file", extra
        assert b"TOKEN" not in got.content


@pytest.mark.parametrize("body", [{}, {"paths": "a.txt"}, {"paths": [1]}, {"paths": ["a"] * 65}])
def test_a_bad_probe_body_is_refused(webapp_client, _bypass_gate, proj: Path, body: Dict[str, Any]):
    client, _, overrides = webapp_client
    overrides["session"].list_sessions.return_value = [_live(proj)]
    res = client.post("/api/claude-code/sessions/s1/files/probe", json=body)
    assert res.status_code == 400 and res.json()["detail"]["reason"] == "bad_request"


def test_an_unknown_session_is_not_found(webapp_client, _bypass_gate, proj: Path):
    client, _, overrides = webapp_client
    overrides["session"].list_sessions.return_value = [_live(proj)]
    res = client.post("/api/claude-code/sessions/zz/files/probe", json={"paths": ["a"]})
    assert res.status_code == 404 and res.json()["detail"]["reason"] == "session_not_found"
