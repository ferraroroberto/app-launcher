"""verify-before-ship.ps1's e2e routing decision (issues #685, #955).

`scripts/e2e-gate-route.ps1` turns the classifier's E2E_* lines into the pytest
arguments the gate runs and whether that run takes the machine-wide
dual-projection mutex. Driven here through real Windows PowerShell 5.1 with
fake classifier output, plus one end-to-end case on the real classifier. Every
case goes through a single PowerShell process so the suite pays one startup.
"""

from __future__ import annotations

import base64
import json
import os
import pathlib
import subprocess
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent.parent
ROUTE_PS1 = REPO_ROOT / "scripts" / "e2e-gate-route.ps1"
GATE_PS1 = REPO_ROOT / "scripts" / "verify-before-ship.ps1"
POWERSHELL = (pathlib.Path(os.environ.get("SystemRoot", r"C:\Windows"))
              / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the gate is a Windows PowerShell script")

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

_FULL = ("full", ["tests/e2e"], [], True)

_CASES: dict[str, dict] = {
    "surface": {"lines": [
        "E2E_TIER=surface",
        "E2E_BROWSERS=",
        "E2E_PYTEST_TARGET=tests/e2e/board/test_board_tab.py tests/e2e/shell/test_smoke.py",
        "E2E_REASON=surface board: app/webapp/static/board/board.js",
        "E2E_SURFACE=board",
    ]},
    "full": {"lines": ["E2E_TIER=full", "E2E_BROWSERS=", "E2E_PYTEST_TARGET=tests/e2e", "E2E_REASON=webapp: x"]},
    "static": {"lines": ["E2E_TIER=static", "E2E_BROWSERS=chromium",
                         "E2E_PYTEST_TARGET=tests/e2e/shell/test_smoke.py", "E2E_REASON=static-asset: x.png"]},
    "skip": {"lines": ["E2E_TIER=skip", "E2E_BROWSERS=", "E2E_PYTEST_TARGET=", "E2E_REASON=docs: README.md"]},
    # A full verdict, on CI: the CI branch must override it downward (#1041).
    "ci": {"lines": ["E2E_TIER=full", "E2E_BROWSERS=", "E2E_PYTEST_TARGET=tests/e2e",
                     "E2E_REASON=webapp: x"], "ci": True},
    # Unusable classifier output -> whole suite.
    "no-output": {"lines": []},
    "no-verdict": {"lines": ["Traceback (most recent call last):", "tomllib.TOMLDecodeError"]},
    "unknown-tier": {"lines": ["E2E_TIER=bogus", "E2E_PYTEST_TARGET=tests/e2e/shell/test_smoke.py"]},
    "no-target": {"lines": ["E2E_TIER=surface", "E2E_PYTEST_TARGET=", "E2E_SURFACE=board"]},
    "repeated-key": {"lines": ["E2E_TIER=surface", "E2E_PYTEST_TARGET=tests/e2e/shell/test_smoke.py", "E2E_TIER=skip"]},
}

# Worker plans (#1231): (route case, E2E_WORKERS value) -> Get-E2EWorkerArgs.
_WORKER_CASES: dict[str, tuple[str, str]] = {
    "full-default": ("full", ""),
    "surface-default": ("surface", ""),
    "full-six": ("full", "6"),
    "full-one": ("full", "1"),
    "full-zero": ("full", "0"),
    "static-default": ("static", ""),
    "skip-default": ("skip", ""),
    "full-word": ("full", "four"),
    "full-negative": ("full", "-2"),
}

# Durable run history: name -> (existing history, new run, runs to keep).
_HDR = "verify-before-ship run started 2026-10-21 10:00:0"
_HISTORY_CASES: dict[str, tuple[str, str, int]] = {
    "trims-to-newest": (f"{_HDR}1\nA\n{_HDR}2\nB\n", f"{_HDR}3\nC\n", 2),
    "keeps-all-under-cap": (f"{_HDR}1\nA\n", f"{_HDR}2\nB\n", 20),
    "first-run": ("", f"{_HDR}1\nA\n", 20),
    "missing-newline": (f"{_HDR}1\nA", f"{_HDR}2\nB", 20),
    "torn-preamble": (f"torn tail\n{_HDR}1\nA\n", f"{_HDR}2\nB\n", 20),
    "no-header-in-run": ("", "no header here\n", 20),
}

# Non-browser phase plans (#1512): UNIT_WORKERS value -> Get-UnitWorkerArgs.
_UNIT_CASES: dict[str, str] = {
    "unit-default": "",
    "unit-three": "3",
    "unit-one": "1",
    "unit-zero": "0",
    "unit-word": "six",
}

_HARNESS = r"""
$ErrorActionPreference = 'Stop'
. $env:E2E_ROUTE_PS1
$out = @{}
foreach ($case in ($env:E2E_FAKE_CASES | ConvertFrom-Json)) {
    $r = Get-E2ERoute -ClassifierOutput @($case.lines | Where-Object { $_ -ne $null }) -IsCI ([bool]$case.ci)
    $out[$case.name] = [pscustomobject]@{
        Tier = $r.Tier; Targets = @($r.Targets); Browsers = @($r.Browsers)
        Reason = $r.Reason; Serialize = $r.Serialize
    }
}
$workers = @{}
foreach ($w in ($env:E2E_WORKER_CASES | ConvertFrom-Json)) {
    $r = Get-E2ERoute -ClassifierOutput @($w.lines) -IsCI $false
    try {
        $plan = Get-E2EWorkerArgs -Route $r -Setting $w.setting
        $workers[$w.name] = [pscustomobject]@{
            Workers = $plan.Workers; Args = (@($plan.Args) -join ' ')
            SerialArgs = (@($plan.SerialArgs) -join ' '); Error = '' }
    } catch {
        $workers[$w.name] = [pscustomobject]@{ Workers = 0; Args = ''; SerialArgs = ''; Error = $_.Exception.Message }
    }
}
$out['__workers__'] = $workers
$units = @{}
foreach ($u in ($env:UNIT_WORKER_CASES | ConvertFrom-Json)) {
    try {
        $plan = Get-UnitWorkerArgs -Setting $u.setting
        $units[$u.name] = [pscustomobject]@{ Workers = $plan.Workers; Args = (@($plan.Args) -join ' ')
            SerialArgs = (@($plan.SerialArgs) -join ' '); Error = '' }
    } catch {
        $units[$u.name] = [pscustomobject]@{ Workers = 0; Args = ''; SerialArgs = ''; Error = $_.Exception.Message }
    }
}
$out['__units__'] = $units
$history = @{}
foreach ($h in ($env:HISTORY_CASES | ConvertFrom-Json)) {
    $history[$h.name] = Merge-ProgressHistory -History $h.history -Run $h.run -Keep $h.keep
}
$out['__history__'] = $history
$out | ConvertTo-Json -Depth 4 -Compress
"""


@pytest.fixture(scope="module")
def routes() -> dict[str, dict]:
    """Every case's route, from one PowerShell run. Includes "real": the real
    classifier's verdict on a Board-only diff."""
    classify = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "classify_e2e.py"), "app/webapp/static/board/board.js"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=REPO_ROOT,
        stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW, timeout=60, check=True,
    )
    cases = [{"name": name, "lines": c["lines"], "ci": c.get("ci", False)} for name, c in _CASES.items()]
    cases.append({"name": "real", "lines": classify.stdout.splitlines(), "ci": False})
    # The harness ships as -EncodedCommand and reads cases from the environment,
    # so nothing needs Windows command-line or PowerShell quoting.
    out = subprocess.run(
        [str(POWERSHELL), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-EncodedCommand", base64.b64encode(_HARNESS.encode("utf-16-le")).decode("ascii")],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=dict(os.environ, E2E_ROUTE_PS1=str(ROUTE_PS1), E2E_FAKE_CASES=json.dumps(cases),
                 E2E_WORKER_CASES=json.dumps([
                     {"name": name, "lines": _CASES[route]["lines"], "setting": setting}
                     for name, (route, setting) in _WORKER_CASES.items()]),
                 HISTORY_CASES=json.dumps([
                     {"name": name, "history": h, "run": r, "keep": k}
                     for name, (h, r, k) in _HISTORY_CASES.items()]),
                 UNIT_WORKER_CASES=json.dumps([
                     {"name": name, "setting": setting} for name, setting in _UNIT_CASES.items()])),
        stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW, timeout=120,
    )
    assert out.returncode == 0, out.stderr
    result = json.loads(out.stdout)
    _WORKER_PLANS.update(result.pop("__workers__"))
    _UNIT_PLANS.update(result.pop("__units__"))
    _HISTORY.update(result.pop("__history__"))
    # ConvertTo-Json can flatten a one-element array in Windows PowerShell 5.1.
    for route in result.values():
        for key in ("Targets", "Browsers"):
            if route[key] is None:
                route[key] = []
            elif not isinstance(route[key], list):
                route[key] = [route[key]]
    return result


