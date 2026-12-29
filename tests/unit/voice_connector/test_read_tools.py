"""The voice connector's read tools against a fake launcher: their shapes,
how a session or skill is named, the empty and error answers, and that no
tool asks for a route that changes anything."""

from __future__ import annotations

import pytest

from src.voice_connector.answers import (
    LAUNCHER_DOWN,
    SESSIONS_UNREADABLE,
    VoiceToolError,
)
from src.voice_connector.launcher import READ_ROUTES, LauncherUnreachable
from src.voice_connector.tooling import life_os, sessions
from tests._voice_launcher import CHIEF_SID, LANE_SID, TWIN_SID, FakeLauncher, card, row


@pytest.fixture
def launcher():
    fake = FakeLauncher()
    fake.sessions = [
        row(CHIEF_SID, label="chief", manual_title="Chief", board_status="idle"),
        row(LANE_SID, manual_title="Build the login page", project_dir="<root>/site"),
    ]
    fake.cards = [
        card(CHIEF_SID, "idle"),
        card(LANE_SID, "working", summary={"kind": "doing", "text": "Writing the form", "needs": None}),
    ]
    return fake


def test_list_sessions_shape(launcher):
    answer = sessions.list_sessions(launcher.get)
    assert answer["count"] == 2
    chief, lane = answer["sessions"]
    assert chief["id"] == CHIEF_SID[:8] and chief["chief"] is True and chief["status"] == "idle"
    assert lane == {
        "id": LANE_SID[:8], "name": "Build the login page", "project": "site", "agent": "claude",
        "model": "Opus", "status": "working", "needs_you": False, "summary": "Writing the form",
        "age": "2 minutes", "folder": "<root>/site",
    }
    assert "chief" not in lane


def test_list_sessions_says_when_the_list_is_stale(launcher):
    launcher.stale = True
    assert "out of date" in sessions.list_sessions(launcher.get)["message"]


LINK = "https://example.invalid/conversation/lane"


def test_list_sessions_gives_the_link_only_where_a_card_has_one(launcher):
    launcher.cards = [card(CHIEF_SID, "idle", web_url=""), card(LANE_SID, "working", web_url=LINK)]
    chief, lane = sessions.list_sessions(launcher.get)["sessions"]
    assert lane["link"] == LINK and "link" not in chief


def test_one_session_is_looked_up_with_its_link_and_folder(launcher):
    launcher.cards = [card(LANE_SID, "working", web_url=LINK)]
    assert sessions.find_session(launcher.get, LANE_SID[:8]) == {
        "session": LANE_SID[:8], "name": "Build the login page", "folder": "<root>/site", "link": LINK,
    }
    assert "link" not in sessions.find_session(launcher.get, "chief")


def test_an_unreadable_board_is_not_a_session_without_a_link(launcher):
    def fetch(path, *args, **kwargs):
        if path == sessions.BOARD:
            raise LauncherUnreachable("down")
        return launcher.get(path, *args, **kwargs)

    for answer in (sessions.list_sessions(fetch), sessions.find_session(fetch, "chief")):
        assert "not known" in answer["message"]


def test_no_sessions_is_a_sentence(launcher):
    launcher.sessions, launcher.cards = [], []
    answer = sessions.list_sessions(launcher.get)
    assert answer == {"count": 0, "sessions": [], "message": "No sessions are running."}


def test_session_host_down_is_not_an_empty_list(launcher):
    launcher.sessions, launcher.host_available = [], False
    with pytest.raises(VoiceToolError, match="cannot be read right now"):
        sessions.list_sessions(launcher.get)


@pytest.mark.parametrize("tool, args", [
    (sessions.list_sessions, ()),
    (sessions.list_pending_prompts, ()),
    (sessions.read_chief_plan, ()),
    (life_os.list_skills, ()),
    (life_os.list_conversations, ("journal",)),
    (life_os.search_conversations, ("holiday",)),
])
def test_launcher_down_is_a_distinct_error(launcher, tool, args):
    launcher.down = True
    with pytest.raises(VoiceToolError) as raised:
        tool(launcher.get, *args)
    assert str(raised.value) == LAUNCHER_DOWN
    assert LAUNCHER_DOWN != SESSIONS_UNREADABLE


