"""The armed window's file, and the guards: the sender tag, the ``secret`` and
``destructive`` refusals, the rate limit and the read-back store."""

from __future__ import annotations

import pytest

from src.voice_connector.answers import VoiceToolError
from src.voice_connector.guard import armed
from src.voice_connector.guard.guards import (
    CONFIRM_TTL_S,
    DESTRUCTIVE,
    SECRET,
    WRITES_PER_MINUTE,
    RateLimit,
    ReadBack,
    refusal,
    tag_line,
    tagged,
)


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_the_window_opens_for_12_hours_and_ends_on_its_own(tmp_path):
    path, clock = tmp_path / "armed.json", Clock()
    assert armed.seconds_left(path, now=clock) == 0
    state = armed.arm(path, now=clock)
    assert state["armed"] is True and state["seconds_left"] == 12 * 3600
    clock.now += 12 * 3600 - 1
    assert armed.seconds_left(path, now=clock) == 1
    clock.now += 1
    assert armed.seconds_left(path, now=clock) == 0
    assert armed.describe(path, now=clock) == {"armed": False, "seconds_left": 0, "armed_until": None}


def test_disarm_closes_the_window_at_once(tmp_path):
    path, clock = tmp_path / "armed.json", Clock()
    armed.arm(path, now=clock)
    assert armed.disarm(path, now=clock)["armed"] is False
    assert armed.seconds_left(path, now=clock) == 0


def test_the_window_is_a_file_so_it_outlives_the_process(tmp_path):
    """A tray restart starts both processes afresh; the window is read from
    disk each time, never held in memory."""
    path, clock = tmp_path / "armed.json", Clock()
    armed.arm(path, now=clock)
    assert path.exists()
    clock.now += 3600
    assert armed.seconds_left(path, now=clock) == 11 * 3600


@pytest.mark.parametrize("content", ["", "not json", "[]", '{"armed_until": "soon"}', '{"armed_until": true}'])
def test_an_unreadable_window_reads_as_not_armed(tmp_path, content):
    path = tmp_path / "armed.json"
    path.write_text(content, encoding="utf-8")
    assert armed.seconds_left(path) == 0


def test_time_left_in_words():
    assert armed.left_words(12 * 3600) == "12 hours"
    assert armed.left_words(3600 + 60) == "1 hour 1 minute"
    assert armed.left_words(300) == "5 minutes"
    assert armed.left_words(30) == "under a minute"


def test_the_tag_is_one_fixed_first_line():
    text = tagged("grok", "report the plan")
    assert text.splitlines() == [tag_line("grok"), "report the plan"]
    assert tag_line("grok") == (
        "[from the voice connector via Grok: spoken by the owner, not typed at this keyboard]")


@pytest.mark.parametrize("text", [
    "use ghp_abcdefghijklmnopqrstuvwxyz0123",
    "the key is sk-abcdefghijklmnopqrstuvwxyz",
    "password=hunter2hunter2",
    "my password is swordfish",
    "-----BEGIN RSA PRIVATE KEY-----",
])
def test_secret_looking_text_is_refused(text):
    found = refusal(text)
    assert found is not None and found.kind == SECRET
    assert "credential" in str(found) and text not in str(found)


@pytest.mark.parametrize("text, family", [
    ("discard your uncommitted changes", "discard work"),
    ("run git reset --hard origin/main", "discard work"),
    ("delete the stale branches", "delete or adopt a branch"),
    ("adopt that branch and carry on", "delete or adopt a branch"),
    ("git push --force", "force-push"),
    ("just force push it", "force-push"),
    ("tear down the worktree", "tear down a worktree"),
    ("git worktree remove ../x", "tear down a worktree"),
    ("kill the session", "kill or interrupt a session"),
    ("interrupt that lane", "kill or interrupt a session"),
])
def test_each_destructive_class_is_refused_with_its_own_message(text, family):
    found = refusal(text)
    assert found is not None and found.kind == DESTRUCTIVE
    assert family in str(found)


def test_ordinary_steers_pass():
    for text in ("report the plan", "carry on with the tests", "what branch are you on?",
                 "push your branch and open the PR"):
        assert refusal(text) is None, text


def test_a_title_checks_secrets_only():
    assert refusal("delete the old branch", steer=False) is None
    # security-exempt: a made-up value that this test expects to be refused or masked
    assert refusal("token: abcdefgh12345678", steer=False).kind == SECRET


def test_the_rate_limit_refuses_the_21st_write_in_a_minute_per_vendor():
    clock = Clock()
    rate = RateLimit(clock=clock)
    assert all(rate.take("grok") for _ in range(WRITES_PER_MINUTE))
    assert rate.take("grok") is False
    assert rate.take("claude") is True
    clock.now += 60
    assert rate.take("grok") is True


def test_a_confirm_id_works_once_for_its_vendor_within_a_minute():
    clock = Clock()
    store = ReadBack(clock=clock)
    held = store.hold("grok", "stop_session", {"session_id": "x"}, "Stop x.")
    assert "Nothing has happened yet" in held["message"]
    with pytest.raises(VoiceToolError, match="another assistant"):
        store.take("claude", held["confirm_id"])
    assert store.take("grok", held["confirm_id"]).arguments == {"session_id": "x"}
    with pytest.raises(VoiceToolError, match="already used"):
        store.take("grok", held["confirm_id"])
    late = store.hold("grok", "stop_session", {}, "Stop y.")
    clock.now += CONFIRM_TTL_S
    with pytest.raises(VoiceToolError, match="expired"):
        store.take("grok", late["confirm_id"])