# Filled by the `routes` fixture from the same PowerShell run.
_WORKER_PLANS: dict[str, dict] = {}
_UNIT_PLANS: dict[str, dict] = {}
_HISTORY: dict[str, str] = {}


def _shape(route: dict) -> tuple:
    return route["Tier"], route["Targets"], route["Browsers"], route["Serialize"]


def test_surface_targets_split_into_separate_arguments_and_serialize(routes: dict) -> None:
    assert _shape(routes["surface"]) == (
        "surface", ["tests/e2e/board/test_board_tab.py", "tests/e2e/shell/test_smoke.py"], [], True)


def test_full_tier_serializes(routes: dict) -> None:
    assert _shape(routes["full"]) == _FULL


def test_static_tier_runs_chromium_smoke_without_the_mutex(routes: dict) -> None:
    assert _shape(routes["static"]) == ("static", ["tests/e2e/shell/test_smoke.py"], ["chromium"], False)


def test_skip_tier_runs_nothing(routes: dict) -> None:
    assert _shape(routes["skip"]) == ("skip", [], [], False)


def test_ci_skips_the_browser_suite_whatever_the_diff_says(routes: dict) -> None:
    """CI runs the clean-machine half only (#1041).

    Driven with a *full* classifier verdict, so this pins the override: on CI
    the browser suite is skipped however loudly the diff asks for it. The
    local gate is the contract for that suite.
    """
    assert _shape(routes["ci"]) == ("skip", [], [], False)
    assert "clean-machine" in routes["ci"]["Reason"]


