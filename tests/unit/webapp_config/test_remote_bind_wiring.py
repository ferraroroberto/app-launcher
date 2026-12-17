"""Where the webapp listens is ``src/remote_bind.py``'s answer, fed by this app's port, switch and password.

The rule itself is the scaffold's and tested there; what is pinned here is what
this app hands it: the switch from ``config.json``, the password *and* the
access token a remote sign-in needs, and that an unreadable config never opens
the server to the network.
"""

from __future__ import annotations

import pytest
import requests

from app.webapp import bind as app_bind
from app.webapp.manager import WebappManager, WebappManagerConfig, load_config
from src import password
from src.webapp_config import WebappConfig

PORT = 18445


@pytest.fixture()
def cert_dir(tmp_path):
    return tmp_path / "certificates"


@pytest.fixture()
def stored(monkeypatch, tmp_path):
    """A stored password and access token, as Settings leaves them."""
    monkeypatch.setenv(password.ENV_VAR, str(tmp_path / "app_password.json"))
    password.set_password("correct horse 4821")
    monkeypatch.setattr(app_bind, "load_webapp_config", lambda: WebappConfig(auth_token="tok"))


class TestRemoteAccessSwitch:
    def test_on_when_the_key_is_absent(self):
        assert load_config({}).remote_access is True

    @pytest.mark.parametrize("value", [False, "false", "off", "0"])
    def test_off_values(self, value):
        assert load_config({"remote_access": value}).remote_access is False

    def test_a_host_left_in_an_older_file_is_ignored(self):
        assert load_config({"host": "127.0.0.1"}) == WebappManagerConfig()


class TestResolveBind:
    def test_no_password_stays_on_this_pc_over_http(self, cert_dir):
        bind = app_bind.resolve_bind(PORT, cert_dir=cert_dir)
        assert (bind.host, bind.scheme, bind.state) == ("127.0.0.1", "http", "no-password")
        assert not cert_dir.exists(), "no certificate is made for a server that stays on this PC"

    def test_a_password_without_a_token_stays_on_this_pc(self, monkeypatch, tmp_path, cert_dir):
        monkeypatch.setenv(password.ENV_VAR, str(tmp_path / "app_password.json"))
        password.set_password("correct horse 4821")
        monkeypatch.setattr(app_bind, "load_webapp_config", lambda: WebappConfig(auth_token=""))
        assert app_bind.resolve_bind(PORT, cert_dir=cert_dir).state == "no-password"

    def test_a_password_opens_every_interface_over_https_with_a_self_signed_leaf(self, stored, cert_dir):
        bind = app_bind.resolve_bind(PORT, cert_dir=cert_dir)
        assert (bind.host, bind.scheme, bind.state, bind.remote) == ("0.0.0.0", "https", "self-signed", True)
        assert bind.cert == cert_dir / "cert.pem" and bind.cert.is_file() and bind.key.is_file()

    def test_a_certificate_already_there_is_used_and_left_alone(self, stored, cert_dir):
        first = app_bind.resolve_bind(PORT, cert_dir=cert_dir)
        before = first.cert.read_bytes()
        again = app_bind.resolve_bind(PORT, cert_dir=cert_dir)
        assert again.state == "self-signed" and again.cert.read_bytes() == before

    def test_the_switch_off_keeps_it_on_this_pc_even_with_a_password(self, stored, cert_dir):
        bind = app_bind.resolve_bind(PORT, remote_access=False, cert_dir=cert_dir)
        assert (bind.host, bind.state) == ("127.0.0.1", "off")

    def test_an_unreadable_config_is_not_a_password(self, monkeypatch, tmp_path, cert_dir):
        monkeypatch.setenv(password.ENV_VAR, str(tmp_path / "app_password.json"))
        password.set_password("correct horse 4821")
        cfg = WebappConfig(auth_token="tok")
        cfg.load_error = "bad json"
        monkeypatch.setattr(app_bind, "load_webapp_config", lambda: cfg)
        assert app_bind.resolve_bind(PORT, cert_dir=cert_dir).host == "127.0.0.1"


class TestLaunchPlan:
    def test_the_plan_carries_the_bind_and_its_state(self):
        cmd, env = WebappManager(WebappManagerConfig(port=PORT)).plan_launch()
        assert cmd[cmd.index("--host") + 1] == "127.0.0.1"
        assert cmd[cmd.index("--port") + 1] == str(PORT)
        assert "--ssl-certfile" not in cmd
        assert env[app_bind.BIND_STATE_ENV] == "no-password"

    def test_no_host_is_chosen_outside_the_rule(self):
        assert not hasattr(WebappManagerConfig(), "host")


class TestSettingsLine:
    def test_an_unset_state_is_not_confirmed_never_this_pc_only(self):
        assert app_bind.describe(None)["state"] == "unknown"
        assert app_bind.state_from_env({}) is None

    def test_the_hint_is_the_rules(self):
        assert app_bind.describe("no-password")["hint"] == "Set a password to open this from your phone."


class TestSchemeTheServerAnswersOn:
    """A server on this PC only answers over HTTP even when a tailnet certificate sits in the folder."""

    @staticmethod
    def _answering(scheme: str) -> WebappManager:
        manager = WebappManager(WebappManagerConfig(port=PORT))

        class _Session:
            def get(self, url, timeout):
                if not url.startswith(scheme + "://"):
                    raise requests.ConnectionError("not on this scheme")
                return type("Reply", (), {"status_code": 200})()

        manager._session = _Session()
        return manager

    @pytest.mark.parametrize("scheme", ["http", "https"])
    def test_the_base_url_follows_the_answering_scheme(self, monkeypatch, scheme):
        monkeypatch.setattr("app.webapp.manager.cert_paths", lambda *a, **k: ("cert", "key"))
        manager = self._answering(scheme)
        assert manager.is_reachable()
        assert manager.base_url == f"{scheme}://127.0.0.1:{PORT}"

    def test_before_any_answer_the_certificate_folder_decides(self, monkeypatch):
        manager = WebappManager(WebappManagerConfig(port=PORT))
        monkeypatch.setattr("app.webapp.manager.cert_paths", lambda *a, **k: None)
        assert manager.scheme == "http"
        monkeypatch.setattr("app.webapp.manager.cert_paths", lambda *a, **k: ("cert", "key"))
        assert manager.scheme == "https"
