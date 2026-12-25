"""GET /api/config shape, the boot-autostart and remote power guard switches
and the Chat send folders."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

import src.boot_autostart as boot_autostart_mod


class TestGetConfig:
    def test_returns_expected_shape(self, webapp_client):
        client, _, _ = webapp_client
        resp = client.get("/api/config")
        assert resp.status_code == 200
        body = resp.json()
        assert "host" in body
        assert "port" in body
        assert "projects_dir" in body
        assert "projects_ignore" in body
        assert isinstance(body["projects_ignore"], list)
        assert "apps_scan_root" in body
        assert "life_os_dir" in body
        assert "fleet_config_dir" in body
        assert "terminal_history_lines" in body
        assert isinstance(body["terminal_history_lines"], int)
        assert "terminal_history_lines_min" in body
        assert "terminal_history_lines_max" in body
        assert (
            body["terminal_history_lines_min"]
            <= body["terminal_history_lines"]
            <= body["terminal_history_lines_max"]
        )
        assert "claude" in body
        # auth_password_set is what the SPA shows in the sign-in sheet
        # ("a password is required" vs not). Bool, not the password itself.
        assert isinstance(body["auth_password_set"], bool)
        assert body["auth_password_set"] is False  # default conftest config
        assert body["boot_autostart_enabled"] is False  # nothing enabled yet

    def test_claude_block_carries_all_known_keys(self, webapp_client):
        client, _, _ = webapp_client
        body = client.get("/api/config").json()
        claude = body["claude"]
        for key in (
            "model",
            "effort",
            "verbose",
            "debug",
            "permission_mode",
            "models_available",
            "efforts_available",
            "permission_modes_available",
            "always_on_flags",
            "computed_flags",
        ):
            assert key in claude, f"missing key {key} in /api/config claude block"

    def test_claude_models_available_includes_fable(self, webapp_client):
        client, _, _ = webapp_client
        body = client.get("/api/config").json()
        # Catalog display order, then the legacy-accepted Haiku (#883).
        assert body["claude"]["models_available"] == [
            "sonnet", "opus", "fable", "haiku"
        ]

    def test_antigravity_block_shape(self, webapp_client):
        client, _, _ = webapp_client
        body = client.get("/api/config").json()
        ag = body["antigravity"]
        assert set(ag) == {"skip_permissions", "sandbox", "computed_flags"}
        assert isinstance(ag["skip_permissions"], bool)
        assert isinstance(ag["sandbox"], bool)
        # All-default config → only the always-on remote control.
        assert ag["computed_flags"] == "--remote-control"

    def test_grok_block_shape(self, webapp_client):
        client, _, _ = webapp_client
        gk = client.get("/api/config").json()["grok"]
        assert set(gk) == {
            "effort",
            "permission_mode",
            "efforts_available",
            "permission_modes_available",
            "computed_flags",
        }
        assert isinstance(gk["efforts_available"], list) and gk["efforts_available"]
        # Default config → high reasoning + auto permission (guard rails
        # intact), the same defaults every other agent's block carries.
        assert gk["effort"] == "high"
        assert gk["permission_mode"] == "auto"
        assert gk["computed_flags"] == "--permission-mode auto --reasoning-effort high"

    def test_board_dispatch_models_offer_grok_only_when_installed(
        self, webapp_client, monkeypatch
    ):
        client, _, _ = webapp_client
        from app.webapp.routers.settings import config as config_router

        monkeypatch.setattr(config_router, "is_installed", lambda _: True)
        body = client.get("/api/config").json()
        assert body["board_dispatch_models"]["grok"] == [
            {"value": "grok-4.7", "label": "4.7", "available": True, "efforts": []}
        ]

        monkeypatch.setattr(config_router, "is_installed", lambda _: False)
        body = client.get("/api/config").json()
        assert body["board_dispatch_models"] == {"grok": []}

    def test_grok_stays_out_of_the_shared_model_catalog(self, webapp_client, monkeypatch):
        """The Coding tab and Life OS read ``model_catalog``; Grok is Board-only."""
        client, _, _ = webapp_client
        from app.webapp.routers.settings import config as config_router

        monkeypatch.setattr(config_router, "is_installed", lambda _: True)
        catalog = client.get("/api/config").json()["model_catalog"]
        assert set(catalog) == {"claude", "codex", "antigravity"}
        assert not [
            item for items in catalog.values() for item in items
            if "grok" in item["value"]
        ]

    def test_antigravity_catalog_is_read_from_the_cli(self, webapp_client, monkeypatch):
        """The Coding picker and the preset form offer the families `agy models`
        lists, each with the efforts it offers; none while agy is absent."""
        client, _, _ = webapp_client
        from app.webapp.routers.settings import config as config_router

        monkeypatch.setattr(config_router, "is_installed", lambda _: True)
        client.portal.call(config_router.ANTIGRAVITY_MODELS.warm)  # the lifespan's fill
        rows = client.get("/api/config").json()["model_catalog"]["antigravity"]
        neon = next(row for row in rows if row["value"] == "gemini-4-neon")
        assert neon["label"] == "Gemini 4 Neon"
        assert neon["efforts"] == ["low", "high", "xhigh"]
        monkeypatch.setattr(config_router, "is_installed", lambda _: False)
        assert client.get("/api/config").json()["model_catalog"]["antigravity"] == []

    def test_an_expired_model_list_is_served_at_once_and_read_once_behind(
        self, webapp_client, monkeypatch
    ):
        """`agy models` goes to the network: the route answers with the last list
        however old, and any number of requests share one read behind it."""
        client, _, _ = webapp_client
        from app.webapp.routers.settings import config as config_router
        from src.launching import agy_models

        def get():
            body = client.get("/api/config").json()
            rows = body["model_catalog"]["antigravity"]
            return [row["value"] for row in rows if row["available"]], body["antigravity_models_reading"]

        monkeypatch.setattr(config_router, "is_installed", lambda _: True)
        release, reads = threading.Event(), []

        def slow_read():
            reads.append(1)
            release.wait(10)
            return agy_models.parse_models("gemini-4-neon-high\tGemini 4 Neon (High)\n")

        snapshot = config_router.ANTIGRAVITY_MODELS
        client.portal.call(snapshot.warm)
        monkeypatch.setattr(agy_models, "_read", slow_read)
        monkeypatch.setattr(snapshot, "max_age_s", 0.0)  # expired
        monkeypatch.setattr(snapshot, "tick_s", 0.0)
        monkeypatch.setattr(snapshot, "stale_after_s", 0.0)
        try:
            for _ in range(2):  # both answered while the one read is still blocked
                values, reading = get()
                assert values == ["gemini-4-neon", "gemini-pro-orchestrator-neon"]
                assert reading["state"] == "stale"
            assert not release.is_set() and len(reads) == 1
        finally:
            release.set()
        monkeypatch.setattr(snapshot, "max_age_s", 600.0)
        deadline = time.monotonic() + 5
        while get()[0] != ["gemini-4-neon"]:
            assert time.monotonic() < deadline, "the refreshed list never arrived"
        assert len(reads) == 1

    def test_codex_block_shape(self, webapp_client):
        client, _, _ = webapp_client
        body = client.get("/api/config").json()
        cx = body["codex"]
        assert set(cx) == {
            "model",
            "effort",
            "model_efforts",
            "models_available",
            "permission_mode",
            "efforts_available",
            "permission_modes_available",
            "computed_flags",
        }
        assert isinstance(cx["efforts_available"], list) and cx["efforts_available"]
        # Default config → high reasoning + auto permission (sandboxed,
        # no prompts): the safe autopilot, not the all-bypass switch.
        assert cx["effort"] == "xhigh"
        assert cx["model"] == "gpt-6-luna"
        assert cx["permission_mode"] == "auto"
        assert "--ask-for-approval never" in cx["computed_flags"]
        assert "--sandbox workspace-write" in cx["computed_flags"]
        assert "model_reasoning_effort=xhigh" in cx["computed_flags"]
        assert "--model gpt-6-luna" in cx["computed_flags"]
        astra = next(m for m in cx["models_available"] if m["label"] == "Astra")
        assert astra["available"] is True

    def test_copilot_block_shape(self, webapp_client):
        client, _, _ = webapp_client
        body = client.get("/api/config").json()
        cp = body["copilot"]
        # No model/models_available (issue #1017): the launcher sends no
        # --model for Copilot, so the block carries only the allow-all
        # toggle and the flags it composes.
        assert set(cp) == {"skip_permissions", "computed_flags"}
        assert isinstance(cp["skip_permissions"], bool)
        # Default config → the CLI is launched bare.
        assert cp["computed_flags"] == ""

    def test_pi_block_shape(self, webapp_client):
        client, _, _ = webapp_client
        body = client.get("/api/config").json()
        pi = body["pi"]
        assert set(pi) == {
            "model",
            "effort",
            "model_efforts",
            "default_effort",
            "trust_mode",
            "models_available",
            "efforts_available",
            "trust_modes_available",
            "computed_flags",
        }
        assert (pi["effort"], pi["default_effort"], pi["model_efforts"]) == ("high", "high", {})
        # The catalog includes every current subscription-safe family and an
        # honestly disabled Astra rollout entry.
        assert isinstance(pi["models_available"], list) and pi["models_available"]
        values = [m["value"] for m in pi["models_available"]]
        labels = [m["label"] for m in pi["models_available"]]
        assert pi["model"] in values
        assert labels == ["Opus", "Sonnet", "Fable", "Luna", "Terra", "Sol", "Astra"]
        assert pi["effort"] in pi["efforts_available"]
        assert pi["trust_mode"] in pi["trust_modes_available"]
        # Default config → Opus on the claude-agent-sdk subscription path,
        # high thinking, project trust on. Explicit provider/model always —
        # never bare, never the native billing provider.
        assert pi["computed_flags"] == (
            "--provider claude-agent-sdk --model claude-agent-sdk/claude-opus-5 "
            "--thinking high --approve"
        )


class TestBootAutostart:
    """POST /api/settings/boot-autostart — issue #456 part 1/2."""

    def test_enable_then_get_config_reflects_it(
        self, webapp_client, _isolated_startup_dir
    ):
        client, _, _ = webapp_client
        resp = client.post(
            "/api/settings/boot-autostart", json={"enabled": True}
        )
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "boot_autostart_enabled": True}
        assert client.get("/api/config").json()["boot_autostart_enabled"] is True
        assert (
            _isolated_startup_dir / boot_autostart_mod.STARTUP_BAT_NAME
        ).is_file()

    def test_disable_removes_it(self, webapp_client, _isolated_startup_dir):
        client, _, _ = webapp_client
        client.post("/api/settings/boot-autostart", json={"enabled": True})
        resp = client.post(
            "/api/settings/boot-autostart", json={"enabled": False}
        )
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "boot_autostart_enabled": False}
        assert client.get("/api/config").json()["boot_autostart_enabled"] is False
        assert not (
            _isolated_startup_dir / boot_autostart_mod.STARTUP_BAT_NAME
        ).exists()

    def test_disable_when_never_enabled_is_a_noop(
        self, webapp_client, _isolated_startup_dir
    ):
        client, _, _ = webapp_client
        resp = client.post(
            "/api/settings/boot-autostart", json={"enabled": False}
        )
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "boot_autostart_enabled": False}