@pytest.mark.parametrize("case", ["no-output", "no-verdict", "unknown-tier", "no-target", "repeated-key"])
def test_unusable_classifier_output_runs_the_whole_suite(routes: dict, case: str) -> None:
    assert _shape(routes[case]) == _FULL
    assert "fail-safe" in routes[case]["Reason"]


def test_real_classifier_surface_verdict_reaches_pytest_as_separate_targets(routes: dict) -> None:
    """End to end: the real classifier on a Board-only diff, through the helper."""
    real = routes["real"]
    assert real["Tier"] == "surface"
    assert len(real["Targets"]) > 1
    assert all(" " not in t and (REPO_ROOT / t).exists() for t in real["Targets"])
    assert real["Serialize"] is True


def test_gate_runs_the_helper_verdict() -> None:
    """The gate must dot-source the helper and pass its targets, mutex flag
    and worker arguments through."""
    gate = GATE_PS1.read_text(encoding="utf-8")
    assert "e2e-gate-route.ps1" in gate
    assert "Get-E2ERoute" in gate
    assert "$route.Serialize" in gate
    assert '@($route.Targets) + @($verbosity, "--merge-path")' in gate
    assert "Get-E2EWorkerArgs -Route $route -Setting $env:E2E_WORKERS" in gate
    assert "@($workerPlan.Args)" in gate
    assert "@($workerPlan.SerialArgs)" in gate
    assert "Get-UnitWorkerArgs -Setting $env:UNIT_WORKERS" in gate
    assert '"--ignore=tests/e2e")' in gate
    assert "$unitBase + @($unitPlan.Args)" in gate
    assert "$unitBase + @($unitPlan.SerialArgs)" in gate


