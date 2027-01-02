"""The chief's fallback wake: what it reads, when it rings, and that 0 is off.

A fake clock throughout; no test talks to a session-host or types into a
session (the ring is a recording fake).
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.webapp import chief_fallback as fb
from app.webapp.chief_doorbell import CLAIM_STALE_MS, Observation, SkipLog
from app.webapp.chief_fallback import Facts, Fallback
from src.chief.lanes import startable
from src.webapp_settings.chief_admission import CHIEF_ADMISSION

NOW_MS = 1_800_000_000_000
MIN = 60.0
IDLE = dict(chief_sid="chief-sid", status="idle-finished", output_age=1.0)


def _touch(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}", encoding="utf-8")


def _cfg(tmp_path: Path, minutes: int = 30, **kw) -> SimpleNamespace:
    base = dict(
        chief_fallback_minutes=minutes, chief_worker_cap=3, chief_worker_cap_scope="chief",
        chief_inbox_dir=str(tmp_path / "inbox"), chief_plan_file=str(tmp_path / "plan.json"),
        chief_managed_file=str(tmp_path / "managed.json"), session_host_port=1,
        fleet_config_dir=str(tmp_path / "fleet"),
        **{name: spec.default for name, spec in CHIEF_ADMISSION.items()},
    )
    return SimpleNamespace(**{**base, **kw})


def _chief(dirty=False, **kw) -> Observation:
    return Observation(pending=None, dirty=dirty, **{**IDLE, **kw})


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class _Ring:
    def __init__(self) -> None:
        self.calls = []

    async def __call__(self, cfg, obs, why, *, log):
        self.calls.append(why)
        log.info("🔔 chief %s rang", why)
        return "ring"


# --- what it reads ---------------------------------------------------------


def test_oldest_pending_age_reads_publish_and_stale_claim_stamps(tmp_path):
    inbox = tmp_path / "inbox"
    assert fb.oldest_pending_age(inbox, NOW_MS) is None
    _touch(inbox / f"{NOW_MS - 5 * 60_000}-a.json")
    _touch(inbox / "no-stamp.json")
    _touch(inbox / ".event.x.tmp")
    _touch(inbox / ".claimed" / f"{NOW_MS - 60_000}-fresh.json")  # held, not pending
    assert fb.oldest_pending_age(inbox, NOW_MS) == 300.0
    _touch(inbox / ".claimed" / f"{NOW_MS - CLAIM_STALE_MS * 2}-stale.json")
    assert fb.oldest_pending_age(inbox, NOW_MS) == CLAIM_STALE_MS * 2 / 1000


def test_queued_rows_and_free_slots(tmp_path):
    cfg = _cfg(tmp_path)
    plan = Path(cfg.chief_plan_file)
    assert fb.queued_rows(plan) == 0
    plan.write_text(json.dumps({"version": 1, "queue": [
        {"repo": "r", "ref": "#1", "status": "queued"},
        {"repo": "r", "ref": "#2", "status": "building"},
        {"repo": "r", "ref": "#3", "status": "queued"},
    ]}), encoding="utf-8")
    assert fb.queued_rows(plan) == 2
    plan.write_text("not json", encoding="utf-8")
    assert fb.queued_rows(plan) is None

    cards = [
        {"session_id": "w1", "alive": True, "kind": "pty"},
        {"session_id": "mine", "alive": True, "kind": "pty"},  # owner's own, unmanaged
        {"session_id": "chief-sid", "alive": True, "kind": "pty", "label": "chief"},
        {"session_id": "tg", "alive": True, "kind": "pty", "label": "telegram:x"},
        {"session_id": "ext", "alive": None, "kind": "external"},
        {"session_id": "w2", "alive": False, "kind": "pty"},
    ]
    Path(cfg.chief_managed_file).write_text(json.dumps({"w1": {}, "w2": {}}), encoding="utf-8")
    assert fb.free_slots(cfg, cards, "chief-sid") == 2
    assert fb.free_slots(_cfg(tmp_path, chief_worker_cap_scope="all"), cards, "chief-sid") == 1
    Path(cfg.chief_managed_file).write_text("[]", encoding="utf-8")
    assert fb.free_slots(cfg, cards, "chief-sid") is None  # unreadable: unknown, never 3


# --- when it rings (fake clock) --------------------------------------------


async def test_missed_mail_rings_after_n_minutes_and_logs_the_reason(tmp_path, caplog):
    """The doorbell missed an event: nothing until it has waited N minutes,
    then one ring whose log line names why, then nothing for N minutes."""
    clock, ring, check, skips = _Clock(), _Ring(), Fallback(), SkipLog("fallback", fb.logger)
    facts = {"f": Facts(oldest_age=29 * MIN, queued=0, chief=_chief())}

    async def observe(cfg):
        return facts["f"]

    async def tick():
        return await fb.tick_once(_cfg(tmp_path), check, skips, now=clock,
                                  observe_fn=observe, ring_fn=ring)

    caplog.set_level(logging.INFO, logger=fb.logger.name)
    assert await tick() == "nothing waiting"
    facts["f"] = Facts(oldest_age=31 * MIN, queued=0, chief=_chief())
    assert await tick() == "ring"
    assert ring.calls == ["fallback (mailbox event waited 31 min)"]
    assert "mailbox event waited 31 min" in caplog.text
    clock.t += 29 * MIN
    assert await tick() == "rang within the last period"
    clock.t += 2 * MIN
    assert await tick() == "ring"
    assert len(ring.calls) == 2


def test_free_slots_with_queued_rows_ring_once():
    check = Fallback()
    facts = Facts(oldest_age=None, queued=2, free_slots=1, chief=_chief())
    assert check.decide(facts, 30, 0.0) == (
        "ring", "1 free slot(s) while 2 plan row(s) queued")
    assert check.decide(facts, 30, 10 * MIN)[0] == "rang within the last period"
    full = Facts(oldest_age=None, queued=2, free_slots=0, chief=_chief())
    assert Fallback().decide(full, 30, 0.0)[0] == "nothing waiting"


def test_cap_zero_has_no_free_slot_to_ring_about(tmp_path):
    for scope in ("chief", "all"):
        slots = fb.free_slots(
            _cfg(tmp_path, chief_worker_cap=0, chief_worker_cap_scope=scope), [], "chief-sid")
        assert slots == 0
        facts = Facts(oldest_age=None, queued=2, free_slots=slots, chief=_chief())
        assert Fallback().decide(facts, 30, 0.0) == ("nothing waiting", None)


def test_it_keeps_the_doorbell_safety():
    waiting = dict(oldest_age=40 * MIN, queued=0)
    assert Fallback().decide(Facts(**waiting, chief=_chief(status="working")), 30, 0.0)[0] \
        == "chief not idle (working)"
    assert Fallback().decide(Facts(**waiting, chief=_chief(dirty=True)), 30, 0.0)[0] \
        == "composer dirty"
    blocked = Observation(pending=None, blocked="no live chief")
    assert Fallback().decide(Facts(**waiting, chief=blocked), 30, 0.0)[0] == "no live chief"


def test_an_unknown_composer_holds_the_ring_for_n_minutes_then_rings_once():
    check = Fallback()
    facts = Facts(oldest_age=40 * MIN, queued=0, chief=_chief(dirty=None))
    assert check.decide(facts, 30, 0.0)[0] == "composer unknown"
    assert check.decide(facts, 30, 29 * MIN)[0] == "composer unknown"
    decision, why = check.decide(facts, 30, 30 * MIN)
    assert decision == "ring" and "composer unknown for 30 min" in why
    assert check.decide(facts, 30, 31 * MIN)[0] == "rang within the last period"


async def test_zero_turns_it_off(tmp_path):
    ring = _Ring()

    async def observe(cfg):  # pragma: no cover - must never run
        raise AssertionError("off must read nothing")

    decision = await fb.tick_once(_cfg(tmp_path, minutes=0), Fallback(), SkipLog(),
                                  observe_fn=observe, ring_fn=ring)
    assert decision == "off" and ring.calls == []
    assert fb.fallback_minutes(SimpleNamespace()) == 0  # a stub config is off too


async def test_observe_reads_no_sessions_while_nothing_waits(tmp_path, monkeypatch):
    async def no_chief(cfg, pending):  # pragma: no cover - must never run
        raise AssertionError("steady state must not read sessions")

    monkeypatch.setattr(fb.chief_doorbell, "read_chief", no_chief)
    facts = await fb.observe(_cfg(tmp_path))
    assert facts == Facts(oldest_age=None, queued=0)


# --- a lane parked at a turn end rings once per park ------------------------

EPOCH = 1_800_000_000.0


def _lane(sid="w1", age=31 * MIN):
    return fb.IdleLane(sid, EPOCH - age)


def _decide(check, lanes, now=0.0, **kw):
    facts = Facts(oldest_age=None, queued=0, chief=_chief(), idle_lanes=tuple(lanes), **kw)
    return check.decide(facts, 30, now, EPOCH)


def test_a_parked_lane_rings_once_and_rearms_on_a_newer_turn_end():
    check = Fallback()
    decision, why = _decide(check, [_lane()])
    assert decision == "ring" and why == "1 lane(s) idle at a turn end, longest 31 min"
    assert _decide(check, [_lane()], 10 * MIN)[0] == "rang within the last period"
    assert _decide(check, [_lane()], 31 * MIN)[0] == "nothing waiting"  # same park: not again
    assert _decide(check, [_lane(age=1 * MIN)], 32 * MIN)[1] is not None  # a newer turn end: re-armed
    assert _decide(check, [], 70 * MIN) == ("nothing waiting", None)


def test_a_lane_that_left_the_idle_list_rearms():
    check = Fallback()
    assert _decide(check, [_lane()])[0] == "ring"
    assert _decide(check, [], 31 * MIN)[0] == "nothing waiting"  # working again
    assert _decide(check, [_lane()], 62 * MIN)[0] == "ring"


def test_a_parked_lane_keeps_the_doorbell_safety():
    facts = Facts(oldest_age=None, queued=0, idle_lanes=(_lane(),), chief=_chief(status="working"))
    assert Fallback().decide(facts, 30, 0.0, EPOCH)[0] == "chief not idle (working)"
    check = Fallback()
    assert check.decide(facts, 30, 0.0, EPOCH)[0] == "chief not idle (working)"
    assert _decide(check, [_lane()], MIN)[0] == "ring"  # skipped, so not marked rung


def test_lane_turn_ends_reads_only_the_hook_marks_of_managed_sessions(tmp_path):
    cfg = _cfg(tmp_path)
    inbox = Path(cfg.chief_inbox_dir)
    assert fb.lane_turn_ends(cfg, 30 * MIN, EPOCH) == ()  # no registry
    Path(cfg.chief_managed_file).write_text(json.dumps({"old": {}, "new": {}, "bare": {}}), encoding="utf-8")
    for sid, age in (("old", 40 * MIN), ("new", 5 * MIN), ("other", 90 * MIN)):
        mark = inbox / f".turn-end-{sid}"
        _touch(mark)
        os.utime(mark, (EPOCH - age, EPOCH - age))
    assert fb.lane_turn_ends(cfg, 30 * MIN, EPOCH) == (fb.IdleLane("old", EPOCH - 40 * MIN),)
    Path(cfg.chief_managed_file).write_text("[]", encoding="utf-8")
    assert fb.lane_turn_ends(cfg, 30 * MIN, EPOCH) is None  # unreadable: unknown, never "none"


def test_idle_lanes_keeps_alive_idle_finished_workers_only():
    ends = tuple(_lane(sid) for sid in ("a", "b", "c", "d", "chief-sid"))
    cards = [
        {"session_id": "a", "alive": True, "status": "idle-finished"},
        {"session_id": "b", "alive": True, "status": "working"},
        {"session_id": "c", "alive": False, "status": "idle-finished"},
        {"session_id": "chief-sid", "alive": True, "status": "idle-finished"},
    ]
    assert [lane.sid for lane in fb.idle_lanes(ends, cards, "chief-sid")] == ["a"]


async def test_observe_reads_sessions_only_for_a_lane_old_enough(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    Path(cfg.chief_managed_file).write_text(json.dumps({"w1": {}}), encoding="utf-8")
    mark = Path(cfg.chief_inbox_dir) / ".turn-end-w1"
    _touch(mark)
    reads = []

    async def read_chief(cfg, pending):
        reads.append(pending)
        return _chief(), [{"session_id": "w1", "alive": True, "status": "idle-finished"}]

    monkeypatch.setattr(fb.chief_doorbell, "read_chief", read_chief)
    assert (await fb.observe(cfg)).idle_lanes == () and reads == []  # fresh turn end
    old = time.time() - 31 * MIN
    os.utime(mark, (old, old))
    facts = await fb.observe(cfg)
    assert [lane.sid for lane in facts.idle_lanes] == ["w1"] and reads == [None]
    ring = _Ring()

    async def observe(cfg):
        return facts

    assert await fb.tick_once(cfg, Fallback(), SkipLog("fallback", fb.logger),
                              observe_fn=observe, ring_fn=ring) == "ring"
    assert "1 lane(s) idle at a turn end" in ring.calls[0]


# --- free slots ring only when a queued row can start ------------------------


def _queued_plan(cfg, *rows, asks=()):
    Path(cfg.chief_plan_file).write_text(json.dumps(
        {"version": 1, "queue": list(rows), "waiting_on_roberto": list(asks)}), encoding="utf-8")  # term-name-exempt: the plan format's own field name


def _row(n, **kw):
    return {"repo": "r", "ref": f"#{n}", "status": "queued", **kw}


async def _tick_with_idle_chief(cfg, monkeypatch, check=None):
    """One real observe-and-decide with an idle chief and no workers."""
    async def read_chief(cfg, pending):
        return _chief(), []

    monkeypatch.setattr(fb.chief_doorbell, "read_chief", read_chief)
    ring = _Ring()

    async def observe(cfg):
        return await (fb.observe(cfg, startable=check) if check else fb.observe(cfg))

    decision = await fb.tick_once(cfg, Fallback(), SkipLog("fallback", fb.logger),
                                  observe_fn=observe, ring_fn=ring)
    return decision, ring.calls


def _answer(monkeypatch, *result):
    """Fake the probe subprocess; returns the list its calls land in."""
    calls = []

    def run(fleet_config_dir, plan_file, stdin):
        calls.append(stdin)
        if isinstance(result[0], BaseException):
            raise result[0]
        return result

    monkeypatch.setattr(startable, "_run_probe", run)
    return calls


async def test_only_held_rows_do_not_ring_and_the_log_names_the_skip(tmp_path, monkeypatch, caplog):
    cfg = _cfg(tmp_path, chief_worker_cap_scope="all")
    _queued_plan(cfg, _row(1, after="r#9"))
    _answer(monkeypatch, 0, "STARTABLE=no r#1 after r#9 (not merged)\n", "")
    caplog.set_level(logging.INFO)

    assert await _tick_with_idle_chief(cfg, monkeypatch) == ("no startable row", [])
    assert "chief fallback skip: no startable row" in caplog.text
    assert "r#1 after r#9 (not merged)" in caplog.text


@pytest.mark.parametrize("result", [
    (0, "STARTABLE=yes r#1\n", ""),
    (0, "STARTABLE=unknown r#1 after r#9 (unreadable)\n", ""),
    (1, "", "Traceback\nModuleNotFoundError: chief\n"),
    (subprocess.TimeoutExpired("probe", 60),),
    (FileNotFoundError("fleet-config's chief_ops.py or its .venv is missing"),),
], ids=["startable", "github-unreadable", "crashed", "timed-out", "no-fleet-config"])
async def test_a_startable_or_unknown_answer_rings_as_before(tmp_path, monkeypatch, result):
    cfg = _cfg(tmp_path, chief_worker_cap_scope="all")
    _queued_plan(cfg, _row(1))
    _answer(monkeypatch, *result)

    assert await _tick_with_idle_chief(cfg, monkeypatch) == (
        "ring", ["fallback (3 free slot(s) while 1 plan row(s) queued)"])


async def test_waited_mail_rings_without_asking_about_rows(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, chief_worker_cap_scope="all")
    _queued_plan(cfg, _row(1))
    _touch(Path(cfg.chief_inbox_dir) / "1000-a.json")
    calls = _answer(monkeypatch, 0, "STARTABLE=no held\n", "")

    decision, why = await _tick_with_idle_chief(cfg, monkeypatch)
    assert decision == "ring" and "mailbox event waited" in why[0]
    assert calls == []


async def test_a_held_answer_is_reused_until_something_changes(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, chief_worker_cap_scope="all")
    _queued_plan(cfg, _row(1, after="r#9"))
    calls = _answer(monkeypatch, 0, "STARTABLE=no r#1 after r#9 (not merged)\n", "")
    clock = _Clock()
    check = startable.StartableCheck(clock)

    async def asked():
        await _tick_with_idle_chief(cfg, monkeypatch, check)
        return len(calls)

    assert await asked() == 1
    clock.t += startable.RECHECK_SECONDS - 1
    assert await asked() == 1
    clock.t += 2
    assert await asked() == 2  # a merge on GitHub changes nothing local
    _queued_plan(cfg, _row(1, after="r#9"), _row(2))
    assert await asked() == 3


# --- the rule, as fleet-config's drain answers it ---------------------------

_STUB_DRAIN = """
def covering_ask(doc):
    return next((r["id"] for r in doc["waiting_on_roberto"] if r["id"] == "slots-idle"), None)  # term-name-exempt: the plan format

