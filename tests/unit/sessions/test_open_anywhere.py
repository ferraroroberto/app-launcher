""""Open files anywhere on this computer" (``outbox_allow_any_local_path``, #1226).

Off, nothing changes but that a refusal names the setting. On, every reader of
the roots takes any local file, and the fixed list of
:mod:`src.session_view.files.protected_paths` stays closed. Fixtures only: no real
secret is ever read.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.session_view.files import file_peek, folder_view, protected_paths
from src.session_view.files import outbox as session_outbox
from src.session_view.files.outbox import OutboxRefusal
from tests.unit.sessions.test_file_peek import _bypass_gate, _junction, _live  # noqa: F401

PDF = "%PDF-1.4 fixture"


def _write(folder: Path, name: str, data: str) -> Path:
    target = folder / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data.encode("utf-8"))
    return target


@pytest.fixture
def proj(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(file_peek, "machine_tmp_root", lambda: str(tmp_path / "machine-tmp"))
    monkeypatch.setattr(protected_paths, "PROJECT_ROOT", tmp_path / "app")
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot-home"))
    root = tmp_path / "proj"
    root.mkdir()
    return root


def _roots(proj: Path, anywhere: bool, *keep_closed: str) -> session_outbox.Roots:
    return file_peek.roots_for(str(proj), [], anywhere=anywhere, keep_closed=keep_closed)


def _refusal(path: Path, proj: Path, anywhere: bool = True, *keep_closed: str) -> tuple:
    with pytest.raises(OutboxRefusal) as info:
        file_peek.read(str(path), str(proj), _roots(proj, anywhere, *keep_closed))
    return info.value.reason, info.value.message


def test_off_an_outside_file_is_refused_and_the_refusal_names_the_setting(tmp_path: Path, proj: Path):
    report = _write(tmp_path, "docs/report.pdf", PDF)
    reason, message = _refusal(report, proj, anywhere=False)
    assert reason == "out_of_root" and session_outbox.ANYWHERE_HINT in message
    # Not named where turning it on would not open the file.
    key = _write(tmp_path, ".ssh/notes.txt", "x")
    assert _refusal(key, proj, anywhere=False) == ("out_of_root", session_outbox.OUTSIDE_MESSAGE)


def test_on_every_reader_takes_an_outside_file(tmp_path: Path, proj: Path):
    report = _write(tmp_path, "docs/report.pdf", PDF)
    roots = _roots(proj, anywhere=True)
    assert file_peek.probe(str(report), str(proj), roots)["ok"]
    assert file_peek.read(str(report), str(proj), roots)[1] == PDF.encode()
    assert file_peek.probe(str(report.parent), str(proj), roots)["kind"] == "folder"
    assert [e["name"] for e in folder_view.list_folder(str(report.parent), str(proj), roots)["entries"]] == [
        "report.pdf",
    ]
    assert folder_view.read_file(str(report), str(proj), roots)[1] == PDF.encode()
    sent = session_outbox.allowed_roots(str(proj), [], anywhere=True)
    assert session_outbox.read_source(str(report), str(proj), sent)[1] == PDF.encode()


@pytest.mark.parametrize("name, message", [
    ("code/.env", protected_paths.ENV_MESSAGE),
    ("code/prod.env", protected_paths.ENV_MESSAGE),
    ("home/.ssh/notes.txt", protected_paths.SSH_CLOUD_MESSAGE),
    ("home/backup/id_ed25519", protected_paths.SSH_CLOUD_MESSAGE),
    ("home/.aws/config", protected_paths.SSH_CLOUD_MESSAGE),
    ("home/AppData/Local/Google/Chrome/User Data/Default/History", protected_paths.BROWSER_MESSAGE),
    ("home/copied/Login Data", protected_paths.BROWSER_MESSAGE),
    ("home/AppData/Roaming/glab-cli/notes.txt", protected_paths.STORE_MESSAGE),
    ("copilot-home/config.json", protected_paths.STORE_MESSAGE),
    ("home/vault.kdbx", protected_paths.STORE_MESSAGE),
    ("home/.git-credentials", protected_paths.STORE_MESSAGE),
    ("app/config/jobs.json", protected_paths.OWN_MESSAGE),
    ("app/webapp/certificates/cert.txt", protected_paths.OWN_MESSAGE),
    ("other-checkout/config/webapp_config.json.bak-1", protected_paths.OWN_MESSAGE),
    ("home/token-folder/anything.txt", protected_paths.OWN_MESSAGE),
])
def test_on_the_fixed_list_stays_closed_with_its_own_reason(tmp_path: Path, proj: Path, name: str, message: str):
    target = _write(tmp_path, name, "x")
    closed = str(tmp_path / "home" / "token-folder")
    assert _refusal(target, proj, True, closed) == ("secret_file", message)
    roots = _roots(proj, True, closed)
    assert file_peek.is_hidden_path(target.resolve(), roots, {}), "a listing shows nothing a read refuses"


def test_on_any_folder_holding_a_profile_is_a_browser_profile(tmp_path: Path, proj: Path):
    _write(tmp_path, "automation-run/Local State", "{}")
    page = _write(tmp_path, "automation-run/Default/notes.txt", "x")
    assert _refusal(page, proj) == ("secret_file", protected_paths.BROWSER_MESSAGE)


def test_on_the_samples_in_the_config_folder_still_open(tmp_path: Path, proj: Path):
    sample = _write(tmp_path, "app/config/jobs.sample.json", "[]")
    assert file_peek.read(str(sample), str(proj), _roots(proj, True))[1] == b"[]"


def test_on_the_list_is_judged_on_where_a_path_resolves(tmp_path: Path, proj: Path):
    _write(tmp_path, ".ssh/notes.txt", "x")
    _junction(tmp_path / ".ssh", proj / "looks-local")
    assert _refusal(proj / "looks-local" / "notes.txt", proj) == ("secret_file", protected_paths.SSH_CLOUD_MESSAGE)


def test_on_a_network_or_device_path_is_still_refused(tmp_path: Path, proj: Path, monkeypatch):
    for asked in (r"\\host\share\a.txt", r"\\.\pipe\x", "//host/share/a.txt"):
        with pytest.raises(OutboxRefusal) as info:
            session_outbox.resolve_inside(asked, str(proj), _roots(proj, True))
        assert info.value.message == session_outbox.NETWORK_MESSAGE, asked
    # A drive letter mapped to a share is one too, though its text looks local.
    mapped = _write(tmp_path, "mapped/a.txt", "x")
    monkeypatch.setattr(session_outbox, "on_local_drive", lambda _path: False)
    assert _refusal(mapped, proj) == ("out_of_root", session_outbox.NETWORK_MESSAGE)


def test_the_setting_reaches_the_routes_and_only_as_a_boolean(
    webapp_client, _bypass_gate, tmp_path: Path, proj: Path,  # noqa: F811
):
    client, app, overrides = webapp_client
    overrides["session"].list_sessions.return_value = [_live(proj)]
    report = _write(tmp_path, "docs/report.pdf", PDF)

    def fetch():
        return client.get("/api/claude-code/sessions/s1/files/raw", params={"path": str(report)})

    assert fetch().status_code == 403
    assert client.post("/api/config", json={"outbox_allow_any_local_path": "false"}).status_code == 400
    assert client.post("/api/config", json={"outbox_allow_any_local_path": True}).status_code == 200
    assert client.get("/api/config").json()["outbox_allow_any_local_path"] is True
    assert fetch().content == PDF.encode()
    probed = client.post("/api/claude-code/sessions/s1/files/probe", json={"paths": [str(report)]})
    assert probed.json()["files"][str(report)]["ok"]
    sent = client.post("/api/claude-code/sessions/s1/outbox", json={"path": str(report)})
    assert sent.status_code == 200, sent.text
