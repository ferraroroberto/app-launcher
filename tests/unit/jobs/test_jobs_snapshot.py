"""The in-memory jobs runtime snapshot behind ``/api/jobs`` and ``/api/board`` (#1324).

Both polls used to walk every job's run history on every request (reap, then
``latest_run``: ``iterdir`` plus a ``run.json`` read per retained run), which
under disk contention took the Jobs tab 8 s to open. These pin the contract
that replaced it:

* a warm snapshot answers both endpoints without reading a single run record;
* a run written in this process (start, kill, pin, reap) is visible on the
  very next read, not a tick later;
* a snapshot older than ``MAX_AGE_SECONDS`` is rebuilt before it answers,
  never served as current, and every ``/api/jobs`` answer carries its age;
* the background tick walks only while the polls are asking;
* ``GET /`` serves a cached body with an ETag and answers a revalidation 304.

The conftest's ``_fresh_jobs_snapshot`` forces a rebuild per read for every
other test; these put the real ages back.
"""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from src import board
from src.jobs.history import history as jobs_history
from src.jobs.history import snapshot as jobs_snapshot
from src.jobs.history import stats as jobs_stats
from src.jobs.run import reap as jobs_reap
from tests.unit.board._support import _seed_job


@pytest.fixture
def real_ages(monkeypatch):
    monkeypatch.setattr(jobs_snapshot, "MAX_AGE_SECONDS", 10.0)
    monkeypatch.setattr(jobs_snapshot, "DEMAND_WINDOW_SECONDS", 60.0)


def _failed_today(now: datetime) -> dict:
    return {
        "status": "failed",
        "started_at": (now - timedelta(hours=1)).isoformat(timespec="seconds"),
        "finished_at": (now - timedelta(minutes=50)).isoformat(timespec="seconds"),
        "exit_code": 1,
    }


def _forbid_run_reads(monkeypatch) -> list:
    """Make any run-history read on the request path fail loudly."""
    calls: list = []

    def _boom(*args, **kwargs):
        calls.append(args)
        raise AssertionError("a GET handler walked the run history (#1324)")

    # Every module that binds the walk by name, not just its owner.
    for module in (jobs_history, jobs_stats, jobs_reap):
        monkeypatch.setattr(module, "list_runs", _boom)
    for module in (jobs_history, jobs_reap):
        monkeypatch.setattr(module, "read_run", _boom)
    return calls


def test_warm_snapshot_serves_both_polls_without_reading_a_run(
    webapp_client, real_ages, monkeypatch
):
    # Warm means "younger than MAX_AGE_SECONDS", and on the real clock that
    # held only while the cold build and three GETs fit in 10 s: a loaded gate
    # box took 10.4 s, the snapshot rightly expired, and the next GET walked
    # (#1533). Freeze the snapshot's own clock (it reads nothing else from
    # `time`), so its age is 0 for the whole test; the expiry tests below keep
    # the real one.
    monkeypatch.setattr(jobs_snapshot, "time", SimpleNamespace(monotonic=lambda: 1000.0))
    client, _app, overrides = webapp_client
    local_now = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    _seed_job(overrides, "pipeline", _failed_today(local_now))

    first = client.get("/api/jobs").json()  # cold: builds the snapshot
    assert first["jobs"][0]["last_run"]["status"] == "failed"

    calls = _forbid_run_reads(monkeypatch)
    for _ in range(3):
        resp = client.get("/api/jobs")
        assert resp.status_code == 200
        body = resp.json()
        assert body["jobs"][0]["last_run"]["status"] == "failed"
        assert body["jobs"][0]["stats"] == first["jobs"][0]["stats"]
        assert body["snapshot"]["age_seconds"] <= jobs_snapshot.MAX_AGE_SECONDS
    cards = board.jobs_attention(now=local_now)
    assert [(c["job_id"], c["state"]) for c in cards] == [("pipeline", "failed")]
    assert client.get("/api/board").status_code == 200
    assert calls == []


