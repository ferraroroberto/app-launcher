"""The Board's permission card: reading Claude Code's permission prompt off
the terminal screen, the key a tap turns into, the routes that read and
answer it, and which sessions get a card.

The screens are laid out as probed on Claude Code 2.1.336 (a 60-column PTY
with an ``ask`` rule for Bash) and as read back from earlier captures: a solid
rule, the title and body, the question, numbered options with ``❯`` on the
highlighted one, then the ``Esc to cancel`` footer. Keys, as probed: the
digit of "Yes" approves at once, the digit of "No" denies at once.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from src import board
from src.board.owner import owner_sessions
from src.session_view.screen import permission_prompt as perm
from tests._pc_trust import treat_testclient_as_pc
from tests.unit.board._support import (
    NOW,
    _bash_tool_use_line,
    _live,
    _state_row,
    _transcript_file,
)

RULE = "\u2500" * 60
DASH = "\u254c" * 60
CUR = "\u276f"

BODY = [
    " Bash command",
    " Run shell command",
    DASH,
    ' \u2502 python -c "print(11)"',
    DASH,
    " Rule Bash from command line arguments says to ask.",
    " /permissions to update rules",
]
TEXT = "\n".join(line[1:] if line.startswith(" ") else line for line in BODY[1:])


def _screen(
    options: Optional[List[str]] = None, *, body: Optional[List[str]] = None,
    question: str = " Do you want to proceed?", footer: str = " Esc to cancel \u00b7 Tab to amend",
    rule: bool = True, below: Optional[List[str]] = None,
) -> List[str]:
    return [
        "\u25cf Bash(python -c \"print(11)\")",
        "  \u23bf  Waiting\u2026",
        "",
        *([RULE] if rule else []),
        *(BODY if body is None else body),
        question,
        *(options if options is not None else [f" {CUR} 1. Yes", "   2. No"]),
        "",
        footer,
        "",
        *(below or []),
    ]


EDIT_THREE = [
    f" {CUR} 1. Yes",
    "   2. Yes, allow all edits during this session",
    "      (shift+tab)",
    "   3. No",
]


# ------------------------------------------------------------------ reading


def test_the_probed_prompt_reads_word_for_word():
    p = perm.parse_permission_prompt(_screen())
    assert p["recognised"] is True
    assert (p["title"], p["text"], p["question"]) == ("Bash command", TEXT, "Do you want to proceed?")
    assert p["options"] == [{"n": 1, "label": "Yes"}, {"n": 2, "label": "No"}]
    assert (p["cursor"], p["allow"]["n"], p["deny"]["n"]) == (1, 1, 2)


def test_a_three_option_edit_prompt_with_a_task_list_below():
    lines = _screen(
        EDIT_THREE, question=" Do you want to make this edit to store.py?",
        body=[" Edit file", " src\\db\\store.py"],
        below=["  5 tasks (0 done, 5 open)", "  \u25fb Add audit router"],
    )
    p = perm.parse_permission_prompt(lines)
    assert p["recognised"] is True and p["text"] == "src\\db\\store.py"
    assert p["options"][1]["label"] == "Yes, allow all edits during this session (shift+tab)"
    assert (p["allow"], p["deny"]) == ({"n": 1, "label": "Yes"}, {"n": 3, "label": "No"})


@pytest.mark.parametrize("lines,why", [
    (_screen(footer=" \u273d Working\u2026"), "no Esc to cancel footer under the options"),
    (_screen(rule=False), "the rule above it is off screen"),
    (_screen([f" {CUR} 1. Yes", "   2. Yes, and don't ask again"]), "no No option"),
    (_screen([f" {CUR} 1. Yes", "   3. No"]), "a gap in the numbering"),
    (_screen([f" {CUR} 1. Sure", "   2. No"]), "the first option is not Yes"),
])
def test_an_unfamiliar_prompt_is_up_but_not_recognised(lines, why):
    """Something is waiting, so the card says it needs you; nothing is
    offered to type."""
    p = perm.parse_permission_prompt(lines)
    assert p is not None and p["recognised"] is False, why
    assert p["allow"] is None and p["deny"] is None, why


@pytest.mark.parametrize("lines,why", [
    (["\u276f ", "", "  ? for shortcuts"], "the composer"),
    (_screen(["   1. Yes", "   2. No"]), "no highlight: prose, not a live picker"),
    ([" Would you like to proceed?", f" {CUR} 1. Yes, auto-accept edits"], "the plan picker"),
    ([" Do you want to proceed?", " I can do either."], "a question with no options"),
])
def test_no_prompt_is_none(lines, why):
    assert perm.parse_permission_prompt(lines) is None, why


# ------------------------------------------------------------------- keys


def _keys(prompt, answer="allow", option=1, label="Yes", title="Bash command", text=TEXT):
    return perm.answer_keys(prompt, answer, option, label, title, text)


def test_allow_and_deny_are_one_digit_each():
    p = perm.parse_permission_prompt(_screen(EDIT_THREE))
    assert _keys(p) == [("1", False)]
    assert _keys(p, "deny", 3, "No") == [("3", False)]


@pytest.mark.parametrize("prompt,kw,why", [
    (None, {}, "no prompt on screen"),
    ("unrecognised", {}, "a prompt the launcher can't read"),
    ("probed", {"text": "rm -rf build"}, "a different prompt with the same labels"),
    ("probed", {"title": "Edit file"}, "a different kind of prompt"),
    ("probed", {"answer": "deny", "option": 2, "label": "No, and tell Claude"}, "the label moved"),
    ("probed", {"option": 2}, "the digit no longer carries Yes"),
])
def test_a_tap_the_screen_no_longer_backs_builds_no_key(prompt, kw, why):
    lines = {"probed": _screen(), "unrecognised": _screen(rule=False)}.get(prompt)
    with pytest.raises(perm.PromptChanged):
        _keys(perm.parse_permission_prompt(lines) if lines else None, **kw)


@pytest.mark.parametrize("kw", [{"answer": "always"}, {"option": "1"}, {"option": True}])
def test_a_malformed_tap_is_a_value_error(kw):
    with pytest.raises(ValueError):
        _keys(perm.parse_permission_prompt(_screen()), **kw)


# ----------------------------------------------------------------- routes


def _host_session(kind: str = "pty", **extra) -> Dict[str, Any]:
    return {"session_id": "s1", "kind": kind, "agent": "claude", "alive": True,
            "rows": 40, "cols": 60, "project_dir": "<root>/proj", **extra}


@pytest.fixture
def prompt_client(webapp_client, monkeypatch, tmp_path):
    """The webapp with the gate bypassed, one live Claude PTY whose capture
    is written by ``show``, an empty chief registry (``managed``), and the
    PTY socket replaced by a recorder."""
    from app.webapp.routers.sessions import session_permission as router
    from app.webapp.routers.sessions import session_screen
    from src import audit

    treat_testclient_as_pc(monkeypatch)
    client, _, overrides = webapp_client
    session = overrides["session"]
    session.list_sessions.return_value = [_host_session()]
    capture = tmp_path / "s1.transcript"
    monkeypatch.setattr(audit, "transcript_path", lambda sid: capture)
    managed: Dict[str, Any] = {"ids": set()}
    monkeypatch.setattr(router, "managed_sids", lambda _path: managed["ids"])
    router._PROMPT_SEEN.clear()
    typed: List[Any] = []

    async def fake_pty(port, sid, keys):
        typed.append((sid, keys))

    monkeypatch.setattr(session_screen, "_type_into_pty", fake_pty)

    def show(lines=None):
        with capture.open("w", encoding="utf-8") as fh:
            fh.write("\r\n".join(lines if lines is not None else _screen()))

    return client, session, show, typed, managed


def _get(client):
    return client.get("/api/claude-code/sessions/s1/permission-prompt")


def _post(client, **kw):
    body = {"answer": "allow", "option": 1, "label": "Yes", "title": "Bash command", "text": TEXT, **kw}
    return client.post("/api/claude-code/sessions/s1/permission-answer", json=body)


def test_the_permission_routes_are_passkey_gated():
    from src.middleware import _terminal_guard_level
    for tail in ("permission-prompt", "permission-answer"):
        assert _terminal_guard_level(f"/api/claude-code/sessions/abc/{tail}") == "passkey"


def test_the_prompt_route_serves_the_prompt_as_the_screen_shows_it(prompt_client):
    client, session, show, _, _ = prompt_client
    assert _get(client).json()["reason"] == "no_screen"
    show()
    body = _get(client).json()
    assert body["showing"] is True and body["recognised"] is True and body["answerable"] is True
    assert (body["title"], body["text"], body["allow"]["label"], body["deny"]["label"]) == (
        "Bash command", TEXT, "Yes", "No")
    session.list_sessions.return_value = [_host_session(kind="remote")]
    assert _get(client).json()["reason"] == "detached"


def test_a_tap_types_one_digit_only_while_the_same_prompt_is_up(prompt_client):
    client, _, show, typed, _ = prompt_client
    show()
    r = _post(client)
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "delivered": "unconfirmed", "answer": "allow"}
    assert _post(client, answer="deny", option=2, label="No").status_code == 200
    r = _post(client, text="rm -rf build")
    assert r.status_code == 409 and "changed" in r.json()["detail"]
    show(["\u276f ", "", "  ? for shortcuts"])
    assert _post(client).status_code == 409
    assert typed == [("s1", [("1", False)]), ("s1", [("2", False)])]


def test_only_the_owners_own_session_is_answered(prompt_client):
    """A chief lane, the chief, or an unreadable chief registry: no prompt is
    served and nothing is typed."""
    client, session, show, typed, managed = prompt_client
    show()
    for live, ids in (
        (_host_session(), {"s1"}),
        (_host_session(label="chief"), set()),
        (_host_session(), None),
    ):
        session.list_sessions.return_value = [live]
        managed["ids"] = ids
        body = _get(client).json()
        assert body["showing"] is False and body["reason"] == "not_owner", live
        assert _post(client).status_code == 403
    assert typed == []


@pytest.mark.parametrize("ids", [set(), None])
def test_a_channel_sessions_prompt_is_served_and_answered(prompt_client, ids):
    """A channel session is answered like the owner's own, even when the
    chief's registry can't be read: its label says what it is."""
    client, session, show, typed, managed = prompt_client
    show()
    session.list_sessions.return_value = [_host_session(label="telegram:house")]
    managed["ids"] = ids
    assert _get(client).json()["showing"] is True
    assert _post(client).status_code == 200
    assert typed == [("s1", [("1", False)])]


def test_a_detached_session_is_refused_with_the_reason(prompt_client):
    client, session, _, typed, _ = prompt_client
    session.list_sessions.return_value = [_host_session(kind="remote")]
    r = _post(client)
    assert r.status_code == 409 and "PC console" in r.json()["detail"]
    assert typed == []


# ------------------------------------------------------------------ Board


@pytest.fixture
def prompt_screen(tmp_path: Path, monkeypatch):
    """Each live session's capture in ``tmp_path``; ``show(sid, lines)``."""
    from src import audit
    from src.board.live import sessions as board_sessions

    monkeypatch.setattr(audit, "transcript_path", lambda sid: tmp_path / f"{sid}.transcript")
    monkeypatch.setattr(board_sessions, "_PICKER_SCREEN_CACHE", {})

    def show(sid: str, lines: List[str]) -> None:
        (tmp_path / f"{sid}.transcript").write_text("\r\n".join(lines), encoding="utf-8")

    return show