class TestRemotePowerGuard:
    """POST /api/settings/remote-power-guard and its /api/config block."""

    def test_config_reports_live_state_and_commands(self, webapp_client, fake_guard):
        client, _, _ = webapp_client
        fake_guard["enabled"], fake_guard["no_close"] = None, None
        block = client.get("/api/config").json()["remote_power_guard"]
        assert block["state"] == "unknown"
        assert block["no_close"] is None
        assert block["command_enable"].endswith("remote_power_guard enable")
        assert block["command_disable"].endswith("remote_power_guard disable")

    @pytest.mark.parametrize("enabled, action", [(True, "enable"), (False, "disable")])
    def test_unelevated_returns_409_with_the_command(
        self, webapp_client, fake_guard, enabled, action
    ):
        client, _, _ = webapp_client
        resp = client.post("/api/settings/remote-power-guard", json={"enabled": enabled})
        assert resp.status_code == 409
        detail = resp.json()["detail"]
        assert detail["elevation_required"] is True
        assert detail["command"].endswith(f"remote_power_guard {action}")
        assert fake_guard["calls"] == [action]

    def test_elevated_enable_returns_the_new_state(self, webapp_client, fake_guard):
        client, _, _ = webapp_client
        fake_guard["elevated"] = True
        resp = client.post("/api/settings/remote-power-guard", json={"enabled": True})
        assert resp.status_code == 200
        assert resp.json()["remote_power_guard"]["state"] == "on"

    def test_other_failure_returns_400(self, webapp_client, fake_guard, monkeypatch):
        import src.remote_power_guard as guard_mod

        def broken() -> None:
            raise OSError("registered but reading it back did not find it")

        monkeypatch.setattr(guard_mod, "enable", broken)
        client, _, _ = webapp_client
        resp = client.post("/api/settings/remote-power-guard", json={"enabled": True})
        assert resp.status_code == 400
        assert "reading it back" in resp.json()["detail"]


