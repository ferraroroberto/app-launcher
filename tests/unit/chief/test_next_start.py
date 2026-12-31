"""What the Code tab says starts next: fleet-config's real drain rules over a made-up plan, and the words."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.chief.lanes import next_start
from src.subprocess_flags import NO_WINDOW

_REPO = Path(__file__).resolve().parents[3]

# fleet-config's own drain, admission and dispatch, with only the outside world made up:
# GitHub, the folder-trust file, the chief-managed marks and the machine's load.
_DRIVER = """
import json, sys
lib, scripts = sys.argv[1:]
sys.path[:0] = [lib, scripts]
import chief_managed, next_start_rows as nsr
from chief import admission, folder_trust, launcher
from chief.drain import drain
ask = json.load(sys.stdin)
launcher.fetch_issue_state = lambda repo, number, owner="": {"state": "OPEN", "labels": []}
folder_trust.drain_skip_reason = lambda repo, model: None
chief_managed.read_marks = lambda path=None: ({}, "")
admission.read_load = lambda: admission.Load(cpu_pct=ask["cpu"], free_gb=32.0)
doc = {"queue": ask["rows"], "lanes": []}
columns = {"claude_turn": [
    {"session_id": f"w{i}", "project": repo, "alive": True, "kind": "pty"} for i, repo in enumerate(ask["live"])]}
settings = {"worker_cap": 9, "worker_cap_scope": "all", "admission_heavy_max": ask["heavy_max"],
            "admission_cpu_max_pct": 85, "admission_free_mem_min_gb": 4}
rows, skipped = nsr.walk(drain, doc, set(), columns, settings, {}, ask["free"], {"dispatched_at": "2999-01-01T00:00:00+00:00"})
print("NEXT=" + json.dumps({
    "rows": [[r["repo"] + r["ref"], h and nsr.hold_facts(admission, h, settings)] for r, h in rows],
    "skip": skipped and nsr.skip_facts(*skipped)}))
