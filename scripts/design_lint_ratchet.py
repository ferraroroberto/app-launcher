"""Ratchet on the fleet design lint: component contracts and vendored bytes may only improve.

`fleet-config`'s `design_lint` checks a web UI against the design system. This stage
runs two of its lenses in the gate, so a change is blocked where it is made:

  * `contract: <check>` -- a WARN or FAIL row of `design_lint contracts` (a
    non-canonical `data-state` value, a missing focus ring, an emoji used as an
    icon). It rises when the check is new, goes from WARN to FAIL, or names
    something the baseline does not: a new item, or a higher count.
  * `vendored: <component>/<file>` -- a vendored UI file changed in the app: its
    content matches no version project-scaffolding ever committed, or the app
    deleted it. A copy that is only behind the scaffold is reported and never
    blocks (the re-vendor wave owns it), so a scaffold change does not turn
    every adopter red. A fork declared in `[vendored_forks]` is reported too.
    Which of these a differing copy is comes from the lint's `copy_state`; a
    `fleet-config` whose lint does not report it is not confirmed.

`spec-contrast` (a defect of the design spec, not of the app) and
`accepted-exception` (a stale `[[design.accepted]]` entry) are printed, never
counted. Every file git tracks or does not ignore is linted, staged or not.

The stage runs only where `fleet-config`'s `ux_surface.py applies` says the design
spec applies; elsewhere it says "not applicable" and passes.

Opt-in, per adopter, in its own `.fleet.toml`:

    [design_lint_ratchet]
    enabled  = true
    baseline = ".ratchets/design-lint.json"  # default

`fleet-config` and `project-scaffolding` are found under `$FLEET_ROOT`, else
beside the checkout `~/.claude/skills/_lib` points at.

Exit codes: 0 pass, not enabled or not applicable; 1 a rise, or the baseline is
missing / a mode was refused; 2 bad configuration, baseline or arguments; 3 NOT
CONFIRMED (`fleet-config`, the scaffold, the lint, the spec or git could not
answer) -- the gate fails on it. Modes: `check`, `--init`, `--update-baseline`
(shrink only), `--update-baseline --allow-additions` (shows in review).

Vendor-verbatim (manifest key `design_lint_ratchet`), stdlib-only.
Mechanism and limits: docs/design-lint-ratchet.md in project-scaffolding.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any


def _load_sibling(name: str) -> ModuleType:
    """A sibling module, loaded by path so `python -P` (scripts/ off `sys.path`) finds it."""
    try:
        if __package__:  # imported as a package member (the tests)
            return importlib.import_module(f"{__package__}.{name}")
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(f"{name}.py"))
        assert spec is not None and spec.loader is not None
        module = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except (ImportError, OSError, SyntaxError):
        print(f"design lint ratchet: NOT CONFIRMED: {name}.py is missing beside this script -- vendor both "
              "(manifest keys design_lint_ratchet and ratchet_baseline)")
        sys.exit(3)


_baseline = _load_sibling("ratchet_baseline")  # where the baseline lives, and its move into .ratchets/

REPO_ROOT = _baseline.repo_root(Path(__file__))

RULES: tuple[str, ...] = ("contract", "vendored")
BASELINE_VERSION = 1
DEFAULT_BASELINE = ".ratchets/design-lint.json"
LABEL = "design lint ratchet"
EXIT_PASS, EXIT_RISE, EXIT_CONFIG, EXIT_NOT_CONFIRMED = 0, 1, 2, 3
TOOL_TIMEOUT_S = 300
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

#: Rows that are not the app's to fix at the change that trips them: printed, never counted.
REPORT_ONLY = frozenset({"spec-contrast", "accepted-exception"})
_CONFIG_KEYS = {"enabled", "baseline"}
_LINE_NUMBER = re.compile(r"(\.[A-Za-z]{2,5}):\d+")
_RANKED = re.compile(r"\b(\d+px)x(\d+)\b")  # `22pxx3`: the value and how many rules use it
_COUNTS = re.compile(r"\b(\d+) [^\d,;:()]*?\(s\)|\bshowing \d+ of (\d+)")
_WORD = re.compile(r"[^\s,;:|()\[\]{}\"'`=]+")
#: File verdicts of `design_lint vendored` that are not the scaffold's current copy.
DIFFERING = ("FORKED", "MISSING", "UNREADABLE")


class ConfigError(RuntimeError):
    """The adopter's configuration or baseline is unusable (exit 2)."""