class TestLidKeepAwake:
    """POST /api/settings/lid-keep-awake and its /api/config block, with
    powercfg faked: no test changes a real power plan."""

    PLAN = "381b4222-f694-41f0-9685-ff5bb260df2e"

    @pytest.fixture
    def powercfg(self, monkeypatch) -> dict:
        import subprocess

        import src.desktop.lid_keep_awake as lid_mod

        fake = {"values": [1, 2], "lid": True, "fail": False}

        def run(args):
            args = list(args)
            if fake["fail"]:
                return subprocess.CompletedProcess(args, 1, stdout="", stderr="denied")
            if args[0] == "/q":
                if not fake["lid"]:
                    return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
                ac, dc = fake["values"]
                out = (f"Power Scheme GUID: {self.PLAN}  (Balanced)\n"
                       f"  Current AC Power Setting Index: 0x{ac:08x}\n"
                       f"  Current DC Power Setting Index: 0x{dc:08x}\n")
                return subprocess.CompletedProcess(args, 0, stdout=out, stderr="")
            if args[0] in ("/setacvalueindex", "/setdcvalueindex"):
                fake["values"][0 if args[0] == "/setacvalueindex" else 1] = int(args[-1])
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        monkeypatch.setattr(lid_mod, "_run_powercfg", run)
        return fake

    def test_config_reports_the_machine_state_after_an_outside_change(
        self, webapp_client, powercfg, monkeypatch
    ):
        client, _, _ = webapp_client
        from app.webapp.routers.settings import config as config_router

        monkeypatch.setattr(config_router.LID_KEEP_AWAKE, "tick_s", 0.0)

        def reaches(state):
            deadline = time.monotonic() + 5
            while client.get("/api/config").json()["lid_keep_awake"]["state"] != state:
                assert time.monotonic() < deadline, f"never read {state}"

        assert client.get("/api/config").json()["lid_keep_awake"] == {"state": "off", "reason": None}
        powercfg["values"] = [0, 0]
        reaches("on")
        powercfg["lid"] = False
        reaches("unsupported")
        powercfg["fail"] = True
        reaches("unknown")

    def test_turning_on_then_off_round_trips_the_values(self, webapp_client, powercfg):
        client, _, _ = webapp_client
        resp = client.post("/api/settings/lid-keep-awake", json={"enabled": True})
        assert resp.status_code == 200
        assert resp.json()["lid_keep_awake"]["state"] == "on"
        assert powercfg["values"] == [0, 0]
        assert client.get("/api/config").json()["lid_keep_awake"]["state"] == "on"
        resp = client.post("/api/settings/lid-keep-awake", json={"enabled": False})
        assert resp.json()["lid_keep_awake"]["state"] == "off"
        assert powercfg["values"] == [1, 2]

    def test_a_failure_is_a_400_with_the_plain_reason(self, webapp_client, powercfg):
        client, _, _ = webapp_client
        powercfg["fail"] = True
        resp = client.post("/api/settings/lid-keep-awake", json={"enabled": True})
        assert resp.status_code == 400
        assert resp.json()["detail"] == "Windows power settings refused the request."

    def test_a_slow_powercfg_does_not_hold_the_config_read(
        self, webapp_client, powercfg, monkeypatch
    ):
        client, _, _ = webapp_client
        import src.desktop.lid_keep_awake as lid_mod
        from app.webapp.routers.settings import config as config_router

        assert client.get("/api/config").json()["lid_keep_awake"]["state"] == "off"
        release, real_run = threading.Event(), lid_mod._run_powercfg

        def slow_run(args):
            release.wait(10)
            return real_run(args)

        monkeypatch.setattr(lid_mod, "_run_powercfg", slow_run)
        monkeypatch.setattr(config_router.LID_KEEP_AWAKE, "tick_s", 0.0)
        try:
            assert client.get("/api/config").json()["lid_keep_awake"]["state"] == "off"
            assert not release.is_set()
        finally:
            release.set()

    def test_a_pc_with_no_lid_is_a_400_not_a_silent_ok(self, webapp_client, powercfg):
        client, _, _ = webapp_client
        powercfg["lid"] = False
        resp = client.post("/api/settings/lid-keep-awake", json={"enabled": True})
        assert resp.status_code == 400
        assert "no lid" in resp.json()["detail"]


