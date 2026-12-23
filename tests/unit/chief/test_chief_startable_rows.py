"""The startable probe's one batched issue read, in-process with a fake gh."""

from __future__ import annotations

import json
from types import SimpleNamespace

from src.chief.lanes import startable_rows


def _launcher(stdout: str):
    calls = {"gh": [], "one": []}

    def run_gh(args, stdin=None):
        calls["gh"].append(args)
        return SimpleNamespace(stdout=stdout)

    def fetch_issue_state(repo, number, owner="owner"):
        calls["one"].append((repo, number))
        return {"repo": repo, "number": number, "state": "OPEN", "labels": []}

    return SimpleNamespace(DEFAULT_OWNER="owner", git_run=SimpleNamespace(run_gh=run_gh),
                           fetch_issue_state=fetch_issue_state), calls


def test_one_read_serves_every_row_and_a_miss_reads_its_own():
    data = {"data": {"r0": {
        "i1": {"number": 1, "state": "CLOSED", "labels": {"nodes": [{"name": "docs"}]}},
        "i2": None,
    }}}
    launcher, calls = _launcher(json.dumps(data))
    rows = [{"repo": "Repo", "ref": "#1"}, {"repo": "Repo", "ref": "#2"}, {"repo": "bad name", "ref": "#3"}]

    startable_rows.serve_issue_states(launcher, startable_rows.read_issue_states(launcher, rows))

    assert len(calls["gh"]) == 1 and "bad name" not in calls["gh"][0][-1]
    assert launcher.fetch_issue_state("repo", 1) == {
        "number": 1, "state": "CLOSED", "labels": [{"name": "docs"}], "repo": "repo"}
    launcher.fetch_issue_state("Repo", 2)
    launcher.fetch_issue_state("Repo", 2)
    assert calls["one"] == [("Repo", 2)]


def test_an_unparseable_batch_falls_back_to_per_issue_reads():
    launcher, calls = _launcher("not json")
    assert startable_rows.read_issue_states(launcher, [{"repo": "r", "ref": "#1"}]) == {}


def test_the_probe_is_handed_the_saved_admission_limits():
    """The ring and fleet-config's drain read the same limits from Settings."""
    from src.chief.lanes.startable import admission_settings

    cfg = SimpleNamespace(chief_worker_cap=3, chief_worker_cap_scope="chief", admission_heavy_max=2,
                          admission_cpu_max_pct=60, admission_free_mem_min_gb=8)
    assert admission_settings(cfg) == {
        "worker_cap": 3, "worker_cap_scope": "chief", "admission_heavy_max": 2,
        "admission_cpu_max_pct": 60, "admission_free_mem_min_gb": 8}
