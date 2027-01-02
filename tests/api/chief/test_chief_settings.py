"""The chief's settings: auto-compact threshold, model and worker cap."""

from __future__ import annotations

import pytest

from src.webapp_config import load_webapp_config


class TestChiefAutoCompactThreshold:
    """#1298: the chief's auto-compact threshold (fleet-config#1052), set in
    Settings through the ordinary /api/config save and read by
    ``chief_ops.py self-compact`` from GET /api/board/chief-settings. 0 is
    off; otherwise 10-90 percent; 30 when nothing is stored."""

    def test_endpoint_returns_the_default_when_nothing_is_stored(self, webapp_client):
        client, _, _ = webapp_client
        resp = client.get("/api/board/chief-settings")
        assert resp.status_code == 200
        assert resp.json() == {"auto_compact_threshold": 30}

    @pytest.mark.parametrize("value", [45, 10, 90, 0])
    def test_settings_save_persists_and_the_endpoint_reads_it(self, webapp_client, value):
        client, app, _ = webapp_client
        resp = client.post("/api/config", json={"chief_auto_compact_threshold": value})
        assert resp.status_code == 200, resp.text
        assert app.state.webapp_config.chief_auto_compact_threshold == value
        assert client.get("/api/config").json()["chief_auto_compact_threshold"] == value
        assert client.get("/api/board/chief-settings").json() == {"auto_compact_threshold": value}
        # Persisted to the config file, not just process state.
        from src.webapp_config import load_webapp_config
        assert load_webapp_config().chief_auto_compact_threshold == value

    @pytest.mark.parametrize("bad", [5, 9, 91, 100, -1])
    def test_out_of_range_is_rejected_with_a_clear_message(self, webapp_client, bad):
        client, app, _ = webapp_client
        resp = client.post("/api/config", json={"chief_auto_compact_threshold": bad})
        assert resp.status_code == 400
        detail = resp.json()["detail"]
        assert "chief_auto_compact_threshold" in detail and "0 (off)" in detail, detail
        assert "10" in detail and "90" in detail, detail
        assert app.state.webapp_config.chief_auto_compact_threshold == 30

    @pytest.mark.parametrize("bad", ["lots", None, 30.5, True])
    def test_a_non_integer_is_rejected(self, webapp_client, bad):
        client, _, _ = webapp_client
        resp = client.post("/api/config", json={"chief_auto_compact_threshold": bad})
        assert resp.status_code == 400
        assert "integer" in resp.json()["detail"]

    def test_endpoint_sits_behind_the_board_token(self, webapp_client):
        client, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        assert client.get("/api/board/chief-settings").status_code == 401
        ok = client.get(
            "/api/board/chief-settings", headers={"Authorization": "Bearer secret-token"}
        )
        assert ok.status_code == 200 and ok.json() == {"auto_compact_threshold": 30}


class TestChiefLaneCompactThreshold:
    """The lanes' compact threshold: saved through /api/config, read by
    fleet-config from the chief settings block. 0 is off, otherwise 1-99."""

    def test_the_chief_settings_return_the_default(self, webapp_client, _bypass_gate):
        client, _, _ = webapp_client
        got = client.get("/api/board/chief/settings").json()["settings"]
        assert got["chief_lane_compact_threshold"] == 30

    @pytest.mark.parametrize("value", [0, 1, 45, 99])
    def test_a_save_persists_and_the_chief_settings_return_it(
        self, webapp_client, _bypass_gate, value,
    ):
        client, _, _ = webapp_client
        resp = client.post("/api/config", json={"chief_lane_compact_threshold": value})
        assert resp.status_code == 200, resp.text
        assert client.get("/api/config").json()["chief_lane_compact_threshold"] == value
        got = client.get("/api/board/chief/settings").json()["settings"]
        assert got["chief_lane_compact_threshold"] == value
        assert load_webapp_config().chief_lane_compact_threshold == value

    @pytest.mark.parametrize("bad", [-1, 100, "30", None, 30.5, True])
    def test_a_bad_value_is_refused_and_nothing_changes(self, webapp_client, bad):
        client, app, _ = webapp_client
        resp = client.post("/api/config", json={"chief_lane_compact_threshold": bad})
        assert resp.status_code == 400
        assert "chief_lane_compact_threshold" in resp.json()["detail"]
        assert app.state.webapp_config.chief_lane_compact_threshold == 30