class TestOutboxScratchRoots:
    """Settings' Chat file folders (#1748): POST /api/config checks each
    folder on write; the loader stays lenient about one that has gone."""

    def _post(self, client, roots):
        return client.post("/api/config", json={"outbox_scratch_roots": roots})

    @pytest.mark.windows_only
    def test_round_trips_as_typed_and_reaches_disk(self, webapp_client, tmp_path, monkeypatch):
        from src.webapp_config import load_webapp_config

        client, app, _ = webapp_client
        drop = tmp_path / "Drop"
        drop.mkdir()
        monkeypatch.setenv("OUTBOX_TEST_BASE", str(tmp_path))
        typed = ["  %OUTBOX_TEST_BASE%/Drop  ", str(drop / ".." / "Drop")]
        # The two spellings are the same folder: a duplicate, refused.
        assert self._post(client, typed).status_code == 400
        resp = self._post(client, [typed[0], "  "])
        assert resp.status_code == 200
        # The typed text is stored (trimmed, %VAR% kept), never the resolved path.
        assert app.state.webapp_config.outbox_scratch_roots == ["%OUTBOX_TEST_BASE%/Drop"]
        assert client.get("/api/config").json()["outbox_scratch_roots"] == ["%OUTBOX_TEST_BASE%/Drop"]
        assert load_webapp_config(apply_env_override=False).outbox_scratch_roots == [
            "%OUTBOX_TEST_BASE%/Drop"
        ]

    def test_default_is_in_the_get_payload(self, webapp_client):
        client, _, _ = webapp_client
        assert client.get("/api/config").json()["outbox_scratch_roots"] == ["%TEMP%/claude"]

    @pytest.mark.parametrize(
        "bad, message",
        [
            (r"\\host\share", "network and device"),
            ("//host/share", "network and device"),
            (r"\\?\C:\x", "network and device"),
            ("{drive_root}", "whole drive"),
            ("{missing}", "does not exist"),
            ("{a_file}", "file, not a folder"),
        ],
    )
    def test_a_bad_entry_is_refused_in_its_own_words_and_saves_nothing(
        self, webapp_client, tmp_path, bad, message
    ):
        client, app, _ = webapp_client
        good = tmp_path / "good"
        good.mkdir()
        a_file = tmp_path / "plain.txt"
        a_file.write_text("x", encoding="utf-8")
        assert self._post(client, [str(good)]).status_code == 200
        bad = bad.format(
            drive_root=Path(tmp_path.anchor), missing=tmp_path / "gone", a_file=a_file
        )
        resp = self._post(client, [str(good), bad])
        assert resp.status_code == 400
        assert message in resp.json()["detail"]
        assert app.state.webapp_config.outbox_scratch_roots == [str(good)]

    @pytest.mark.windows_only
    def test_a_duplicate_is_refused_by_case_and_separator(self, webapp_client, tmp_path):
        client, app, _ = webapp_client
        folder = tmp_path / "Dup"
        folder.mkdir()
        resp = self._post(client, [str(folder), str(folder).upper().replace("\\", "/")])
        assert resp.status_code == 400
        assert "already in the list" in resp.json()["detail"]

    def test_at_least_one_folder_must_stay(self, webapp_client, tmp_path):
        client, app, _ = webapp_client
        for empty in ([], ["", "   "]):
            resp = self._post(client, empty)
            assert resp.status_code == 400
            assert "at least one folder" in resp.json()["detail"]
        assert app.state.webapp_config.outbox_scratch_roots == ["%TEMP%/claude"]

    @pytest.mark.parametrize("body", ["a-string", {"a": 1}, None, 5, [1, 2], [["x"]]])
    def test_a_non_list_of_strings_never_reaches_the_config(self, webapp_client, body):
        client, app, _ = webapp_client
        assert self._post(client, body).status_code == 400
        assert app.state.webapp_config.outbox_scratch_roots == ["%TEMP%/claude"]

    def test_a_since_deleted_folder_still_loads_and_other_settings_still_save(
        self, webapp_client, tmp_path
    ):
        import shutil

        client, app, _ = webapp_client
        folder = tmp_path / "soon-gone"
        folder.mkdir()
        assert self._post(client, [str(folder)]).status_code == 200
        shutil.rmtree(folder)
        # The write-time rules are the router's: load, and an unrelated save,
        # must not trip over the missing folder.
        resp = client.post("/api/config", json={"claude_verbose": False})
        assert resp.status_code == 200
        assert app.state.webapp_config.outbox_scratch_roots == [str(folder)]

    def test_a_stored_folder_that_has_gone_does_not_block_editing_the_others(
        self, webapp_client, tmp_path
    ):
        import shutil

        client, app, _ = webapp_client
        a, b = tmp_path / "a", tmp_path / "b"
        a.mkdir()
        b.mkdir()
        assert self._post(client, [str(a), str(b)]).status_code == 200
        shutil.rmtree(a)
        # Removing b keeps the gone a; only a NEW entry is checked.
        assert self._post(client, [str(a)]).status_code == 200
        fresh = tmp_path / "c"
        fresh.mkdir()
        assert self._post(client, [str(a), str(fresh)]).status_code == 200
        assert self._post(client, [str(a), str(tmp_path / "never")]).status_code == 400

    def test_adding_a_stored_folder_again_is_a_duplicate(self, webapp_client, tmp_path):
        client, app, _ = webapp_client
        folder = tmp_path / "once"
        folder.mkdir()
        assert self._post(client, [str(folder)]).status_code == 200
        resp = self._post(client, [str(folder), str(folder)])
        assert resp.status_code == 400
        assert "already in the list" in resp.json()["detail"]
        assert app.state.webapp_config.outbox_scratch_roots == [str(folder)]


class TestRemoteAccessLine:
    """Settings › Security › Remote access reads how the server was started to listen."""

    def test_an_unconfirmed_start_is_not_read_as_this_pc_only(self, webapp_client, monkeypatch):
        monkeypatch.delenv("LAUNCHER_BIND_STATE", raising=False)
        client, _, _ = webapp_client
        info = client.get("/api/config").json()["remote_access"]
        assert info["state"] == "unknown" and info["remote"] is False
        assert info["hint"].startswith("Not confirmed")

    @pytest.mark.parametrize(
        ("state", "remote", "hint"),
        [
            ("no-password", False, "Set a password to open this from your phone."),
            ("self-signed", True, "tap Proceed"),
            ("tailnet", True, "Reachable from your phone over HTTPS"),
            ("off", False, "this PC only"),
        ],
    )
    def test_the_state_the_launcher_recorded_is_the_one_shown(self, webapp_client, monkeypatch, state, remote, hint):
        monkeypatch.setenv("LAUNCHER_BIND_STATE", state)
        client, _, _ = webapp_client
        info = client.get("/api/config").json()["remote_access"]
        assert (info["state"], info["remote"]) == (state, remote)
        assert hint in info["hint"]
