"""The web push watch: which plan changes and Your turn cards make a push."""

from __future__ import annotations

from app.webapp.web_push_watch import Watch


def _plan(waiting=(), queue=(), history=(), answered=()):
    return {"state": "ok", "waiting_on_roberto": list(waiting), "queue": list(queue), "history": list(history),  # term-name-exempt: the plan format's own field name
            "answered": list(answered)}


def test_each_unanswered_question_is_an_event_keyed_by_its_id():
    watch = Watch()
    events = watch.plan_events(_plan(
        waiting=[{"id": "q1", "ref": "my-app#66", "question": "add an e2e suite?"},
                 {"id": "q2", "question": "answered already"}],
        answered=["q2"],
    ))
    assert events == [("chief_question", "q1", "Board: the chief asks", "my-app#66: add an e2e suite?")]


def test_a_question_without_an_id_keeps_its_key_across_rewrites():
    first = Watch().plan_events(_plan(waiting=[{"question": "which one?"}]))
    second = Watch().plan_events(_plan(waiting=[{"text": "x", "question": "which one?"}]))
    assert first[0][1] == second[0][1]


def test_only_a_row_that_turns_merged_after_the_first_look_is_an_event():
    watch = Watch()
    building = {"repo": "my-app", "ref": "#7", "title": "fix it", "status": "building"}
    old = {"repo": "my-app", "ref": "#5", "title": "old", "status": "merged"}
    assert watch.plan_events(_plan(queue=[building], history=[old])) == []
    events = watch.plan_events(_plan(history=[old, {**building, "status": "merged"}]))
    assert events == [("lane_merged", "my-app#7", "Board: a lane merged", "my-app#7: fix it")]


def test_a_card_that_newly_lands_in_your_turn_is_an_event_once():
    watch = Watch()
    working = {"session_id": "s1", "status": "awaiting-input", "name": "lane",
               "summary": {"needs": "pick a model"}}
    assert watch.your_turn_events([working]) == []  # the first look only records
    late = {"session_id": "s2", "status": "stalled", "project": "my-app", "summary": None}
    assert watch.your_turn_events([working, late]) == [("s2", "Board: your session needs you", "my-app: stalled")]
    assert watch.your_turn_events([working, late]) == []
    # Leaving Your turn and coming back is a new event.
    watch.your_turn_events([working])
    assert len(watch.your_turn_events([working, late])) == 1


def test_an_unchanged_plan_file_is_not_read_again(tmp_path):
    watch = Watch()
    plan = tmp_path / "chief-plan.json"
    plan.write_text("{}", encoding="utf-8")
    assert watch.plan_changed(plan) is True
    assert watch.plan_changed(plan) is False
    plan.write_text('{"version": 1}', encoding="utf-8")
    assert watch.plan_changed(plan) is True