def test_the_tree_kill_launch_test_runs_alone_after_the_unit_workers() -> None:
    """#3123: it drives real process trees with real timeouts, so under a
    loaded box among the workers it hung until pytest-timeout ended its
    worker. Its `serial` mark keeps it out of the parallel unit pass."""
    import importlib.util

    path = REPO_ROOT / "tests" / "unit" / "launching" / "test_spawn_bat_survives_tree_kill.py"
    spec = importlib.util.spec_from_file_location("_tree_kill_under_check", path)
    tree_kill = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tree_kill)
    test = tree_kill.test_launched_app_child_survives_a_tree_kill_of_its_launcher
    assert "serial" in {mark.name for mark in getattr(test, "pytestmark", [])}


def test_dual_projection_tiers_run_on_three_workers_by_default(routes: dict) -> None:
    """#1231, #1512: full and surface runs spread over 3 xdist workers (the
    measured trade-off against box load), minus the `serial` tests, which get
    their own pass once the workers are done."""
    for case in ("full-default", "surface-default"):
        plan = _WORKER_PLANS[case]
        assert (plan["Workers"], plan["Args"], plan["SerialArgs"], plan["Error"]) == (
            3, "-n 3 --dist load -m not serial", "-m serial", ""), (case, plan)


def test_e2e_workers_overrides_the_count_and_one_or_zero_is_serial(routes: dict) -> None:
    assert _WORKER_PLANS["full-six"]["Args"] == "-n 6 --dist load -m not serial"
    for case in ("full-one", "full-zero"):
        plan = _WORKER_PLANS[case]
        assert (plan["Workers"], plan["Args"], plan["SerialArgs"]) == (1, "", ""), case


def test_single_projection_and_skipped_tiers_stay_serial(routes: dict) -> None:
    """The static Chromium smoke is too short to repay a worker's own boot."""
    for case in ("static-default", "skip-default"):
        plan = _WORKER_PLANS[case]
        assert (plan["Workers"], plan["Args"], plan["SerialArgs"]) == (1, "", ""), case


def test_a_bad_worker_count_fails_loudly_instead_of_guessing(routes: dict) -> None:
    for case in ("full-word", "full-negative"):
        assert "E2E_WORKERS must be a whole number" in _WORKER_PLANS[case]["Error"], case


def test_non_browser_phase_runs_on_six_workers_by_default(routes: dict) -> None:
    """#1512: the ~3,000 non-browser tests spread over xdist workers;
    UNIT_WORKERS overrides the count, 0 or 1 runs them serially. #3123: the
    workers skip `serial` tests and a second pass runs them alone after."""
    assert _UNIT_PLANS["unit-default"] == {
        "Workers": 6, "Args": "-n 6 -m not serial", "SerialArgs": "-m serial", "Error": "",
    }
    assert _UNIT_PLANS["unit-three"]["Args"] == "-n 3 -m not serial"
    assert _UNIT_PLANS["unit-three"]["SerialArgs"] == "-m serial"
    for case in ("unit-one", "unit-zero"):
        plan = _UNIT_PLANS[case]
        assert (plan["Workers"], plan["Args"], plan["SerialArgs"]) == (1, "", ""), case
    assert "UNIT_WORKERS must be a whole number" in _UNIT_PLANS["unit-word"]["Error"]


def test_the_durable_run_history_keeps_the_newest_runs_whole(routes: dict) -> None:
    """The primary checkout's history is trimmed by run, never mid-run,
    and the new run lands last."""
    assert _HISTORY["trims-to-newest"] == f"{_HDR}2\nB\n{_HDR}3\nC\n"
    assert _HISTORY["keeps-all-under-cap"] == f"{_HDR}1\nA\n{_HDR}2\nB\n"
    assert _HISTORY["first-run"] == f"{_HDR}1\nA\n"