def test_a_run_written_here_is_visible_on_the_next_read(webapp_client, real_ages):
    client, _app, overrides = webapp_client
    local_now = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    _seed_job(overrides, "pipeline", _failed_today(local_now))
    assert client.get("/api/jobs").json()["jobs"][0]["running"] is False

    run_dir = jobs_history.new_run_dir("pipeline", "20260702T100000")
    jobs_history.write_run_json(
        run_dir, run_id="20260702T100000", job_id="pipeline", status="running",
        started_at=local_now.isoformat(timespec="seconds"),
    )

    job = client.get("/api/jobs").json()["jobs"][0]
    assert job["running"] is True
    assert job["last_run"]["run_id"] == "20260702T100000"


def test_a_stale_snapshot_is_rebuilt_before_it_answers(
    webapp_client, real_ages, monkeypatch
):
    client, _app, overrides = webapp_client
    local_now = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    _seed_job(overrides, "pipeline", _failed_today(local_now))
    client.get("/api/jobs")

    # A run the detached executor finished in its own process: no dirty mark.
    run_dir = overrides["tmp_jobs_runs_dir"] / "pipeline" / "20260702T110000"
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(json.dumps({
        "run_id": "20260702T110000", "job_id": "pipeline", "status": "success",
        "started_at": local_now.isoformat(timespec="seconds"), "exit_code": 0,
    }), encoding="utf-8")
    # Within MAX_AGE the snapshot still answers, and says how old it is.
    fresh = client.get("/api/jobs").json()
    assert fresh["jobs"][0]["last_run"]["status"] == "failed"
    assert fresh["snapshot"]["age_seconds"] <= jobs_snapshot.MAX_AGE_SECONDS

    monkeypatch.setattr(jobs_snapshot, "MAX_AGE_SECONDS", 0.0)
    snap = jobs_snapshot._snapshot
    snap.built_monotonic -= 1.0  # older than the (now zero) limit
    body = client.get("/api/jobs").json()
    assert body["jobs"][0]["last_run"]["run_id"] == "20260702T110000"
    assert jobs_snapshot._snapshot is not snap


def test_a_job_whose_history_is_unreadable_raises_on_jobs_and_cards_on_board(
    webapp_client, real_ages, monkeypatch
):
    client, _app, overrides = webapp_client
    local_now = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    _seed_job(overrides, "pipeline", _failed_today(local_now))

    def _unreadable(job_id):
        raise PermissionError("locked")

    monkeypatch.setattr(jobs_history, "list_runs", _unreadable)
    cards = board.jobs_attention(now=local_now)
    assert [(c["job_id"], c["state"]) for c in cards] == [("pipeline", "unreadable")]
    with pytest.raises(PermissionError):
        client.get("/api/jobs")


def test_the_tick_walks_only_while_the_polls_are_asking(real_ages, monkeypatch):
    builds: list = []
    monkeypatch.setattr(jobs_snapshot, "TICK_SECONDS", 0.01)
    monkeypatch.setattr(jobs_snapshot, "rebuild", lambda reason, **kw: builds.append(reason))
    monkeypatch.setattr(jobs_snapshot, "warm_caches", lambda: builds.append("warm"))

    async def _run_for(seconds: float) -> None:
        task = asyncio.create_task(jobs_snapshot.tick_forever())
        await asyncio.sleep(seconds)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_run_for(0.1))
    assert builds == [], "an unwatched launcher must not walk the disk"

    jobs_snapshot._last_demand = jobs_snapshot.time.monotonic()
    asyncio.run(_run_for(0.1))
    assert builds and set(builds) == {"tick", "warm"}


def test_the_age_counts_from_when_the_walk_started(real_ages, monkeypatch):
    """A slow walk's first job is as old as the walk: the age must say so."""
    monkeypatch.setattr(jobs_snapshot, "_load_jobs", lambda: [SimpleNamespace(id="a")])

    def _slow(job):
        jobs_snapshot.time.sleep(0.3)
        return jobs_snapshot.JobRuntime(latest={"run_id": "r1"})

    monkeypatch.setattr(jobs_snapshot, "compute_job", _slow)
    snap = jobs_snapshot.rebuild("test")
    assert jobs_snapshot.age_seconds(snap) >= 0.3