def _waiting_on_bash(tmp_path: Path) -> dict:
    """A ``needs-you`` row with an ordinary Bash call pending: on its own,
    ``tool-pending``, since that is also what a long command looks like."""
    stamp = NOW - timedelta(minutes=3)
    row = _state_row("E:/x/y", status="needs-you", updated_min_ago=3)
    row["transcript_path"] = _transcript_file(
        tmp_path, stamp, _bash_tool_use_line(stamp, "toolu_ask", run_in_background=False) + "\n")
    return row


def test_a_prompt_on_screen_is_a_permission_decision_in_your_turn(tmp_path: Path, prompt_screen):
    live = _live("aaa", "E:/x/y", 30, rows=40, cols=60)
    cards = board.merge_sessions([live], {"t": _waiting_on_bash(tmp_path)}, now=NOW)
    assert cards[0]["status"] == "tool-pending"
    prompt_screen("aaa", _screen())
    cards = board.merge_sessions([live], {"t": _waiting_on_bash(tmp_path)}, now=NOW)
    assert (cards[0]["status"], cards[0]["decision"]) == ("awaiting-decision", "permission")
    assert [c["session_id"] for c in board.build_board(cards, {}, [])["your_turn"]] == ["aaa"]
    # An unfamiliar prompt still needs you; the card then offers Open session only.
    prompt_screen("aaa", _screen(rule=False))
    cards = board.merge_sessions([live], {"t": _waiting_on_bash(tmp_path)}, now=NOW)
    assert cards[0]["decision"] == "permission"


