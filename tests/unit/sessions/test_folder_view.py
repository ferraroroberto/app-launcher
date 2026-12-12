"""The Chat folder view: what may be listed, read and opened in Explorer.

The roots and path guards are the file chips' (test_file_peek.py); these pin
each refusal on the listing, the read and the open route, the names a folder
view hides, its caps, and that only the PC itself starts a process.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from app.webapp.routers.session_outbox_routes import refusal_error
from src.session_view import file_peek, folder_view
from src.session_view.outbox import OutboxRefusal
from src.webapp_config import SESSION_HOST_PORT_ENV
from tests._fixture_auth import AUTH

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
_BASE = "/api/claude-code/sessions/s1/files/folder"
# Built in two parts so no committed line reads as a credential.
_FAKE_KEY = "AKIA" + "A" * 16


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    return root


@pytest.fixture(autouse=True)
def machine_tmp(tmp_path: Path, monkeypatch) -> Path:
    folder = tmp_path / "machine-tmp"
    folder.mkdir()
    monkeypatch.setattr(file_peek, "machine_tmp_root", lambda: str(folder))
    return folder


def _roots(proj: Path) -> List[Path]:
    return file_peek.roots_for(str(proj), [])


def _list(path: Any, proj: Path) -> Dict[str, Any]:
    return folder_view.list_folder(str(path), str(proj), _roots(proj))


def _read(path: Any, proj: Path):
    return folder_view.read_file(str(path), str(proj), _roots(proj))


def _reason(call, path: Any, proj: Path) -> str:
    with pytest.raises(OutboxRefusal) as info:
        call(path, proj)
    return info.value.reason


def _names(listed: Dict[str, Any]) -> List[str]:
    return [e["name"] for e in listed["entries"]]


def _junction(target: Path, link: Path) -> None:
    _winapi = pytest.importorskip("_winapi")
    try:
        _winapi.CreateJunction(str(target), str(link))
    except OSError as exc:  # pragma: no cover - a filesystem without junctions
        pytest.skip(f"cannot create a junction here: {exc}")


def _symlink(target: Path, link: Path) -> None:
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot create a symlink here: {exc}")


# ---------------------------------------------------------- probe and list


def test_a_folder_chip_probes_as_a_folder(tmp_path: Path, proj: Path):
    (proj / "docs").mkdir()
    (tmp_path / "proj-wt-4").mkdir()
    for asked in ("docs", "docs/", str(proj), str(tmp_path / "proj-wt-4")):
        got = file_peek.probe(asked, str(proj), _roots(proj))
        assert got["ok"] and got["kind"] == "folder", (asked, got)
    outside = file_peek.probe(str(tmp_path), str(proj), _roots(proj))
    assert (outside["ok"], outside["reason"]) == (False, "out_of_root")
    gone = file_peek.probe("nope/", str(proj), _roots(proj))
    assert (gone["ok"], gone["reason"]) == (False, "not_found")


def test_folders_come_first_with_sizes_times_and_what_is_viewable(proj: Path):
    (proj / "zsub").mkdir()
    (proj / "b.py").write_bytes(b"print(1)\n")
    (proj / "A.md").write_bytes(b"# A\n")
    (proj / "pack.zip").write_bytes(b"PK\x03\x04")
    (proj / "tool.exe").write_bytes(b"MZ")
    (proj / "huge.log").write_bytes(b"x" * (folder_view.MAX_TEXT_BYTES + 1))
    listed = _list(proj, proj)
    assert _names(listed) == ["zsub", "A.md", "b.py", "huge.log", "pack.zip", "tool.exe"]
    by = {e["name"]: e for e in listed["entries"]}
    assert by["zsub"]["type"] == "folder" and by["zsub"]["size"] is None
    assert by["b.py"]["viewable"] and by["b.py"]["size"] == 9 and by["b.py"]["modified"] > 0
    assert by["A.md"]["kind"] == "markdown"
    for name in ("huge.log", "pack.zip", "tool.exe"):
        assert not by[name]["viewable"] and by[name]["reason"], name
    assert (listed["hidden"], listed["more"]) == (0, 0)


def test_a_long_listing_is_cut_and_says_how_much(proj: Path, monkeypatch):
    monkeypatch.setattr(folder_view, "MAX_ENTRIES", 3)
    for i in range(5):
        (proj / f"{i}.txt").write_bytes(b"x")
    listed = _list(proj, proj)
    assert _names(listed) == ["0.txt", "1.txt", "2.txt"] and listed["more"] == 2


# ----------------------------------------------------------------- hidden

_HIDDEN = [
    ".env", ".env.local", ".env.example", "server.key", "cert.pem", "credentials", "secrets.py",
    "api-token.json", "webapp_config.json", "config.yaml",
]


def test_secret_names_are_not_listed_or_served(proj: Path):
    for name in _HIDDEN:
        (proj / name).write_text("x", encoding="utf-8")
    (proj / "config.sample.json").write_text("{}", encoding="utf-8")
    (proj / "secrets").mkdir()
    (proj / "secrets" / "plain.txt").write_text("x", encoding="utf-8")
    listed = _list(proj, proj)
    assert _names(listed) == ["config.sample.json"] and listed["hidden"] == len(_HIDDEN) + 1
    for name in [*_HIDDEN, "secrets/plain.txt"]:
        assert _reason(_read, name, proj) == "secret_file", name
    assert _reason(_list, "secrets", proj) == "secret_file"


def test_a_root_with_a_secret_looking_name_still_lists(tmp_path: Path):
    root = tmp_path / "secret-santa"
    root.mkdir()
    (root / "list.txt").write_text("x", encoding="utf-8")
    assert _names(_list(root, root)) == ["list.txt"]


_DECLARED = '[install.migrate]\ncopy = []\nsecrets = ["config/web_push.json", "certs"]\n'


def test_a_repos_declared_secret_files_are_not_listed_or_served(proj: Path):
    (proj / ".fleet.toml").write_text(_DECLARED, encoding="utf-8")
    (proj / "config").mkdir()
    (proj / "certs").mkdir()
    for name in ("web_push.json", "web_push.json.bak-1", "app_password.json", "plain.json"):
        (proj / "config" / name).write_text("{}", encoding="utf-8")
    (proj / "certs" / "chain.txt").write_text("x", encoding="utf-8")
    assert _names(_list("config", proj)) == ["plain.json"]
    assert "certs" not in _names(_list(proj, proj))
    for name in ("config/web_push.json", "config/app_password.json", "certs/chain.txt"):
        assert _reason(_read, name, proj) == "secret_file", name
    assert _reason(_list, "certs", proj) == "secret_file"


def test_an_unreadable_secret_declaration_shows_nothing(proj: Path):
    (proj / ".fleet.toml").write_text("[install.migrate\n", encoding="utf-8")
    (proj / "a.txt").write_text("x", encoding="utf-8")
    assert _reason(_list, proj, proj) == "secret_file"
    assert _reason(_read, "a.txt", proj) == "secret_file"


# ---------------------------------------------------------------- refusals


@pytest.mark.parametrize("path", [r"\\host\share", "//host/share", r"\\?\C:\Windows", r"\\.\pipe\x"])
def test_unc_and_device_paths_are_refused_for_list_and_read(proj: Path, monkeypatch, path: str):
    def _no_resolve(*_a, **_k):
        raise AssertionError("a network or device path was resolved")

    roots = _roots(proj)
    monkeypatch.setattr(Path, "resolve", _no_resolve)
    for call in (folder_view.list_folder, folder_view.read_file):
        with pytest.raises(OutboxRefusal) as info:
            call(path, None, roots)
        # A backslash is only a separator on Windows: elsewhere these strings are
        # relative file names, refused for having no working folder.
        reason = "out_of_root" if sys.platform == "win32" or path.startswith("//") else "bad_request"
        assert info.value.reason == reason, (path, call.__name__)
        assert 400 <= refusal_error(info.value).status_code < 500


def test_outside_the_roots_is_refused(tmp_path: Path, proj: Path):
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "a.txt").write_text("x", encoding="utf-8")
    for asked in (tmp_path / "other", "../other", tmp_path):
        assert _reason(_list, asked, proj) == "out_of_root", asked
    assert _reason(_read, "../other/a.txt", proj) == "out_of_root"


def test_a_junction_out_of_the_root_is_neither_listed_nor_entered(tmp_path: Path, proj: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.txt").write_text("private", encoding="utf-8")
    _junction(outside, proj / "looks-local")
    listed = _list(proj, proj)
    assert _names(listed) == [] and listed["hidden"] == 1
    assert _reason(_list, proj / "looks-local", proj) == "out_of_root"
    assert _reason(_read, proj / "looks-local" / "a.txt", proj) == "out_of_root"


def test_a_symlink_out_of_the_root_or_to_a_secret_is_left_out(tmp_path: Path, proj: Path):
    (tmp_path / "outside.txt").write_text("private", encoding="utf-8")
    (proj / ".env").write_text("TOKEN=x", encoding="utf-8")
    _symlink(tmp_path / "outside.txt", proj / "inside.txt")
    _symlink(proj / ".env", proj / "notes.txt")
    assert _names(_list(proj, proj)) == []
    assert _reason(_read, "inside.txt", proj) == "out_of_root"
    assert _reason(_read, "notes.txt", proj) == "secret_file"


def test_a_read_returns_text_and_images_typed_by_their_bytes(proj: Path):
    (proj / "a.py").write_bytes(b"print(1)\n")
    (proj / "p.png").write_bytes(PNG)
    assert _read("a.py", proj)[1:] == (b"print(1)\n", "text", "text/plain; charset=utf-8")
    assert _read("p.png", proj)[3] == "image/png"


def test_a_binary_an_over_cap_or_an_unviewable_file_is_refused(proj: Path):
    (proj / "blob.txt").write_bytes(b"\x00\x01\x02")
    (proj / "big.md").write_bytes(b"x" * (folder_view.MAX_TEXT_BYTES + 1))
    (proj / "pack.zip").write_bytes(b"PK\x03\x04")
    assert _reason(_read, "blob.txt", proj) == "content_mismatch"
    assert _reason(_read, "big.md", proj) == "too_large"
    assert _reason(_read, "pack.zip", proj) == "type_not_allowed"


def test_a_file_holding_a_credential_is_not_served(proj: Path):
    (proj / "notes.txt").write_text(f"key = {_FAKE_KEY}\n", encoding="utf-8")
    assert _reason(_read, "notes.txt", proj) == "secret_file"


# ------------------------------------------------------------------ routes


@pytest.fixture
def _bypass_gate(monkeypatch):
    from src import middleware
    monkeypatch.setattr(
        middleware.trust, "LOOPBACK_HOSTS",
        frozenset({"testclient", "127.0.0.1", "::1", "localhost"}),
    )


@pytest.fixture
def opened(monkeypatch) -> List[Path]:
    from app.webapp.routers import session_outbox_routes as routes

    calls: List[Path] = []
    monkeypatch.setattr(routes, "open_folder", lambda p: calls.append(p) or 1)
    monkeypatch.delenv(SESSION_HOST_PORT_ENV, raising=False)
    return calls


def _serve(overrides, proj: Path) -> None:
    overrides["session"].list_sessions.return_value = [{
        "session_id": "s1", "kind": "pty", "agent": "claude", "alive": True,
        "project_dir": str(proj), "started_at": 1_789_000_000,
    }]


def test_every_folder_route_is_passkey_gated():
    from src.middleware import _terminal_guard_level

    for suffix in ("", "/raw", "/open"):
        assert _terminal_guard_level(_BASE + suffix) == "passkey", suffix


def test_list_then_read_then_open_on_the_pc(webapp_client, _bypass_gate, proj: Path, opened):
    client, _, overrides = webapp_client
    _serve(overrides, proj)
    (proj / "a.md").write_bytes(b"# A\n")
    listed = client.get(_BASE, params={"path": str(proj)})
    assert listed.status_code == 200 and listed.json()["on_pc"] is True
    got = client.get(_BASE + "/raw", params={"path": str(proj / "a.md")})
    assert got.content == b"# A\n" and got.headers["x-content-type-options"] == "nosniff"
    assert got.headers["cache-control"] == "no-store"
    assert client.post(_BASE + "/open", json={"path": str(proj)}).json() == {"opened": True}
    assert opened == [proj.resolve()]


def test_a_remote_caller_lists_but_can_never_start_explorer(webapp_client, proj: Path, opened):
    _, app, overrides = webapp_client
    _serve(overrides, proj)
    remote = TestClient(app, client=("100.64.0.9", 50000), headers=AUTH)
    listed = remote.get(_BASE, params={"path": str(proj)})
    assert listed.status_code == 200 and listed.json()["on_pc"] is False
    res = remote.post(_BASE + "/open", json={"path": str(proj)})
    assert res.status_code == 403 and res.json()["detail"]["reason"] == "loopback_only"
    assert opened == []


# Off Windows a backslash UNC or device string is just a file that is not there.
_BACKSLASH_REASON = "out_of_root" if sys.platform == "win32" else "not_found"


@pytest.mark.parametrize("path, reason", [
    ("..", "out_of_root"), (r"\\host\share", _BACKSLASH_REASON), (r"\\.\pipe\x", _BACKSLASH_REASON),
    ("a.txt", "not_a_folder"), ("nope/", "not_found"), ("secrets", "secret_file"),
])
def test_the_open_route_refuses_what_it_must_not_open(
    webapp_client, _bypass_gate, proj: Path, opened, path: str, reason: str,
):
    client, _, overrides = webapp_client
    _serve(overrides, proj)
    (proj / "a.txt").write_text("x", encoding="utf-8")
    (proj / "secrets").mkdir()
    res = client.post(_BASE + "/open", json={"path": path})
    assert 400 <= res.status_code < 500 and res.json()["detail"]["reason"] == reason
    assert opened == []


def test_a_refused_listing_and_read_name_their_reason(webapp_client, _bypass_gate, proj: Path):
    client, _, overrides = webapp_client
    _serve(overrides, proj)
    for url in (_BASE, _BASE + "/raw"):
        got = client.get(url, params={"path": ".."})
        assert got.status_code == 403 and got.json()["detail"]["reason"] == "out_of_root", url


def test_a_disposable_instance_starts_nothing(webapp_client, _bypass_gate, proj: Path, opened, monkeypatch):
    client, _, overrides = webapp_client
    _serve(overrides, proj)
    monkeypatch.setenv(SESSION_HOST_PORT_ENV, "1")
    assert client.post(_BASE + "/open", json={"path": str(proj)}).json() == {"opened": False}
    assert opened == []