class NotConfirmed(RuntimeError):
    """A tool, a sibling repo or git could not answer, so the result is unknown (exit 3)."""


@dataclass(frozen=True)
class Tools:
    """`fleet-config`'s `skills/_lib` and the scaffold checkout the app's copies came from."""

    lib: Path
    scaffold: Path


@dataclass(frozen=True)
class Finding:
    key: str
    items: Counter[str]
    detail: str


# ----------------------------------------------------------------- config

def parse_config(data: dict[str, Any]) -> str | None:
    """`[design_lint_ratchet]` -> its baseline path, or None when the stage is not enabled."""
    table = data.get("design_lint_ratchet")
    if table is None:
        return None
    if not isinstance(table, dict):
        raise ConfigError("[design_lint_ratchet] must be a table")
    unknown = sorted(set(table) - _CONFIG_KEYS)
    if unknown:
        raise ConfigError(f"[design_lint_ratchet]: unknown key(s) {', '.join(unknown)}")
    enabled = table.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ConfigError("[design_lint_ratchet] enabled must be true or false")
    if not enabled:
        return None
    baseline = _baseline.configured(table.get("baseline", DEFAULT_BASELINE), DEFAULT_BASELINE)
    if not isinstance(baseline, str) or not baseline:
        raise ConfigError("[design_lint_ratchet] baseline must be a non-empty string")
    return baseline


def read_toml(root: Path) -> dict[str, Any]:
    path = root / ".fleet.toml"
    if not path.is_file():
        return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read .fleet.toml: {exc}") from exc


# ------------------------------------------------------------------ tools

def find_tools() -> Tools:
    """The two sibling repos; NotConfirmed when either cannot be found."""
    named = os.environ.get("FLEET_ROOT", "").strip()
    if named:
        lib = Path(named) / "fleet-config" / "skills" / "_lib"
        fleet = Path(named)
    else:
        lib = (Path.home() / ".claude" / "skills" / "_lib").resolve()
        fleet = lib.parents[2]
    tools = Tools(lib, fleet / "project-scaffolding")
    for needed in (lib / "design_lint" / "__main__.py", lib / "ux_surface.py"):
        if not needed.is_file():
            raise NotConfirmed(f"fleet-config's {needed.name} not found at {needed.parent} -- "
                               "set FLEET_ROOT or run fleet-config's install.ps1")
    return tools


def _run(cmd: list[str], what: str, extra_env: dict[str, str] | None = None) -> bytes:
    """A command's stdout; any failure to answer is NotConfirmed, with what it printed."""
    env = {**os.environ, "PYTHONUTF8": "1", "GIT_OPTIONAL_LOCKS": "0", **(extra_env or {})}
    try:
        proc = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW,
                              timeout=TOOL_TIMEOUT_S, env=env, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise NotConfirmed(f"{what} could not run: {exc}") from exc
    if proc.returncode != 0:
        said = (proc.stdout + proc.stderr).decode("utf-8", "replace").strip().splitlines()
        raise NotConfirmed(f"{what} exited {proc.returncode}: {said[-1] if said else '(no output)'}")
    return proc.stdout