@pytest.mark.parametrize("ref, expected", [
    ("chief", CHIEF_SID), ("CHIEF", CHIEF_SID), (LANE_SID[:8], LANE_SID),
    ("build the login page", LANE_SID), ("  Build  the login page ", LANE_SID),
])
def test_a_session_is_named_by_short_id_name_or_chief(launcher, ref, expected):
    assert sessions.find(launcher.get, ref).session_id == expected


def test_an_unknown_session_lists_the_candidates(launcher):
    with pytest.raises(VoiceToolError) as raised:
        sessions.find(launcher.get, "the payroll job")
    message = str(raised.value)
    assert "No session is called the payroll job" in message
    assert f"{LANE_SID[:8]} Build the login page" in message and CHIEF_SID[:8] in message


def test_an_ambiguous_name_lists_only_the_matches(launcher):
    launcher.sessions.append(row(TWIN_SID, manual_title="Build the login page"))
    with pytest.raises(VoiceToolError) as raised:
        sessions.find(launcher.get, "Build the login page")
    message = str(raised.value)
    assert "More than one session" in message
    assert LANE_SID[:8] in message and TWIN_SID[:8] in message and CHIEF_SID[:8] not in message


def test_an_ambiguous_short_id_is_refused(launcher):
    launcher.sessions.append(row(TWIN_SID, manual_title="Another"))
    with pytest.raises(VoiceToolError, match="More than one"):
        sessions.find(launcher.get, "1a2b")


def test_no_chief_running(launcher):
    launcher.sessions = launcher.sessions[1:]
    with pytest.raises(VoiceToolError, match="chief is not running"):
        sessions.find(launcher.get, "chief")


def test_pending_prompts_read_each_kind(launcher):
    launcher.sessions.append(row(TWIN_SID, manual_title="Payments"))
    launcher.cards = [
        card(CHIEF_SID, "idle"),
        card(LANE_SID, "awaiting-decision", decision="plan"),
        card(TWIN_SID, "awaiting-decision", decision="question",
             summary={"kind": "stopped", "text": None, "needs": "An answer: Which bank?"}),
    ]
    launcher.pickers[LANE_SID] = {
        "available": True, "showing": True, "plan": "Add a login form",
        "options": [{"n": 1, "label": "Yes, auto-accept"}, {"n": 2, "label": "No, keep planning"}],
    }
    launcher.chief_plan = {"state": "ok", "updated_at": "x", "lanes": [], "queue": [],
                           "waiting_on_roberto": [{"id": "q1", "question": "Ship it tonight?"},  # term-name-exempt: the plan format's own field name
                                                  {"id": "q2", "question": "Already answered"}],
                           "answered": ["q2"]}
    launcher.owner_items = [
        {"ref": "site#4", "title": "Try the form", "reason": "needs your phone", "mark": None},
        {"ref": "site#5", "title": "Snoozed", "reason": "", "mark": "later"},
    ]
    answer = sessions.list_pending_prompts(launcher.get)
    assert answer["prompts"] == [
        {"session": LANE_SID[:8], "name": "Build the login page", "kind": "plan",
         "text": "Add a login form", "detail": "Add a login form", "options": ["Yes, auto-accept", "No, keep planning"]},
        {"session": TWIN_SID[:8], "name": "Payments", "kind": "question", "text": "An answer: Which bank?",
         "questions": "unknown"},
    ]
    assert [q["summary"] for q in answer["chief_questions"]] == ["Ship it tonight?"]
    assert [c["summary"] for c in answer["owner_checks"]] == ["site#4: Try the form (needs your phone)"]