# The queue triggers as a fresh config serves them: every one off (#2871).
TRIGGERS_OFF = {
    "trigger_label": False, "trigger_label_name": "chief-queue", "trigger_ci": False,
    "trigger_schedule": False, "trigger_schedules": [],
}

# Today's hard-coded chief timings: the defaults must not change behaviour (#2619).
TODAY_TIMINGS = {
    "chief_rering_seconds": 60, "chief_reoffer_minutes": 15,
    "chief_hold_minutes": 10, "chief_stall_minutes": 45,
}

# No gate leaves this PC and two run at once until the owner says otherwise (#3465).
GATES_DEFAULT = {"gate_remote_mode": "off", "gate_hosts": [], "gate_env_hosts": [], "gate_max_local": 2}

# fleet-config's admission defaults; an absent key there means these (fleet-config#2593).
TODAY_ADMISSION = {
    "admission_heavy_max": 3, "admission_cpu_max_pct": 75, "admission_free_mem_min_gb": 4,
}


@pytest.fixture(autouse=True)
def _no_mac_premerge_host(monkeypatch):
    """A PC with a pre-merge Mac would otherwise list it in every answer."""
    monkeypatch.delenv("MAC_PREMERGE_HOST", raising=False)


class TestChiefSettings:

    def test_get_returns_defaults(self, webapp_client, _bypass_gate):
        client, _, _ = webapp_client
        resp = client.get("/api/board/chief/settings")
        assert resp.status_code == 200
        assert resp.json()["settings"] == {
            "model": "fable",
            "board_dispatch_model": "",
            "worker_cap": 3,
            "worker_cap_scope": "chief",
            "grokbot_enabled": True,
            "auto_drain": True,
            "chief_job_self_heal": False,
            "chief_weekly_proposals": False,
            "chief_ask_when_lane_free": False,
            "chief_autopilot": "off",
            "chief_lane_compact_threshold": 30,
            "chief_fallback_minutes": 30,
            **TODAY_TIMINGS,
            **TODAY_ADMISSION,
            **GATES_DEFAULT,
            **TRIGGERS_OFF,
        }

    @pytest.mark.parametrize("key", [
        "chief_job_self_heal", "chief_weekly_proposals", "chief_ask_when_lane_free",
    ])
    def test_automation_switches_follow_the_config_and_survive_a_put(
        self, webapp_client, _bypass_gate, key,
    ):
        """fleet-config reads each Automations switch from this block, so a
        Settings flip shows here at once and a chief PUT does not reset it."""
        client, _, _ = webapp_client
        assert client.post("/api/config", json={key: True}).status_code == 200
        assert client.get("/api/board/chief/settings").json()["settings"][key] is True
        resp = client.put("/api/board/chief/settings", json={"worker_cap": 4})
        assert resp.json()["settings"][key] is True

    def test_triggers_reach_the_chief_parsed(self, webapp_client, _bypass_gate):
        """fleet-config's drain reads the triggers here: switches as saved,
        schedule lines parsed so it never parses the text itself."""
        client, _, _ = webapp_client
        assert client.post("/api/config", json={
            "chief_trigger_label": True, "chief_trigger_label_name": " agent-ok ",
            "chief_trigger_schedules": ["MON 08:30 app-launcher#40  brief.md", "daily 09:00 fleet-config#7"],
        }).status_code == 200
        got = client.get("/api/board/chief/settings").json()["settings"]
        assert {k: got[k] for k in TRIGGERS_OFF} == {
            **TRIGGERS_OFF, "trigger_label": True, "trigger_label_name": "agent-ok",
            "trigger_schedules": [
                {"every": "mon", "at": "08:30", "ref": "app-launcher#40", "brief": "brief.md"},
                {"every": "daily", "at": "09:00", "ref": "fleet-config#7", "brief": ""},
            ],
        }

    def test_put_persists_and_reloads(self, webapp_client, _bypass_gate):
        client, app, _ = webapp_client
        resp = client.put(
            "/api/board/chief/settings",
            json={"model": "opus", "worker_cap": 5},
        )
        assert resp.status_code == 200
        assert resp.json()["settings"]["model"] == "opus"
        assert resp.json()["settings"]["worker_cap"] == 5
        assert app.state.webapp_config.chief_model == "opus"
        # Round-trips through the persisted file, not just process state.
        assert client.get(
            "/api/board/chief/settings"
        ).json()["settings"]["worker_cap"] == 5

    def test_worker_cap_scope_persists_and_survives_other_puts(self, webapp_client, _bypass_gate):
        client, app, _ = webapp_client
        resp = client.put("/api/board/chief/settings", json={"worker_cap_scope": "all"})
        assert resp.status_code == 200
        assert resp.json()["settings"]["worker_cap_scope"] == "all"
        assert app.state.webapp_config.chief_worker_cap_scope == "all"
        # A later PUT of another field leaves the scope alone, and the stored
        # value is what the loopback reader gets.
        client.put("/api/board/chief/settings", json={"worker_cap": 6})
        assert client.get(
            "/api/board/chief/settings"
        ).json()["settings"]["worker_cap_scope"] == "all"
        assert client.get("/api/config").json()["chief_worker_cap_scope"] == "all"
        resp = client.put("/api/board/chief/settings", json={"worker_cap_scope": "chief"})
        assert resp.json()["settings"]["worker_cap_scope"] == "chief"

    def test_gate_settings_save_reload_and_refuse_bad_values(self, webapp_client, _bypass_gate):
        client, _, _ = webapp_client
        saved = {
            "gate_remote_mode": "when-busy", "gate_max_local": 3,
            "gate_hosts": [{"alias": "box-a", "destination": "user@example"}],
        }
        assert client.put("/api/board/chief/settings", json=saved).status_code == 200
        got = client.get("/api/board/chief/settings").json()["settings"]
        assert {k: got[k] for k in saved} == saved
        assert load_webapp_config().gate_hosts == saved["gate_hosts"]
        host = saved["gate_hosts"][0]
        for bad in (
            {"gate_remote_mode": "sometimes"}, {"gate_max_local": 0}, {"gate_max_local": "3"},
            {"gate_hosts": [host, host]},
            {"gate_hosts": [{"alias": "b", "destination": "-oProxyCommand=x"}]},
        ):
            assert client.put("/api/board/chief/settings", json=bad).status_code == 400, bad
        # A gate host is writable only behind the passkey-gated PUT.
        client.post("/api/config", json={"gate_hosts": []})
        assert load_webapp_config().gate_hosts == saved["gate_hosts"]

    def test_the_host_test_connects_only_to_a_listed_alias(
        self, webapp_client, _bypass_gate, monkeypatch,
    ):
        client, _, _ = webapp_client
        probed = []
        monkeypatch.setattr(
            "src.chief.gate_smoke.check_gate_host",
            lambda alias, destination, projects_dir: probed.append(destination)
            or {"result": "unknown", "detail": "x"},
        )
        url = "/api/board/chief/gate-hosts/test"
        assert client.post(url, json={"alias": "box-a"}).status_code == 404
        client.put("/api/board/chief/settings", json={
            "gate_hosts": [{"alias": "box-a", "destination": "user@example"}]})
        assert client.post(url, json={"alias": "box-a"}).json() == {
            "alias": "box-a", "result": "unknown", "detail": "x"}
        assert probed == ["user@example"]

        # The environment's Mac is listed and testable, its address never served.
        monkeypatch.setenv("MAC_PREMERGE_HOST", "runner@mac.example")
        listed = client.get("/api/board/chief/settings").json()["settings"]
        assert listed["gate_env_hosts"] == [{"alias": "mac", "source": "MAC_PREMERGE_HOST"}]
        assert "mac.example" not in str(listed)
        assert client.post(url, json={"alias": "mac"}).status_code == 200
        assert probed[-1] == "runner@mac.example"
        # A saved row of that name takes over.
        client.put("/api/board/chief/settings", json={
            "gate_hosts": [{"alias": "mac", "destination": "user@example"}]})
        assert client.get("/api/board/chief/settings").json()["settings"]["gate_env_hosts"] == []

    def test_grokbot_enabled_follows_the_config_switch(self, webapp_client, _bypass_gate):
        """The fleet-config grokbot readers poll this block over loopback, so
        a Settings flip (POST /api/config) must show here at once, and a
        chief PUT of other fields must not reset it."""
        client, _, _ = webapp_client
        assert client.post("/api/config", json={"grokbot_enabled": False}).status_code == 200
        assert client.get(
            "/api/board/chief/settings"
        ).json()["settings"]["grokbot_enabled"] is False
        resp = client.put("/api/board/chief/settings", json={"worker_cap": 4})
        assert resp.json()["settings"] == {
            "model": "fable",
            "board_dispatch_model": "",
            "worker_cap": 4,
            "worker_cap_scope": "chief",
            "grokbot_enabled": False,
            "auto_drain": True,
            "chief_job_self_heal": False,
            "chief_weekly_proposals": False,
            "chief_ask_when_lane_free": False,
            "chief_autopilot": "off",
            "chief_lane_compact_threshold": 30,
            "chief_fallback_minutes": 30,
            **TODAY_TIMINGS,
            **TODAY_ADMISSION,
            **GATES_DEFAULT,
            **TRIGGERS_OFF,
        }

    @pytest.mark.parametrize(("key", "low", "high"), [
        ("chief_rering_seconds", 30, 600), ("chief_reoffer_minutes", 10, 120),
        ("chief_hold_minutes", 5, 60), ("chief_stall_minutes", 15, 240),
        ("admission_heavy_max", 1, 20), ("admission_cpu_max_pct", 10, 100),
        ("admission_free_mem_min_gb", 1, 256),
    ])
    def test_numbers_are_stored_in_range_and_returned(
        self, webapp_client, _bypass_gate, key, low, high,
    ):
        """Settings > Chief > Timings (#2619) and Admission: each edge saves,
        persists and reaches the chief's block under the key fleet-config
        reads; anything else is a 400 that changes nothing."""
        client, app, _ = webapp_client
        for good in (low, high):
            assert client.post("/api/config", json={key: good}).status_code == 200
            assert client.get("/api/board/chief/settings").json()["settings"][key] == good
        from src.webapp_config import load_webapp_config
        assert getattr(load_webapp_config(), key) == high
        for bad in (low - 1, high + 1, "30", 20.5, True, None):
            resp = client.post("/api/config", json={key: bad})
            assert resp.status_code == 400 and key in resp.json()["detail"], bad
        assert client.get("/api/config").json()[key] == high

    def test_fallback_minutes_round_trip_and_are_whole_and_non_negative(
        self, webapp_client, _bypass_gate,
    ):
        """Settings > Chief > Fallback check saves through /api/config, and
        the chief reads it back from its settings block."""
        client, _, _ = webapp_client
        assert client.post("/api/config", json={"chief_fallback_minutes": 0}).status_code == 200
        assert client.get("/api/config").json()["chief_fallback_minutes"] == 0
        assert client.get(
            "/api/board/chief/settings"
        ).json()["settings"]["chief_fallback_minutes"] == 0
        for bad in (-1, "30", 2.5, True):
            assert client.post(
                "/api/config", json={"chief_fallback_minutes": bad}
            ).status_code == 400, bad

    def test_auto_drain_follows_the_config_switch(self, webapp_client, _bypass_gate):
        """A fresh config reports auto_drain true. Turning the switch off
        persists, and a later cap save does not turn it back on."""
        client, _, _ = webapp_client
        assert client.get(
            "/api/board/chief/settings"
        ).json()["settings"]["auto_drain"] is True
        assert client.post(
            "/api/config", json={"chief_auto_drain": False}
        ).status_code == 200
        assert client.get(
            "/api/board/chief/settings"
        ).json()["settings"]["auto_drain"] is False
        resp = client.put("/api/board/chief/settings", json={"worker_cap": 4})
        assert resp.json()["settings"]["auto_drain"] is False

    def test_autopilot_saves_a_known_mode_and_refuses_the_rest(self, webapp_client, _bypass_gate):
        """Off by default; a saved mode reaches the chief and the config file,
        and anything but off, dry-run or on is a 400 that stores nothing."""
        client, app, _ = webapp_client
        assert client.get("/api/config").json()["chief_autopilot"] == "off"
        assert client.post("/api/config", json={"chief_autopilot": "dry-run"}).status_code == 200
        assert app.state.webapp_config.chief_autopilot == "dry-run"
        assert load_webapp_config().chief_autopilot == "dry-run"
        assert client.get(
            "/api/board/chief/settings"
        ).json()["settings"]["chief_autopilot"] == "dry-run"
        for bad in ("yes", "", True, 1, None):
            assert client.post("/api/config", json={"chief_autopilot": bad}).status_code == 400, bad
        assert app.state.webapp_config.chief_autopilot == "dry-run"

    def test_put_ignores_unknown_keys(self, webapp_client, _bypass_gate):
        """#616: a stale client still sending the retired respawn keys must
        not error or resurrect them — they're simply not recognized patch
        keys, so a request carrying only those (plus nothing else valid)
        falls through to the generic empty-patch 400, same as any other
        unrecognized body."""
        client, _, _ = webapp_client
        resp = client.put(
            "/api/board/chief/settings",
            json={"respawn_enabled": False, "respawn_at": "06:30"},
        )
        assert resp.status_code == 400

    @pytest.mark.parametrize("bad", [
        {"model": "haiku"},
        {"model": "gpt5.6"},
        {"worker_cap": -1},
        {"worker_cap": 99},
        {"worker_cap": "lots"},
        {"worker_cap_scope": "everyone"},
        {"worker_cap_scope": ""},
        {},
    ])
    def test_put_rejects_bad_values(self, webapp_client, _bypass_gate, bad):
        client, _, _ = webapp_client
        assert client.put(
            "/api/board/chief/settings", json=bad
        ).status_code == 400

    def test_put_accepts_cap_zero_and_reads_it_back(self, webapp_client, _bypass_gate):
        """0 is the ad-hoc chief: it survives the save, a reload from disk and
        every read the Settings sheet and the /chief skill make."""
        client, _, _ = webapp_client
        resp = client.put("/api/board/chief/settings", json={"worker_cap": 0})
        assert resp.status_code == 200
        assert resp.json()["settings"]["worker_cap"] == 0
        assert load_webapp_config().chief_worker_cap == 0
        assert client.get(
            "/api/board/chief/settings"
        ).json()["settings"]["worker_cap"] == 0
        assert client.get("/api/config").json()["chief_worker_cap"] == 0

    def test_put_accepts_raised_ceiling(self, webapp_client, _bypass_gate):
        """#547: the ceiling was raised 8 -> 10 on direct request; 10 must
        now persist (it 400'd against the old ceiling) and 11 must still
        400 (the ceiling moved, it didn't disappear)."""
        client, _, _ = webapp_client
        resp = client.put(
            "/api/board/chief/settings", json={"worker_cap": 10}
        )
        assert resp.status_code == 200
        assert resp.json()["settings"]["worker_cap"] == 10
        assert client.put(
            "/api/board/chief/settings", json={"worker_cap": 11}
        ).status_code == 400