def _json(cmd: list[str], what: str, extra_env: dict[str, str] | None = None) -> Any:
    try:
        return json.loads(_run(cmd, what, extra_env).decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise NotConfirmed(f"{what} did not print JSON: {exc}") from exc


def _git(repo: Path, *args: str, extra_env: dict[str, str] | None = None) -> bytes:
    return _run(["git", "-C", str(repo), "-c", "core.quotepath=off", *args], f"git {args[0]} in {repo.name}",
                extra_env)


@contextmanager
def working_tree_index(root: Path) -> Iterator[dict[str, str]]:
    """The environment under which `git ls-files` also names the files not staged yet.

    `design_lint` picks its files with `git ls-files` but reads a vendored component from disk,
    so one not yet staged is judged without the tokens it declares itself. The names go into a
    throwaway copy of the index; the repo's own index is not written.
    """
    index = root / _git(root, "rev-parse", "--git-path", "index").decode("utf-8", "replace").strip()
    with tempfile.TemporaryDirectory(prefix="design-lint-") as tmp:
        copy = Path(tmp) / "index"
        try:
            if index.is_file():  # a repo with nothing staged yet has no index
                # runtime-write-exempt: a throwaway copy of the index in the temp dir, removed with it
                shutil.copyfile(index, copy)
        except OSError as exc:
            raise NotConfirmed(f"cannot copy the git index of {root.name}: {exc}") from exc
        env = {"GIT_INDEX_FILE": str(copy)}
        _git(root, "add", "--intent-to-add", "--", ".", extra_env=env)
        yield env


def ux_surface(tools: Tools, root: Path) -> str | None:
    """The spec this repo is held to (`web-app` / `web-page`), or None when no design spec applies."""
    out = _run([sys.executable, str(tools.lib / "ux_surface.py"), "applies", str(root)], "ux_surface.py")
    answers = dict(line.split("=", 1) for line in out.decode("utf-8", "replace").splitlines() if "=" in line)
    applies, kind = answers.get("SPEC_APPLIES", "").strip(), answers.get("SPEC_KIND", "").strip()
    if applies == "no":
        return None
    if applies != "yes" or kind not in ("web-app", "web-page"):
        raise NotConfirmed("ux_surface.py gave no usable SPEC_APPLIES / SPEC_KIND answer")
    return kind


def lint(tools: Tools, root: Path, lens: str, surface: str, env: dict[str, str]) -> Any:
    cmd = [sys.executable, str(tools.lib / "design_lint"), lens, str(root), "--surface", surface]
    if lens == "vendored":
        cmd += ["--scaffold", str(tools.scaffold)]
    return _json(cmd, f"design_lint {lens}", env)


# -------------------------------------------------------------- contracts

def contract_items(status: str, detail: str) -> Counter[str]:
    """What a lint row claims, as a multiset a fix can only shrink.

    A row that states totals (`23 arrow/shape character(s)`) is held to the totals, because
    its list of sites is cut off and would shift under a fix; any other row to its words.
    Line numbers and the upstream-only part of a detail are dropped.
    """
    text = " | ".join(part for part in detail.split(" | ") if "fix upstream" not in part)
    text = _LINE_NUMBER.sub(r"\1", text)
    ranked = Counter({value: int(n) for value, n in _RANKED.findall(text)})
    counts = Counter({f"total {i}": int(a or b) for i, (a, b) in enumerate(_COUNTS.findall(text), 1)})
    items = ranked + counts if ranked or counts else Counter(
        word for word in (w.strip(".") for w in _WORD.findall(text)) if word)
    if status == "FAIL":
        items["status FAIL"] = 1
    return items


def contract_findings(rows: Any) -> tuple[list[Finding], list[str]]:
    """(findings, notes) from `design_lint contracts`."""
    if not isinstance(rows, list) or not rows:
        raise NotConfirmed("design_lint contracts returned no check rows")
    found: dict[str, Finding] = {}
    notes: list[str] = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not isinstance(row.get("status"), str):
            raise NotConfirmed("design_lint contracts returned a row without an id and status")
        status, detail = row["status"], str(row.get("detail") or "")
        if status not in ("WARN", "FAIL"):
            continue
        if row["id"] in REPORT_ONLY:
            notes.append(f"not counted: {row['id']}: {detail}")
            continue
        target = re.sub(r":\d+$", "", str(row.get("evidence") or ""))
        key = f"contract: {row['id']}" + (f" @ {target}" if target else "")
        items = contract_items(status, detail)
        if key in found:
            items, detail = items + found[key].items, f"{found[key].detail}\n      {detail}"
        found[key] = Finding(key, items, f"{status}: {detail}")
    return list(found.values()), notes


# --------------------------------------------------------------- vendored

def declared_forks(data: dict[str, Any]) -> list[str]:
    """Scaffold paths `[vendored_forks]` declares with a reason."""
    table = data.get("vendored_forks")
    if not isinstance(table, dict):
        return []
    return [str(entry["src"]).strip("/") for entry in table.values()
            if isinstance(entry, dict) and entry.get("src") and entry.get("reason")]


def judge_copy(label: str, copy: dict[str, Any]) -> tuple[Counter[str], str] | None:
    """(items, what happened) for a copy the app changed; None when it is only behind."""
    state, path = copy.get("state"), copy.get("path")
    if state == "behind":
        return None
    if state == "deleted" and path:
        return Counter({"deleted": 1}), f"{path} was deleted in the app"
    if state == "edited" and path and copy.get("digest"):
        return Counter({f"content {copy['digest']}": 1}), f"{path} matches no version project-scaffolding committed"
    if state == "unconfirmed" and copy.get("why"):
        raise NotConfirmed(str(copy["why"]))
    raise NotConfirmed(f"design_lint vendored gave an unusable copy_state for {label}")


def vendored_findings(tools: Tools, root: Path, surface: str, forks: list[str],
                      env: dict[str, str]) -> tuple[list[Finding], list[str]]:
    """(findings, notes) from `design_lint vendored`, which tells an edited copy from an old one."""
    report = lint(tools, root, "vendored", surface, env)
    if not isinstance(report, dict) or "components" not in report:
        why = report.get("error") if isinstance(report, dict) else "unexpected output"
        raise NotConfirmed(f"design_lint vendored: {why}")
    found: list[Finding] = []
    notes: list[str] = []
    behind: list[str] = []
    for comp, entry in sorted(report["components"].items()):
        states = entry.get("copy_state")
        if not isinstance(states, dict):
            raise NotConfirmed("design_lint vendored reports no copy_state -- update fleet-config")
        for name, verdict in sorted(entry.get("files", {}).items()):
            if verdict not in DIFFERING:
                continue
            label = f"{comp}/{name}"
            copy = states.get(name)
            if not isinstance(copy, dict) or not isinstance(copy.get("ref"), str):
                raise NotConfirmed(f"design_lint vendored gave no copy_state for {label}")
            if any(copy["ref"] == fork or copy["ref"].startswith(f"{fork}/") for fork in forks):
                notes.append(f"declared fork: {label}")
                continue
            changed = judge_copy(label, copy)
            if changed is None:
                behind.append(label)
            else:
                found.append(Finding(f"vendored: {label}", *changed))
    if behind:
        notes.append(f"behind project-scaffolding, not blocked (re-vendor): {', '.join(behind)}")
    return found, notes


def scan(tools: Tools, root: Path, surface: str, data: dict[str, Any]) -> tuple[list[Finding], list[str]]:
    with working_tree_index(root) as env:
        contracts, contract_notes = contract_findings(lint(tools, root, "contracts", surface, env))
        copies, copy_notes = vendored_findings(tools, root, surface, declared_forks(data), env)
    return contracts + copies, contract_notes + copy_notes


# ---------------------------------------------------------------- baseline

def read_baseline(path: Path) -> dict[str, Counter[str]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read baseline {path}: {exc}") from exc
    except ValueError as exc:
        raise ConfigError(f"baseline {path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or data.get("version") != BASELINE_VERSION:
        raise ConfigError(f"baseline {path}: expected an object with version {BASELINE_VERSION}")
    entries = data.get("entries")
    if not isinstance(entries, list):
        raise ConfigError(f"baseline {path}: `entries` must be a list")
    out: dict[str, Counter[str]] = {}
    for entry in entries:
        items = entry.get("items") if isinstance(entry, dict) else None
        if (not isinstance(items, dict) or not isinstance(entry.get("key"), str) or not entry["key"]
                or not all(type(n) is int and n > 0 for n in items.values())):
            raise ConfigError(f"baseline {path}: each entry needs a `key` and `items` with positive counts")
        out[entry["key"]] = Counter(items)
    return out


def render_baseline(entries: dict[str, Counter[str]]) -> str:
    """Sorted, one entry per line, so a change to one finding is one line in review."""
    lines = ",\n".join(
        f'    {{"key": {json.dumps(key)}, "items": {json.dumps(dict(sorted(entries[key].items())))}}}'
        for key in sorted(entries))
    body = "[\n" + lines + "\n  ]" if lines else "[]"
    return f'{{\n  "version": {BASELINE_VERSION},\n  "entries": {body}\n}}\n'


# -------------------------------------------------------------------- CLI

def _rose(found: list[Finding], baseline: dict[str, Counter[str]]) -> list[Finding]:
    return [f for f in found if f.key not in baseline or f.items - baseline[f.key]]


def _report(rose: list[Finding], baseline: dict[str, Counter[str]]) -> None:
    print(f"{LABEL}: {len(rose)} finding(s) the baseline does not hold:")
    for f in rose:
        extra = ", ".join(sorted(f.items - baseline.get(f.key, Counter())))
        print(f"  {f.key} ({'new: ' + extra if f.key in baseline else 'not baselined'})")
        print(f"      {f.detail}")


def _write(path: Path, entries: dict[str, Counter[str]]) -> None:
    # runtime-write-exempt: the repo's own baseline file, named by the config, never a code folder
    path.write_text(render_baseline(entries), encoding="utf-8", newline="\n")


def _load_baseline(path: Path, name: str, init: bool) -> dict[str, Counter[str]] | int:
    if init:
        if path.exists():
            print(f"{LABEL}: {name} already exists; --init never overwrites it")
            return EXIT_CONFIG
        return {}
    if not path.is_file():
        print(f"{LABEL}: FAIL: baseline {name} is missing -- run `python scripts/design_lint_ratchet.py --init`")
        return EXIT_RISE
    try:
        return read_baseline(path)
    except ConfigError as exc:
        print(f"{LABEL}: BASELINE ERROR: {exc}")
        return EXIT_CONFIG


def _verdict(path: Path, name: str, found: list[Finding], baseline: dict[str, Counter[str]],
             *, init: bool, update: bool, allow_additions: bool) -> int:
    current = {f.key: f.items for f in found}
    if init:
        _write(path, current)
        print(f"{LABEL}: wrote {name} with {len(current)} finding(s)")
        return EXIT_PASS
    rose = _rose(found, baseline)
    shrunk = sum(1 for key, items in baseline.items() if items - current.get(key, Counter()))
    if update:
        if rose and not allow_additions:
            _report(rose, baseline)
            print(f"{LABEL}: nothing written -- fix the finding, or raise the baseline with --allow-additions")
            return EXIT_RISE
        _write(path, current)
        print(f"{LABEL}: {name} now has {len(current)} finding(s) ({shrunk} lowered or dropped, "
              f"{len(rose)} raised or added)")
        return EXIT_PASS
    if rose:
        _report(rose, baseline)
        print("  Fix it here: follow design.md for a contract; change a vendored component in "
              "project-scaffolding and re-vendor it, never in the app (docs/design-lint-ratchet.md). A real "
              "exception is a [[design.accepted]] or [vendored_forks] entry with its reason; or (reviewed) "
              "raise the baseline with `--update-baseline --allow-additions`.")
        return EXIT_RISE
    print(f"{LABEL}: PASS ({len(current)} baselined finding(s), none new)")
    if shrunk:
        print("  some baselined findings are fixed -- run "
              "`python scripts/design_lint_ratchet.py --update-baseline` to lower it")
    return EXIT_PASS


def run(root: Path, *, init: bool = False, update: bool = False, allow_additions: bool = False,
        tools: Tools | None = None) -> int:
    try:
        data = read_toml(root)
        name = parse_config(data)
    except ConfigError as exc:
        print(f"{LABEL}: CONFIG ERROR: {exc}")
        return EXIT_CONFIG
    if name is None:
        if init or update:
            print(f"{LABEL}: not enabled -- set [design_lint_ratchet] enabled = true in .fleet.toml first")
            return EXIT_CONFIG
        print(f"{LABEL}: not enabled (no [design_lint_ratchet] enabled = true in .fleet.toml)")
        return EXIT_PASS
    try:
        tools = tools or find_tools()
        surface = ux_surface(tools, root)
        if surface is None:
            print(f"{LABEL}: not applicable (the `## UX surface` block says no design spec applies)")
            return EXIT_PASS
        path = _baseline.resolve(root, name, DEFAULT_BASELINE, LABEL)
        if path is None:
            return EXIT_CONFIG
        baseline = _load_baseline(path, name, init)
        if isinstance(baseline, int):
            return baseline
        found, notes = scan(tools, root, surface, data)
    except NotConfirmed as exc:
        print(f"{LABEL}: NOT CONFIRMED: {exc}")
        print("  (the lint did not run to an answer, so this is neither a pass nor a finding)")
        return EXIT_NOT_CONFIRMED
    for note in notes:
        print(f"  {note}")
    return _verdict(path, name, found, baseline, init=init, update=update, allow_additions=allow_additions)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="repo root (default: this repo)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--init", action="store_true", help="write the first baseline; never overwrites")
    mode.add_argument("--update-baseline", action="store_true", help="drop fixed findings (shrink only)")
    parser.add_argument("--allow-additions", action="store_true",
                        help="with --update-baseline: also add findings (shows in review)")
    args = parser.parse_args(argv)
    if args.allow_additions and not args.update_baseline:
        parser.error("--allow-additions only applies with --update-baseline")
    return run(args.root.resolve(), init=args.init, update=args.update_baseline,
               allow_additions=args.allow_additions)


if __name__ == "__main__":
    # Reports contain non-ASCII; a cp1252 console would otherwise crash after the verdict.
    for _stream in (sys.stdout, sys.stderr):
        _stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # real console streams are TextIOWrapper
    sys.exit(main())