def test_pending_prompts_for_one_session_and_empty(launcher):
    answer = sessions.list_pending_prompts(launcher.get, LANE_SID[:8])
    assert answer == {"prompts": [], "session": LANE_SID[:8],
                      "message": "Nothing in Build the login page is waiting on you."}
    assert sessions.list_pending_prompts(launcher.get)["message"] == "Nothing is waiting on you."


def test_permission_prompt_is_read(launcher):
    launcher.cards[1] = card(LANE_SID, "awaiting-decision", decision="permission")
    launcher.permissions[LANE_SID] = {"available": True, "showing": True, "title": "Bash command",
                                      "question": "Do you want to proceed?",
                                      "options": [{"n": 1, "label": "Yes"}, {"n": 2, "label": "No"}]}
    prompt = sessions.list_pending_prompts(launcher.get)["prompts"][0]
    assert prompt["kind"] == "permission" and prompt["options"] == ["Yes", "No"]
    assert prompt["text"] == "Bash command Do you want to proceed?"


def test_chief_plan_lines(launcher):
    launcher.chief_plan = {
        "state": "ok", "updated_at": "x",
        "lanes": [{"repo": "site", "item": "#12", "status": "building"}],
        "queue": [{"repo": "site", "ref": "#13", "title": "Footer", "status": "next"}],
        "waiting_on_roberto": [{"question": "Merge now?"}], "answered": [],  # term-name-exempt: the plan format's own field name
    }
    assert sessions.read_chief_plan(launcher.get)["lines"] == [
        "Chief's queue: 1 queued, 0 in progress, 0 waiting on you, 0 parked.",
        "Lane: site #12, building", "Queued: site#13 Footer, next", "Question for you: Merge now?",
    ]
    launcher.chief_plan = {"state": "empty"}
    assert sessions.read_chief_plan(launcher.get) == {"lines": [], "message": "The chief's plan is empty."}
    launcher.chief_plan = {"state": "unreadable"}
    unread = sessions.read_chief_plan(launcher.get)
    assert "cannot be read" in unread["message"] and unread["questions"] == "unknown"


def _queue_row(number: int, status: str = "queued") -> dict:
    return {"repo": "site", "ref": f"#{number}", "title": f"Item {number}", "status": status}


def test_chief_plan_counts_the_whole_queue_and_pages_it(launcher):
    queue = [_queue_row(n, "merged") for n in range(100, 108)]
    queue += [_queue_row(200, "parked"), _queue_row(201, "waiting-roberto")]  # term-name-exempt: the plan format's own status name
    queue += [_queue_row(n) for n in range(1, 30)]
    launcher.chief_plan = {"state": "ok", "lanes": [], "queue": queue}

    first = sessions.read_chief_plan(launcher.get)
    second = sessions.read_chief_plan(launcher.get, 2)

    assert first["counts"] == {"queued": 29, "in_progress": 0, "waiting": 1, "parked": 1}
    queued = [line for answer in (first, second) for line in answer["lines"] if line.startswith("Queued: ")]
    assert queued == [f"Queued: site#{n} Item {n}" for n in range(1, 30)]
    assert "And 14 more queued: ask for page 2." in first["lines"]
    assert "Waiting on you: site#201 Item 201" in first["lines"]
    assert not any(line.startswith(("Waiting on you", "And ")) for line in second["lines"])
    assert "Backlog is not loaded" in first["message"]