def test_a_detached_session_gets_no_permission_card(tmp_path: Path, prompt_screen):
    prompt_screen("aaa", _screen())
    live = _live("aaa", "E:/x/y", 30, kind="remote")
    cards = board.merge_sessions([live], {"t": _waiting_on_bash(tmp_path)}, now=NOW)
    assert (cards[0]["status"], cards[0]["decision"]) == ("tool-pending", None)


@pytest.mark.parametrize("card,managed,keeps", [
    ({"session_id": "a"}, set(), True),
    ({"session_id": "a"}, {"a"}, False),
    ({"session_id": "a"}, None, False),
    ({"session_id": "a", "label": "chief"}, set(), False),
    ({"session_id": "a", "kind": "pty", "name": "chief"}, set(), False),
    ({"session_id": "a", "label": "telegram:house"}, set(), True),
    ({"session_id": "a", "label": "telegram:house"}, None, True),
])
def test_only_the_owners_own_sessions_keep_the_card(card, managed, keeps):
    cards = [{**card, "status": "awaiting-decision", "decision": "permission"},
             {"session_id": "b", "decision": "plan"}]
    owner_sessions.keep_owner_permission_cards(cards, managed)
    assert cards[0]["decision"] == ("permission" if keeps else None)
    assert cards[0]["status"] == "awaiting-decision" and cards[1]["decision"] == "plan"


