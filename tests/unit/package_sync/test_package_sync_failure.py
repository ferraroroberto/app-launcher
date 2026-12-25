"""A failed gate's checks: the summary lines kept, the messages and local paths dropped, and the fix prompt."""

from __future__ import annotations

from pathlib import PurePosixPath, PureWindowsPath

import pytest

from src.package_sync import failure

ROOT = PureWindowsPath("C:/Users/sample/app")

OUTPUT = """
>> docs ratchet
  docs/notes.md:3: [term] an exempted line that quotes something
docs ratchet: PASS (0 marker(s))
[PASS] docs ratchet

>> conventions ratchet
  a warning above the header: C:\\Users\\you\\x.py
conventions ratchet: 2 hit(s) beyond the baseline, in 1 file(s):
  src/app.py: [no-window] 2 hit(s), baseline 0:
    src/app.py:12: [no-window] subprocess.run(token) has no creationflags
    C:\\Users\\sample\\app\\src\\app.py:30: [no-window] the same
[FAIL] conventions ratchet

>> comment ratchet
comment ratchet: 1 entr(ies) with MORE findings than the baseline:
  src/b.py: 1 (baseline none -- not baselined)
      line 4: see the old secret plan
[FAIL] comment ratchet

>> tests
FAILED tests/test_app.py::test_it - AssertionError: password=hunter2
[FAIL] tests
"""


# Each flavour spells the root with its own separator; the output's separators must not depend on the host's.
@pytest.mark.parametrize("flavour", [PureWindowsPath, PurePosixPath])
def test_only_the_summary_lines_of_failing_stages_are_kept(flavour):
    assert failure.failing_checks(OUTPUT, flavour(ROOT.as_posix())) == [
        "conventions ratchet: 2 hit(s) beyond the baseline, in 1 file(s):",
        "src/app.py: [no-window] 2 hit(s), baseline 0",
        "src/app.py:12 [no-window]",
        "src/app.py:30 [no-window]",
        "[FAIL] conventions ratchet",
        "comment ratchet: 1 entr(ies) with MORE findings than the baseline:",
        "src/b.py: 1 (baseline none -- not baselined)",
        "src/b.py:4",
        "[FAIL] comment ratchet",
        "FAILED tests/test_app.py::test_it",
        "[FAIL] tests",
    ]


def test_output_with_nothing_readable_yields_nothing_and_a_long_one_is_counted():
    assert failure.failing_checks("Traceback (most recent call last):\n  boom\n") == []
    many = "".join(f"FAILED tests/t.py::t{i}\n" for i in range(failure.MAX_CHECKS + 5))
    assert failure.failing_checks(many)[-1] == "and 5 more"
    assert failure.redact("lint FAIL in C:\\Users\\you\\x.py") == "lint FAIL in <path>"


def test_the_prompt_stands_alone_and_says_when_the_detail_is_unknown():
    result = {"name": "sample-app", "package": "fleet-helpers", "from": "1.0.1", "to": "1.1.0",
              "branch": "package-sync/fleet-helpers-v1.1.0", "checks": [], "outcome": "failed"}
    prompt = failure.fix_prompt(result)
    for words in ("sample-app", "fleet-helpers 1.0.1 to 1.1.0", result["branch"], "failure detail unknown",
                  "Never pass it by growing"):
        assert words in prompt
    assert failure.fix_title(result) == "fix: gate fails moving fleet-helpers 1.0.1 to 1.1.0"


@pytest.mark.parametrize("code, output, cause", [
    (3, "docs ratchet: NOT CONFIRMED: C:\\Users\\you\\x could not be read\n[NOT CONFIRMED] docs ratchet\nGATE-RESULT: FAIL",
     "docs ratchet: NOT CONFIRMED: <path> could not be read"),
    (3, "unknown state ratchet: PASS (0 hits)\n[WARN] box load lock NOT CONFIRMED - x\n[NOT CONFIRMED] tests\n", "[NOT CONFIRMED] tests"),
    (3, "nothing said\n", "it exited 3 and its output does not say why"),
    (None, ">> lint\nok\n>> tests\n[package sync] stopped after 3600 s\n", "timed out after 60 min, in its stage tests"),
    (None, "gate.exe could not run: not found", "gate.exe could not run: not found"),
])
def test_an_unknown_gate_names_its_own_cause(code, output, cause):
    assert failure.unknown_cause(code, output, 3600) == cause