def test_chief_plan_groups_rows_as_the_board_buckets_them(launcher):
    """The Board's stamp outranks a row's own status, so the spoken counts
    match the plan card; a finished row stays out whatever its bucket."""
    buckets = {1: "queued", 2: "waiting", 3: "in_progress", 4: "umbrella", 5: "queued", 6: "queued"}
    launcher.backlog = [{"repo": "site", "number": n, "bucket": b} for n, b in buckets.items()]
    launcher.chief_plan = {"state": "ok", "lanes": [], "queue": [
        _queue_row(1), _queue_row(2), _queue_row(3), _queue_row(4, "parked"),
        _queue_row(5, "merged"), _queue_row(6, "waiting-roberto"), _queue_row(1),  # term-name-exempt: the plan format's own status name
    ]}

    answer = sessions.read_chief_plan(launcher.get)

    assert answer["counts"] == {"queued": 1, "in_progress": 1, "waiting": 2, "parked": 1}
    assert [line for line in answer["lines"] if line.startswith("Queued: ")] == ["Queued: site#1 Item 1"]
    assert "message" not in answer


@pytest.fixture
def life(launcher):
    launcher.skills = [
        {"id": "journal", "name": "Journal", "last_used": "2026-12-10T08:00:00", "is_favorite": True,
         "has_conversations": True},
        {"id": "money", "name": "Money", "last_used": "2026-12-16T08:00:00", "is_favorite": False,
         "has_conversations": False},
    ]
    launcher.conversations = {"journal": [
        {"date": "2026-12-15", "title": "Sleep", "summary": "Went to bed late", "resumable": True,
         "sid": "a-long-conversation-id-never-spoken"},
    ], "money": []}
    return launcher


def test_skills_newest_first(life):
    answer = life_os.list_skills(life.get)
    assert [s["id"] for s in answer["skills"]] == ["money", "journal"]
    assert answer["skills"][1] == {"id": "journal", "name": "Journal", "last_used": "2026-12-10",
                                   "favorite": True, "has_conversations": True}


def test_conversations_by_skill_name(life):
    answer = life_os.list_conversations(life.get, "journal")
    assert answer == {"skill": "Journal", "conversations": [
        {"number": 1, "date": "2026-12-15", "title": "Sleep", "summary": "Went to bed late", "resumable": True}],
        "page": 1, "pages": 1, "total": 1}
    assert "a-long-conversation-id" not in str(answer)
    assert life_os.list_conversations(life.get, "Money")["message"] == "Money has no conversations yet."


def test_unknown_and_ambiguous_skill(life):
    with pytest.raises(VoiceToolError, match="No skill is called garden. The skills are: Journal; Money"):
        life_os.list_conversations(life.get, "garden")
    life.skills += [{"id": "notes-a", "name": "Notes"}, {"id": "notes-b", "name": "Notes"}]
    with pytest.raises(VoiceToolError, match="More than one skill is called that: Notes; Notes"):
        life_os.list_conversations(life.get, "notes")


def test_search(life):
    assert life_os.search_conversations(life.get, "bed")["message"] == "No conversation matches that."
    life.search_results = [{"skill": "journal", "date": "2026-12-15", "title": "Sleep", "snippet": "bed late"}]
    assert life_os.search_conversations(life.get, "bed") == {"results": [
        {"skill": "journal", "date": "2026-12-15", "title": "Sleep", "summary": "bed late"}]}
    assert life.calls[-1] == ("/api/life-os/conversations/search", {"q": "bed", "limit": 10})  # term-app-exempt: the Life OS API path


def test_life_os_unavailable(life):
    life.life_os_available = False
    with pytest.raises(VoiceToolError, match="not available"):
        life_os.list_skills(life.get)


def test_every_route_seen_is_a_read(life):
    """No tool asks for a route that changes a session: every path the fake
    saw is one of the client's GET-only read routes."""
    sessions.list_sessions(life.get)
    sessions.list_pending_prompts(life.get)
    sessions.read_chief_plan(life.get)
    life_os.list_skills(life.get)
    life_os.list_conversations(life.get, "journal")
    life_os.search_conversations(life.get, "x")
    assert life.paths
    for path in life.paths:
        assert any(p.match(path) for p in READ_ROUTES), path
        assert not path.endswith(("/input", "/answer", "/plan-answer", "/permission-answer", "/stop",
                                  "/launch", "/rename", "/model", "/resume", "/start", "/file"))