# ----------------------------------------- Claude Code 2.1.353's footer
# Captured from a throwaway session at 100 columns: lower case, the cancel
# hint last.
FOOTER_353 = " tab to amend \u00b7 ctrl+x r to report unwanted prompt \u00b7 esc to cancel"
OPTIONS_353 = [
    f" {CUR} 1. Yes",
    "   2. Yes, and always allow access to",
    "      the scratch folder from this",
    "      project",
    "   3. Yes, and switch to auto mode \u00b7 auto mode handles these prompts for you",
    "   4. No",
]


@pytest.mark.parametrize("footer", [
    FOOTER_353,
    # A phone width wraps the footer over rows; the cancel hint can be split.
    " tab to amend \u00b7 ctrl+x r to report unwanted prompt \u00b7 esc to\n cancel",
])
def test_the_lower_case_footer_is_recognised_and_still_approves_and_denies(footer):
    first, *wrapped = footer.split("\n")
    lines = _screen(OPTIONS_353, footer=first)
    at = lines.index(first)
    lines[at + 1:at + 1] = wrapped
    p = perm.parse_permission_prompt(lines)
    assert p["recognised"] is True
    assert (p["allow"], p["deny"]) == ({"n": 1, "label": "Yes"}, {"n": 4, "label": "No"})


def test_a_screen_whose_footer_says_nothing_of_cancel_is_still_not_recognised():
    p = perm.parse_permission_prompt(_screen(OPTIONS_353, footer=" tab to amend \u00b7 ctrl+x r to report unwanted prompt"))
    assert p["recognised"] is False