def queued_rows(doc):
    return [r for r in doc["queue"] if r["status"] == "queued"]

def unmet_after(after, doc, busy):
    if after.startswith("no-lane:"):
        return f"{after} (lane live)" if after[8:] in busy else None
    return {"r#9": "r#9 (not merged)", "r#8": "r#8 (unreadable)", "r#7": None,
            "r#6": "r#6 (new wording)"}[after]

def live_state_skip(row):
    return {"#3": "issue-closed", "#4": "label-needs-owner", "#5": "state-unknown"}.get(row["ref"])
"""

_STUB_RAILS = """
def repo_occupancy(columns, exclude_sid=None, managed=None):
    return {c['project']: c for c in columns['claude_turn'] if c['session_id'] != exclude_sid}

def alive_worker_count(columns, exclude_sid=None, managed_sids=None):
    return sum(1 for c in columns['claude_turn'] if c['session_id'] != exclude_sid)

def chief_lanes_in_flight(columns, managed, exclude_sid, now):
    return []
"""

# Past three lanes heavy work waits and light work needs a readable, idle machine.
_STUB_ADMISSION = """
import os

WAIT_PREFIX = "queued: "

class Load:
    def __init__(self, error=""):
        self.error = error

def read_load():
    return Load(os.environ.get("STUB_LOAD_ERROR", ""))