def test_the_durable_run_history_survives_a_torn_write(routes: dict) -> None:
    assert _HISTORY["missing-newline"] == f"{_HDR}1\nA\n{_HDR}2\nB\n"
    assert _HISTORY["torn-preamble"] == f"{_HDR}1\nA\n{_HDR}2\nB\n"
    assert _HISTORY["no-header-in-run"] == ""


def test_gate_records_a_browser_run_under_the_mutex() -> None:
    """The publish sits in the branch that holds the e2e mutex, so two gates
    ending at once cannot lose each other's record, and the audit reads the
    file the gate writes."""
    gate = GATE_PS1.read_text(encoding="utf-8")
    assert "if ($e2eMutexAcquired) {\n                    Log-Progress" in gate.replace("\r\n", "\n")
    assert "Publish-ProgressHistory" in gate
    assert "verify-progress-history.log" in (REPO_ROOT / ".fleet.toml").read_text(encoding="utf-8")


def test_helper_is_ascii_for_windows_powershell_5_1() -> None:
    ROUTE_PS1.read_bytes().decode("ascii")


# Invoke-E2EPass (#2222): a real inner pytest per case, driven through the
# helper. Each test counts its runs in a file so the cases can tell a retry
# from none.
_RETRY_TEST = '''
import pathlib

RUNS = pathlib.Path(__file__).with_name("runs.txt")


def test_case():
    RUNS.write_text(RUNS.read_text() + "x" if RUNS.exists() else "x")
    runs = len(RUNS.read_text())
    if MODE == "stall-once" and runs == 1:
        raise TimeoutError("timed out")
    if MODE == "stall-twice":
        raise TimeoutError("timed out")
    if MODE == "wrong-value":
        assert runs == 0


def test_bystander():
    pass
'''

_RETRY_HARNESS = r"""
$ErrorActionPreference = 'Stop'
. $env:E2E_ROUTE_PS1
function Log-Progress($message) { }
function Phase($message) { }
$out = @{}
foreach ($dir in ($env:RETRY_DIRS | ConvertFrom-Json)) {
    Push-Location $dir
    try {
        $r = Invoke-E2EPass -Python $env:RETRY_PYTHON -FailuresFile (Join-Path $dir 'failures.jsonl') `
            -Label 'test' -PassArgs @('-q', '-p', 'no:cacheprovider', 'test_retry.py') -RetryArgs @('-q', '-p', 'no:cacheprovider')
        $out[(Split-Path -Leaf $dir)] = [pscustomobject]@{
            Exit = $r.Exit; Flaky = (@($r.Flaky) -join '|')
            Runs = (Get-Content (Join-Path $dir 'runs.txt') -Raw).Trim().Length }
    } finally { Pop-Location }
}
$out | ConvertTo-Json -Compress
"""


def test_a_pass_whose_failures_timed_out_retries_them_once(tmp_path: pathlib.Path) -> None:
    dirs = []
    for mode in ("stall-once", "stall-twice", "wrong-value"):
        d = tmp_path / mode
        d.mkdir()
        (d / "test_retry.py").write_text(f"MODE = {mode!r}\n{_RETRY_TEST}", encoding="utf-8")
        dirs.append(str(d))
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_XDIST_")}
    out = subprocess.run(
        [str(POWERSHELL), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-EncodedCommand", base64.b64encode(_RETRY_HARNESS.encode("utf-16-le")).decode("ascii")],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=dict(env, E2E_ROUTE_PS1=str(ROUTE_PS1), RETRY_DIRS=json.dumps(dirs), RETRY_PYTHON=sys.executable,
                 PYTHONPATH=str(REPO_ROOT), PYTEST_DISABLE_PLUGIN_AUTOLOAD="1"),
        stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW, timeout=180,
    )
    assert out.returncode == 0, out.stderr
    result = json.loads(out.stdout.strip().splitlines()[-1])
    assert result["stall-once"] == {"Exit": 0, "Flaky": "test_retry.py::test_case", "Runs": 2}
    assert result["stall-twice"] == {"Exit": 1, "Flaky": "", "Runs": 2}
    assert result["wrong-value"] == {"Exit": 1, "Flaky": "", "Runs": 1}