class TestChiefCapRaisedEvent:
    """Saving a higher worker cap (or freeing slots by switching the scope to
    the chief's own sessions) drops one cap-raised event in the chief mailbox;
    a lower or unchanged save drops nothing, and a failed write never fails
    the save."""

    @pytest.fixture
    def inbox(self, webapp_client, _bypass_gate, monkeypatch, tmp_path):
        from src import instance_role

        monkeypatch.setattr(
            instance_role, "canonical_instance", lambda *a, **k: (True, "canonical")
        )
        return tmp_path / "chief-inbox"

    @staticmethod
    def _events(inbox):
        import json

        return [json.loads(p.read_text("utf-8")) for p in sorted(inbox.glob("*.json"))]

    def test_a_higher_cap_writes_one_event_and_rings_the_doorbell(self, webapp_client, inbox):
        import time

        from app.webapp.chief_doorbell import count_pending

        client, _, _ = webapp_client
        assert client.put("/api/board/chief/settings", json={"worker_cap": 5}).status_code == 200
        (event,) = self._events(inbox)
        assert (event["kind"], event["event"], event["old"], event["new"]) == (
            "cap-raised", "CapRaised", 3, 5,
        )
        assert count_pending(inbox, int(time.time() * 1000)) == 1

    @pytest.mark.parametrize("cap", [3, 2])
    def test_an_unchanged_or_lower_cap_writes_nothing(self, webapp_client, inbox, cap):
        client, app, _ = webapp_client
        assert client.put("/api/board/chief/settings", json={"worker_cap": cap}).status_code == 200
        assert app.state.webapp_config.chief_worker_cap == cap
        assert self._events(inbox) == []

    def test_a_scope_switch_to_chief_writes_one_event(self, webapp_client, inbox):
        client, _, _ = webapp_client
        client.put("/api/board/chief/settings", json={"worker_cap_scope": "all"})
        assert self._events(inbox) == []
        client.put("/api/board/chief/settings", json={"worker_cap_scope": "chief"})
        (event,) = self._events(inbox)
        assert (event["old"], event["new"]) == (3, 3)

    def test_a_raised_admission_limit_writes_one_event_naming_it(
        self, webapp_client, inbox
    ):
        client, _, _ = webapp_client
        assert client.post("/api/config", json={"admission_heavy_max": 6}).status_code == 200
        (event,) = self._events(inbox)
        assert (event["kind"], event["limit"], event["old"], event["new"]) == (
            "cap-raised", "admission_heavy_max", 3, 6,
        )

    def test_a_failed_mailbox_write_does_not_fail_the_save(
        self, webapp_client, inbox, monkeypatch
    ):
        from src.chief.events import cap_raised

        def boom(*a, **k):
            raise OSError("disk full")

        monkeypatch.setattr(cap_raised, "publish_event", boom)
        client, app, _ = webapp_client
        resp = client.put("/api/board/chief/settings", json={"worker_cap": 6})
        assert resp.status_code == 200
        assert resp.json()["settings"]["worker_cap"] == 6
        assert app.state.webapp_config.chief_worker_cap == 6


def test_the_explainer_follows_a_saved_setting_without_a_restart(webapp_client):
    """#2843: Settings > Chief > How the chief works reads what was just saved."""
    client, _, _ = webapp_client

    def right_now() -> dict:
        resp = client.get("/api/config/chief-explainer")
        assert resp.status_code == 200, resp.text
        return {row["key"]: row["value"] for row in resp.json()["now"]}

    assert right_now()["chief_stall_minutes"] == 45
    assert client.post("/api/config", json={"chief_stall_minutes": 60}).status_code == 200
    assert right_now()["chief_stall_minutes"] == 60