def thresholds(settings):
    return 75.0, 4.0, ""

def brief_text(path):
    return None

def refusal(lanes, weight, settings, load=None):
    if lanes < 3:
        return None, None
    value, _ = weight()
    if value == "heavy":
        return WAIT_PREFIX + "heavy slots full", "WEIGHT=heavy"
    taken = (load or read_load)()
    if taken.error:
        return WAIT_PREFIX + "machine busy (load unknown)", "WEIGHT=light"
    return (WAIT_PREFIX + "machine busy cpu=99%" if os.environ.get("STUB_BUSY") else None), "WEIGHT=light"
"""

_STUB_DISPATCH = """
def _worker_cap_inputs(settings):
    return 3, None, ""

def _lane_weight(args, brief):
    return (args.weight, "given") if args.weight else ("heavy", "default")
"""

# GitHub answers nothing in one batch, so each issue falls back to its own read.
_STUB_LAUNCHER = """
from types import SimpleNamespace

DEFAULT_OWNER = "owner"
git_run = SimpleNamespace(run_gh=lambda args, stdin=None: SimpleNamespace(stdout="{}"))

def fetch_issue_state(repo, number, owner=DEFAULT_OWNER):
    return {}
"""


def _stub_fleet_lib(root: Path) -> Path:
    lib = root / "skills" / "_lib"
    (lib / "chief" / "drain").mkdir(parents=True)
    (lib / "chief" / "__init__.py").write_text("", encoding="utf-8")
    (lib / "chief" / "drain" / "__init__.py").write_text("", encoding="utf-8")
    (lib / "chief" / "drain" / "drain.py").write_text(_STUB_DRAIN, encoding="utf-8")
    (lib / "chief" / "rails.py").write_text(_STUB_RAILS, encoding="utf-8")
    (lib / "chief" / "admission.py").write_text(_STUB_ADMISSION, encoding="utf-8")
    (lib / "chief" / "dispatch.py").write_text(_STUB_DISPATCH, encoding="utf-8")
    (lib / "chief" / "launcher.py").write_text(_STUB_LAUNCHER, encoding="utf-8")
    (lib / "chief_managed.py").write_text("def read_marks():\n    return {}, ''\n", encoding="utf-8")
    (lib / "chief_plan.py").write_text(
        "import json\n\nLIGHT = 'light'\n\ndef load(path):\n"
        "    return json.loads(path.read_text(encoding='utf-8'))\n", encoding="utf-8")
    return lib


@pytest.mark.parametrize("rows, asks, answer", [
    ([_row(1, after="r#9"), _row(2, after="no-lane:busy"), _row(3), _row(4)], [], False),
    ([_row(1, after="r#9"), _row(2, after="r#7")], [], True),
    ([_row(2, after="no-lane:fleet")], [], True),  # only the chief's own card is there
    ([_row(1, after="r#9"), _row(2, after="r#8")], [], None),
    ([_row(2, after="r#6")], [], None),
    ([_row(5)], [], None),
    ([_row(2)], [{"id": "slots-idle", "text": "t", "question": "q?"}], False),
    ([{**_row(2), "repo": "busy"}], [], False),
], ids=["all-held", "one-startable", "chief-holds-no-repo", "github-unreadable",
        "unrecognised-answer", "state-unknown", "covered-by-ask", "repo-busy"])
def test_the_script_answers_with_the_drain_rule(tmp_path, monkeypatch, rows, asks, answer):
    """The real script in a real subprocess, over a stand-in fleet-config."""
    lib = _stub_fleet_lib(tmp_path / "fleet")
    monkeypatch.setattr(startable, "cli_argv", lambda _dir: [sys.executable, str(lib / "chief_ops.py")])
    cfg = _cfg(tmp_path)
    _queued_plan(cfg, *rows, asks=asks)
    cards = [
        {"session_id": "chief-sid", "project": "fleet", "alive": True, "kind": "pty"},
        {"session_id": "w1", "project": "busy", "alive": True, "kind": "pty"},
    ]
    check = startable.StartableCheck()

    assert check.check(cfg.fleet_config_dir, cfg.chief_plan_file, "chief-sid", cards,
                       startable.admission_settings(cfg)) is answer


_THREE_LANES = [
    {"session_id": "chief-sid", "project": "fleet", "alive": True, "kind": "pty"},
    *({"session_id": f"w{n}", "project": f"busy{n}", "alive": True, "kind": "pty"} for n in (1, 2, 3)),
]


@pytest.mark.parametrize("rows, load_error, busy, answer, why", [
    ([_row(1)], "", "", False, "r#1 admission (heavy slots full)"),
    ([_row(1), _row(2, weight="light")], "", "", True, "r#2"),
    ([_row(1), _row(2, weight="light")], "", "1", False, "every queued row: admission (machine busy"),
    ([_row(2, weight="light")], "pdh unreadable", "", None, "every queued row: admission unknown"),
], ids=["heavy-held", "light-starts", "busy-holds-all", "load-unreadable"])
def test_the_script_honours_admission(tmp_path, monkeypatch, rows, load_error, busy, answer, why):
    """Past three live lanes the drain's admission rule decides, so a row it
    holds back does not ring, and a reading it cannot take still does."""
    lib = _stub_fleet_lib(tmp_path / "fleet")
    monkeypatch.setattr(startable, "cli_argv", lambda _dir: [sys.executable, str(lib / "chief_ops.py")])
    monkeypatch.setenv("STUB_LOAD_ERROR", load_error)
    monkeypatch.setenv("STUB_BUSY", busy)
    cfg = _cfg(tmp_path)
    _queued_plan(cfg, *rows)
    stdin = json.dumps({"chief_sid": "chief-sid", "cards": _THREE_LANES, "settings": {}})

    got, said = startable._ask(cfg.fleet_config_dir, cfg.chief_plan_file, stdin)
    assert (got, said.startswith(why)) == (answer, True), said


def test_the_script_runs_against_the_sibling_fleet_config(tmp_path):
    """The stand-in cannot notice fleet-config moving a module; the real one does.
    An empty queue asks GitHub nothing."""
    fleet = Path(__file__).resolve().parents[4] / "fleet-config"
    if not (fleet / "skills" / "_lib" / "chief" / "drain" / "drain.py").is_file():
        pytest.skip("sibling fleet-config checkout with the chief's drain not present")
    cfg = _cfg(tmp_path, fleet_config_dir=str(fleet))
    Path(cfg.chief_plan_file).write_text(json.dumps({
        "version": 1, "updated_at": "2999-01-01T00:00:00Z", "lanes": [], "queue": [],
        "waiting_on_roberto": []}), encoding="utf-8")  # term-name-exempt: the plan format's own field name
    stdin = json.dumps({"chief_sid": "chief-sid", "cards": [], "settings": startable.admission_settings(cfg)})

    got, said = startable._ask(cfg.fleet_config_dir, cfg.chief_plan_file, stdin)
    assert got is False, said
