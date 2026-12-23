"""Channel sessions (a Telegram bridge) by voice: listed and spoken of as
channel sessions, named by their profile, and answered and messaged like the
owner's own sessions, through the launcher's routes only. One shared layer
serves every voice vendor, so each vendor tag is checked on the send."""

from __future__ import annotations

import pytest

from src.voice_connector.answers import VoiceToolError
from src.voice_connector.guard.guards import tag_line
from src.voice_connector.standing.switches import VENDOR_LABELS
from src.voice_connector.tooling import prompt_answers, sessions, steering
from tests._voice_launcher import CHIEF_SID, LANE_SID, TWIN_SID, FakeLauncher, card, row

PROMPT = {"available": True, "showing": True, "recognised": True, "answerable": True, "reason": None,
          "title": "Bash command", "text": "git status", "question": "Do you want to proceed?",
          "options": [{"n": 1, "label": "Yes"}, {"n": 2, "label": "No"}],
          "allow": {"n": 1, "label": "Yes"}, "deny": {"n": 2, "label": "No"}}
CHANNEL_SID = TWIN_SID


@pytest.fixture
def launcher():
    f = FakeLauncher()
    f.sessions = [
        row(CHIEF_SID, label="chief", manual_title="Chief"),
        row(LANE_SID, manual_title="Lane"),
        row(CHANNEL_SID, label="telegram:house", live_title="Bridge chat"),
    ]
    f.cards = [card(CHIEF_SID, "idle"), card(LANE_SID, "working"),
               card(CHANNEL_SID, "awaiting-decision", decision="permission")]
    f.permissions[CHANNEL_SID] = dict(PROMPT)
    return f


def test_a_channel_session_is_listed_as_one(launcher):
    listed = {s["id"]: s for s in sessions.list_sessions(launcher.get)["sessions"]}
    channel = listed[CHANNEL_SID[:8]]
    assert channel["name"] == "the Telegram channel session house"
    assert (channel["channel"], channel["kind"]) == ("house", "Telegram channel session")
    assert "channel" not in listed[LANE_SID[:8]] and "kind" not in listed[LANE_SID[:8]]


@pytest.mark.parametrize("said", ["house", "House", "telegram house", "telegram:house",
                                  "the Telegram lane on house", "Telegram lane on house"])
def test_a_channel_session_is_named_by_its_profile(launcher, said):
    assert sessions.find(launcher.get, said).session_id == CHANNEL_SID


def test_a_profile_shared_with_another_session_name_is_never_guessed(launcher):
    launcher.sessions.append(row("9f9f9f9f-0000-1111-2222-333344445555", manual_title="house"))
    with pytest.raises(VoiceToolError, match="More than one session is called that"):
        sessions.find(launcher.get, "house")


def test_a_channel_permission_prompt_is_pending_and_labelled(launcher):
    (prompt,) = sessions.list_pending_prompts(launcher.get)["prompts"]
    assert prompt["kind"] == "permission" and prompt["channel"] == "house"
    assert prompt["name"] == "the Telegram channel session house"


def test_a_channel_permission_is_read_back_as_a_channel_then_sent_once(launcher):
    held = prompt_answers.permission_hold(launcher.get, "telegram house", "allow")
    assert "the Telegram channel session house" in held["summary"] and launcher.writes == []
    prompt_answers.permission_send(launcher.get, launcher.post, held["arguments"])
    ((path, body),) = launcher.writes
    assert path == f"/api/claude-code/sessions/{CHANNEL_SID}/permission-answer"
    assert (body["answer"], body["option"], body["label"]) == ("allow", 1, "Yes")


@pytest.mark.parametrize("vendor", sorted(VENDOR_LABELS))
def test_a_message_to_a_channel_session_goes_through_the_launcher_for_every_vendor(launcher, vendor):
    launcher.answers["input"] = (200, {"reason": "ok", "submit_state": "confirmed"})
    answer = steering.send_message(launcher.get, launcher.post, vendor, "house", "send Ana a status message")
    ((path, body),) = launcher.writes
    assert path == f"/api/claude-code/sessions/{CHANNEL_SID}/input"
    assert body["data"].splitlines()[0] == tag_line(vendor)
    assert answer["name"] == "the Telegram channel session house" and answer["delivery"] == "delivered"
