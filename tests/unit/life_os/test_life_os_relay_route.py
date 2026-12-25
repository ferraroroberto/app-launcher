"""Cross-skill relay: a general bot reaches its allow-listed skills' chats, nobody else does.

Fictional profiles, skills, captures and sessions throughout. The search, the
spawn, the PTY write and the Board exchange are stubs.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.launching import channel_profiles
from src.life_os import relay_registry
from tests.api.life_os._life_os_support import OTHER_SID, RESUMABLE_SID
from tests.unit.life_os.test_life_os_relay import (  # noqa: F401
    PREFIX,
    _add_skill,
    _conversation_session,
    relay,
)

GENERAL = PREFIX.replace("/health/", "/general/")
HOUSE_SID = "5b2e9c14-7d08-4f3a-a6b1-3c9d0e8f7a21"
HOUSE_FILE = str(Path(".claude/skills/house/conversations/2026-09-02-0900-boiler.md"))


@pytest.fixture
def general(relay, life_os_client, tmp_path, monkeypatch):  # noqa: F811
    """A running ``general`` bot allow-listed for ``house``, not ``school-notes``."""
    from app.webapp.routers.life_os import life_os_relay, life_os_spawn

    _client, app, overrides = life_os_client
    root = overrides["life_os_dir"]
    _add_skill(root, "general", "2026-09-03-0900-misc.md", "0d7c1e52-11aa-4b0e-9c33-8e2f4a6b7c90")
    _add_skill(root, "house", Path(HOUSE_FILE).name, HOUSE_SID)
    rows = json.loads(app.state.channel_profiles_path.read_text(encoding="utf-8"))["profiles"]
    for profile, label, skill, extra in (
            ("general", "General", "general", {"relay": True, "cross_skill": ["house"]}),
            ("home-bot", "House", "house", {})):
        (tmp_path / f"tg-{profile}").mkdir()
        rows.append({"id": profile, "label": label, "skill": skill,
                     "state_dir": (tmp_path / f"tg-{profile}").as_posix(), **extra})
    relay.rows, relay.profiles_path = rows, app.state.channel_profiles_path
    _save(relay)
    profiles, problems = channel_profiles.load_channel_profiles(relay.profiles_path)
    assert problems == []
    settings = json.loads(Path(channel_profiles.write_channel_settings(
        next(p for p in profiles if p.id == "general"),
        relay_url="https://127.0.0.1:8445")).read_text(encoding="utf-8"))
    relay.general = {"X-Relay-Token": settings["env"][channel_profiles.RELAY_TOKEN_ENV]}
    relay.sessions.append({"session_id": "bot-g", "alive": True, "kind": "pty",
                           "label": "telegram:general", "name": "Telegram · General"})
    relay.hits, relay.searches, relay.search_reply = [], [], None

    async def fake_search(cfg, query, skill, limit):
        relay.searches.append((query, skill))
        return relay.search_reply or {"available": True, "results": relay.hits}

    def fake_spawn(project_dir, name, flags, port, kind, agent, rows=40, cols=120,
                   history_lines=None, label=""):
        sid = f"new-{len(relay.spawned) + 1}"
        relay.spawned.append(SimpleNamespace(flags=flags, kind=kind, label=label))
        # Live from now on, attached to whatever it resumed.
        relay.sessions.append({"session_id": sid, "alive": True, "kind": kind,
                               "name": "fictional", "flags": flags, "label": label})
        return {"session_id": sid, "kind": kind}

    monkeypatch.setattr(life_os_relay, "run_conversation_search", fake_search)
    monkeypatch.setattr(life_os_spawn, "spawn_claude_session", fake_spawn)
    monkeypatch.setattr(life_os_relay, "NEW_READY_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(life_os_relay, "NEW_READY_POLL_SECONDS", 0.01)
    return relay


def _save(relay, cross_skill=None):  # noqa: F811
    rows = [{**r, "cross_skill": cross_skill} if cross_skill and r["id"] == "general" else r
            for r in relay.rows]
    relay.profiles_path.write_text(json.dumps({"profiles": rows}), encoding="utf-8")


def _post(relay, tail, **body):  # noqa: F811
    return relay.client.post(f"{GENERAL}/{tail}", headers=relay.general, json=body)


def _route(relay, **body):  # noqa: F811
    resp = _post(relay, "route", **body)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _house(relay):  # noqa: F811
    return _route(relay, chat="c", skill="house", query="boiler")


def _state(resp) -> str:
    body = resp.json()
    return body["detail"]["state"] if "detail" in body else body["state"]


def _end(relay, sid):  # noqa: F811
    relay.sessions[:] = [s for s in relay.sessions if s["session_id"] != sid]


def _hit(tier=0):
    return {"path": HOUSE_FILE, "sid": HOUSE_SID, "title": "Boiler service", "tier": tier,
            "resumable": True}


class TestScope:
    def test_another_profile_cannot_steer_or_name_a_listed_skill(self, general):
        general.sessions.append(_conversation_session("house-1", HOUSE_SID))
        steer = general.client.post(f"{PREFIX}/steer", headers=general.headers,
                                    json={"session_id": "house-1", "data": "hi"})
        assert steer.status_code == 403 and _state(steer) == "not_this_skill"
        for tail in ("resume", "new", "route"):
            resp = general.client.post(f"{PREFIX}/{tail}", headers=general.headers,
                                       json={"skill": "house", "chat": "c", "query": "boiler"})
            assert resp.status_code == 403 and _state(resp) == "not_this_skill", tail
        general.send_input.assert_not_called()
        assert general.spawned == []

    def test_a_skill_outside_the_list_is_refused_everywhere(self, general):
        general.sessions.append(_conversation_session("school-1", OTHER_SID))
        general.sessions.append(_conversation_session("daily-1", RESUMABLE_SID))
        for sid in ("school-1", "daily-1"):
            assert _state(_post(general, "steer", session_id=sid, data="hi")) == "not_this_skill"
        for tail in ("resume", "new", "route"):
            for skill in ("school-notes", "no-such-skill", ["house"]):
                resp = _post(general, tail, skill=skill, chat="c", query="homework")
                assert resp.status_code == 403 and _state(resp) == "not_this_skill"
        find = general.client.get(f"{GENERAL}/conversations", headers=general.general,
                                  params={"skill": "school-notes"})
        assert _state(find) == "not_this_skill"
        general.send_input.assert_not_called()
        assert general.spawned == [] and general.searches == []

    def test_a_bot_session_stays_refused_on_a_listed_skills_conversation(self, general):
        general.sessions.append(_conversation_session("tg-h", HOUSE_SID, label="telegram:home-bot"))
        assert _state(_post(general, "steer", session_id="tg-h", data="hi")) == "not_this_skill"

    def test_find_resume_and_ask_a_listed_skill(self, general):
        found = general.client.get(f"{GENERAL}/conversations", headers=general.general,
                                   params={"skill": "house"}).json()
        assert [c["path"] for c in found["conversations"]] == [HOUSE_FILE]
        resumed = _post(general, "resume", skill="house", path=HOUSE_FILE, chat="c").json()
        assert resumed["state"] == "resumed" and resumed["skill_label"] == "House"
        sid = resumed["session_id"]
        assert _state(_post(general, "steer", session_id=sid, data="hi")) == "delivered"
        read = general.client.get(f"{GENERAL}/read", headers=general.general,
                                  params={"session_id": sid}).json()
        assert read["state"] == "reply" and read["skill_label"] == "House"

    def test_taking_the_skill_off_the_list_closes_the_door_at_once(self, general):
        sid = _post(general, "new", skill="house", chat="c").json()["session_id"]
        _save(general, cross_skill=["school-notes"])
        assert _state(_post(general, "steer", session_id=sid, data="hi")) == "not_this_skill"
        assert _state(_post(general, "route", chat="c")) == "not_this_skill"

    def test_cross_skill_is_a_problem_on_any_other_profile(self, tmp_path):
        row = {"id": "x", "skill": "house", "state_dir": tmp_path.as_posix()}
        path = tmp_path / "p.json"
        for extra in ({"cross_skill": ["health"]}, {"skill": "general", "cross_skill": "health"},
                      {"skill": "general", "cross_skill": ["health", 3]}):
            path.write_text(json.dumps({"profiles": [{**row, **extra}]}), encoding="utf-8")
            (profile,), problems = channel_profiles.load_channel_profiles(path)
            assert profile.cross_skill == () and "cross_skill" in problems[0]


class TestRoute:
    def test_reopens_the_best_title_match(self, general):
        general.hits = [_hit()]
        body = _house(general)
        assert body["state"] == "resumed" and body["conversation"] == HOUSE_FILE
        assert body["skill"] == "house" and body["skill_label"] == "House"
        assert general.searches == [("boiler", "house")]
        (spawn,) = general.spawned
        assert HOUSE_SID in spawn.flags and spawn.label == "relay:general"
        general.send_input.assert_not_called()

    @pytest.mark.parametrize("hits", [
        [], [_hit(tier=3)], [{**_hit(), "path": "elsewhere.md"}],
        [{k: v for k, v in _hit().items() if k != "tier"}],
    ])
    def test_nothing_that_fits_starts_a_new_conversation_of_that_skill(self, general, hits):
        general.hits = hits
        body = _house(general)
        assert body["state"] == "started"
        assert general.spawned[0].flags.rstrip().endswith("/house")
        (entry,) = relay_registry.entries("general", [body["session_id"]], chat="c")
        assert entry["skill"] == "house"

    def test_a_search_that_could_not_run_starts_nothing(self, general):
        general.search_reply = {"available": False, "reason": "search is down", "results": []}
        assert _house(general) == {"state": "unavailable", "reason": "search is down"}
        assert general.spawned == []

    def test_a_route_needs_a_chat_a_topic_and_a_thread(self, general):
        assert _state(_post(general, "route", skill="house", query="boiler")) == "refused"
        assert _state(_post(general, "route", chat="c", skill="house")) == "refused"
        assert _route(general, chat="c")["state"] == "none"
        assert general.spawned == []

    def test_a_follow_up_sticks_to_the_thread_and_another_chat_has_none(self, general):
        general.hits = [_hit()]
        first = _house(general)
        for body in ({"chat": "c"}, {"chat": "c", "skill": "house", "query": "something else"}):
            again = _route(general, **body)
            assert again["state"] == "already_open"
            assert again["session_id"] == first["session_id"]
        assert len(general.spawned) == 1 and len(general.searches) == 1
        assert _route(general, chat="other")["state"] == "none"
        status = general.client.get(f"{GENERAL}/status", headers=general.general,
                                    params={"chat": "c"}).json()
        assert status["thread_skill"] == "house"
        assert status["conversations"][0]["skill"] == "house"

    def test_a_follow_up_reopens_the_same_conversation_after_it_closed(self, general):
        general.hits = [_hit()]
        first = _house(general)
        _end(general, first["session_id"])
        body = _route(general, chat="c")
        assert body["state"] == "resumed" and body["conversation"] == HOUSE_FILE
        assert body["session_id"] != first["session_id"]

    def test_a_follow_up_to_a_thread_that_cannot_be_found_asks(self, general):
        _end(general, _house(general)["session_id"])
        assert _route(general, chat="c")["state"] == "none"
        assert len(general.spawned) == 1

    def test_a_thread_on_a_conversation_already_open_is_sticky_but_not_stoppable(self, general):
        general.sessions.append(_conversation_session("owner-1", HOUSE_SID))
        general.hits = [_hit()]
        first = _house(general)
        assert first["state"] == "opened" and first["session_id"] == "owner-1"
        assert _route(general, chat="c")["session_id"] == "owner-1"
        assert _state(_post(general, "stop", session_id="owner-1")) == "not_relay_owned"

    def test_a_re_route_leaves_the_first_thread_alone(self, general):
        _save(general, cross_skill=["house", "school-notes"])
        general.hits = [_hit()]
        house = _house(general)
        general.hits = []
        school = _route(general, chat="c", skill="school-notes", query="trip")
        assert school["state"] == "started" and school["skill"] == "school-notes"
        assert house["session_id"] in [s["session_id"] for s in general.sessions]
        general.send_input.assert_not_called()
        assert _route(general, chat="c")["session_id"] == school["session_id"]
        back = _house(general)
        assert back["state"] == "already_open" and back["session_id"] == house["session_id"]
        assert _route(general, chat="c")["session_id"] == house["session_id"]

    def test_a_new_threads_capture_is_bound_so_a_follow_up_can_reopen_it(self, general):
        started = _house(general)
        sess = next(s for s in general.sessions if s["session_id"] == started["session_id"])
        sess["flags"] = f"--resume {HOUSE_SID}"  # its first turn is captured
        bound = _route(general, chat="c")
        assert bound["state"] == "already_open" and bound["conversation"] == HOUSE_FILE
        _end(general, started["session_id"])
        assert _route(general, chat="c")["state"] == "resumed"