def test_overlapping_reads_never_lose_a_recompute(real_ages, monkeypatch):
    """Two readers recomputing different dirty jobs at once (the Jobs and the
    Board poll) both land in the live snapshot; neither overwrites the other."""
    jobs = [SimpleNamespace(id="a"), SimpleNamespace(id="b")]
    monkeypatch.setattr(jobs_snapshot, "_load_jobs", lambda: jobs)
    version = {"a": 0, "b": 0}
    first_a_started = threading.Event()
    release_first_a = threading.Event()

    def _compute(job):
        version[job.id] += 1
        v = version[job.id]
        if job.id == "a" and v == 2:  # the first reader's recompute of a
            first_a_started.set()
            release_first_a.wait(5)
        return jobs_snapshot.JobRuntime(latest={"v": v})

    monkeypatch.setattr(jobs_snapshot, "compute_job", _compute)
    jobs_snapshot.rebuild("test")  # a=1, b=1
    jobs_snapshot.mark_dirty("a")
    reader = threading.Thread(target=jobs_snapshot.current, args=(jobs,))
    reader.start()
    assert first_a_started.wait(5)
    jobs_snapshot.mark_dirty("b")
    # The second reader sees both marks (a's is not consumed until the first
    # reader lands) and recomputes both.
    second = jobs_snapshot.current(jobs)
    assert second.jobs["b"].latest == {"v": 2}
    release_first_a.set()
    reader.join(5)
    live = jobs_snapshot._snapshot
    assert live.jobs["b"].latest == {"v": 2}, "the first reader's write-back lost b"
    assert live.jobs["a"].latest["v"] >= 2
    assert jobs_snapshot._dirty == {}


def test_board_carries_the_snapshot_age(webapp_client, real_ages):
    client, _app, overrides = webapp_client
    local_now = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    _seed_job(overrides, "pipeline", _failed_today(local_now))
    body = client.get("/api/board").json()
    assert set(body["jobs_snapshot"]) == {"built_at", "age_seconds"}
    assert body["jobs_snapshot"]["age_seconds"] <= jobs_snapshot.MAX_AGE_SECONDS


def test_index_is_cached_with_an_etag_and_revalidates_304(webapp_client, monkeypatch):
    client, app, _overrides = webapp_client
    from app.webapp.routers import misc

    first = client.get("/")
    assert first.status_code == 200
    etag = first.headers["etag"]
    assert first.headers["cache-control"] == "no-cache, must-revalidate"

    reads: list = []
    real_read_text = misc.Path.read_text

    def _counting_read_text(self, *args, **kwargs):
        reads.append(self)
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(misc.Path, "read_text", _counting_read_text)
    again = client.get("/")
    assert again.status_code == 200 and again.text == first.text
    assert [p for p in reads if p.name == "index.html" or p.parent.name == "views"] == [], "served from cache"

    revalidated = client.get("/", headers={"If-None-Match": etag})
    assert revalidated.status_code == 304
    assert revalidated.content == b""
    assert revalidated.headers["etag"] == etag
    assert client.get("/", headers={"If-None-Match": '"other"'}).status_code == 200


def test_a_rebuild_reads_each_run_once_and_the_registry_once_per_job(
    webapp_client, monkeypatch
):
    """The snapshot walk is the Board's cold-poll cost: reaping and finding the
    latest run share one history read, and the job's adapter flag is resolved
    once for its history, not per run."""
    _client, _app, overrides = webapp_client
    local_now = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    _seed_job(overrides, "pipeline", _failed_today(local_now))
    for run_id in ("20260702T100000", "20260702T110000"):
        run_dir = overrides["tmp_jobs_runs_dir"] / "pipeline" / run_id
        run_dir.mkdir(parents=True)
        (run_dir / "run.json").write_text(
            json.dumps({"run_id": run_id, "status": "success", "exit_code": 0}),
            encoding="utf-8",
        )
    reads, lookups = [], []
    real_read, real_lookup = jobs_history.read_run, jobs_history.adapter_run_for
    monkeypatch.setattr(
        jobs_history, "read_run", lambda *a, **kw: reads.append(a[0]) or real_read(*a, **kw))
    monkeypatch.setattr(
        jobs_history, "adapter_run_for", lambda j: lookups.append(j) or real_lookup(j))

    snap = jobs_snapshot.rebuild("test")

    assert snap.jobs["pipeline"].latest["run_id"] == "20260702T110000"
    assert len(reads) == 3, "each run.json is read once per rebuild"
    assert lookups == ["pipeline"], "the adapter flag is resolved once per job"