"""


@pytest.fixture
def walk(tmp_path):
    fleet = _REPO.parent / "fleet-config"
    python = fleet / ".venv" / "Scripts" / "python.exe"
    lib = fleet / "skills" / "_lib"
    if not python.is_file() or not (lib / "chief" / "drain" / "drain.py").is_file():
        pytest.skip("sibling fleet-config checkout with the chief's drain not present")
    brief = tmp_path / "brief.md"
    brief.write_text("Build it.", encoding="utf-8")

    def run(*rows, live=(), free=6, cpu=10.0, heavy_max=6):
        queue = [{"status": "queued", "title": "t", "weight": "light", "brief": str(brief), **row} for row in rows]
        ask = {"rows": queue, "live": live, "free": free, "cpu": cpu, "heavy_max": heavy_max}
        proc = subprocess.run(
            [str(python), "-c", _DRIVER, str(lib), str(_REPO / "src" / "chief" / "lanes")],
            input=json.dumps(ask), capture_output=True, text=True, encoding="utf-8", timeout=60,
            creationflags=NO_WINDOW)
        assert "NEXT=" in proc.stdout, proc.stderr
        got = json.loads(proc.stdout.split("NEXT=", 1)[1])
        return got["rows"], got["skip"]

    return run


def _row(repo: str, number: int, **over) -> dict:
    return {"repo": repo, "ref": f"#{number}", **over}


CPU = {"kind": "cpu", "value": 100.0, "limit": 85.0}
THREE = ("x", "y", "z")


@pytest.mark.parametrize("cpu, hold", [(10.0, None), (100.0, CPU)], ids=["idle", "cpu-busy"])
def test_one_lane_per_repo_leaves_the_first_row_and_the_other_repo(walk, cpu, hold):
    rows, _ = walk(*(_row("a", n) for n in range(1, 21)), _row("b", 21), live=THREE, cpu=cpu)
    assert rows == [["a#1", hold], ["b#21", hold]]


def test_a_live_repo_and_an_unmet_after_are_left_out(walk):
    rows, skip = walk(_row("a", 1, after="c#9"), _row("x", 2), _row("b", 3, after="no-lane:x"), _row("d", 4), live=["x"])
    assert rows == [["d#4", None]]
    assert skip == {"kind": "merge", "ref": "c#9"}


def test_a_simulated_start_takes_a_heavy_slot(walk):
    """One heavy slot: the first row takes it, the next waits, light work still starts."""
    rows, _ = walk(_row("a", 1, weight="heavy"), _row("b", 2, weight="heavy"), _row("c", 3), heavy_max=1)
    assert rows == [["a#1", None], ["b#2", {"kind": "heavy"}], ["c#3", None]]


def test_a_simulated_start_counts_towards_the_busy_machine_rule(walk):
    rows, _ = walk(*(_row(repo, 1) for repo in "abcd"), cpu=100.0)
    assert [hold for _, hold in rows] == [None, None, None, CPU]


def test_a_row_that_starts_replaces_the_held_one_in_its_repo(walk):
    rows, _ = walk(_row("b", 5, weight="heavy"), _row("a", 1, weight="heavy"), _row("a", 2), heavy_max=1)
    assert rows == [["b#5", None], ["a#2", None]]


def test_never_more_rows_than_free_slots_and_a_start_outranks_a_hold(walk):
    rows, _ = walk(_row("h", 9, weight="heavy"), *(_row(r, 1, weight="heavy") for r in "abc"), _row("d", 1),
                   free=2, heavy_max=1)
    assert rows == [["h#9", None], ["d#1", None]]


def _facts(*holds, free=6, skip=None) -> dict:
    rows = [{"repo": "r", "number": n, "title": f"t{n}", "hold": hold} for n, hold in enumerate(holds, 1)]
    return {"lanes": 9 - free, "cap": 9, "free": free, "rows": rows, "skip": skip}


@pytest.mark.parametrize("facts, summary, reasons", [
    (_facts(CPU, CPU), "3 of 9 lanes · 6 free · held: CPU 100%, starts at 85% or below",
     ["CPU busy, starts at 85% or below"] * 2),
    (_facts({**CPU, "value": 85.2}), "3 of 9 lanes · 6 free · held: CPU 86%, starts at 85% or below",
     ["CPU busy, starts at 85% or below"]),
    (_facts({"kind": "memory", "value": 3.96, "limit": 4.0}),
     "3 of 9 lanes · 6 free · held: 3.9 GB memory free, starts at 4 GB or more",
     ["memory low, starts at 4 GB free or more"]),
    (_facts({"kind": "heavy"}, None), "3 of 9 lanes · 6 free", ["waits for a heavy lane", "starts next"]),
    (_facts(skip={"kind": "merge", "ref": "a#1"}), "3 of 9 lanes · 6 free · held: waits for a#1 to merge", []),
    (_facts(skip={"kind": "lane", "repo": "a"}), "3 of 9 lanes · 6 free · held: waits for the a lane", []),
    (_facts(skip={"kind": "other", "text": "no-brief"}), "3 of 9 lanes · 6 free · held: needs a brief", []),
    (_facts(free=0), "9 of 9 lanes · 0 free", []),
])
def test_the_words(facts, summary, reasons):
    said = next_start.describe(facts)
    assert (said["state"], said["summary"]) == ("ok", summary)
    assert [row["reason"] for row in said["rows"]] == reasons


def _cfg(**over) -> SimpleNamespace:
    return SimpleNamespace(**{**dict(
        fleet_config_dir=str(_REPO), chief_plan_file="p", chief_auto_drain=True, chief_worker_cap=9,
        chief_worker_cap_scope="chief", admission_heavy_max=6, admission_cpu_max_pct=85,
        admission_free_mem_min_gb=4), **over})


@pytest.mark.parametrize("run", [
    (1, "", "Traceback\nAttributeError: x"), (0, 'NEXT={"error": "marks unreadable"}\n', ""),
    subprocess.TimeoutExpired("x", 1),
], ids=["crashed", "fact-unreadable", "timed-out"])
def test_a_reading_that_failed_is_unknown(monkeypatch, run):
    def answer(*_args):
        if isinstance(run, Exception):
            raise run
        return run
    monkeypatch.setattr(next_start, "run_script", answer)
    assert next_start.read(_cfg(), "chief", [])["state"] == "unknown"


@pytest.mark.parametrize("over, state, summary", [
    ({"fleet_config_dir": ""}, "off", ""), ({"fleet_config_dir": str(_REPO / "absent")}, "off", ""),
    ({"chief_auto_drain": False}, "ok", "auto-drain is off"),
    ({"chief_worker_cap": 0}, "ok", "worker cap is 0"),
])
def test_nothing_is_asked_when_nothing_starts_on_its_own(monkeypatch, over, state, summary):
    monkeypatch.setattr(next_start, "run_script", lambda *_args: pytest.fail("asked"))
    said = next_start.read(_cfg(**over), "chief", [])
    assert (said["state"], said["summary"]) == (state, summary)
