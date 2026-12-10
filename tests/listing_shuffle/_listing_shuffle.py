"""Shuffle directory-listing order while a test body runs, so an order assumption fails on every host.

Windows (NTFS) returns a directory's names sorted; macOS (APFS) and most Linux file systems promise
no order at all. Code that iterates a directory and assumes sorted output therefore passes every
Windows gate and fails only on a Mac runner, after merge. With this plugin on, the listing calls
below come back in a seeded, reproducible order that is never the sorted one (for two or more
entries), so the assumption fails on the developer's own machine first.

Wrapped, only while a test's call phase runs and restored afterwards: `os.listdir`, `os.scandir`
(`os.walk` and `os.fwalk` read through it), `pathlib.Path.iterdir`, `Path.glob`, `Path.rglob`,
`glob.glob` and `glob.iglob`. Setup, teardown, collection and everything outside the test run see
the real functions. A lazy result (`scandir`, `iglob`, `Path.glob`) is read to the end and
reordered, so it is no longer lazy under the shuffle.

Use: register it from the repo's root `tests/conftest.py`, then opt in in `.fleet.toml`.

    pytest_plugins = ["tests.listing_shuffle._listing_shuffle"]

    [listing_shuffle]
    enabled = true

`LISTING_SHUFFLE=0` switches it off for one run (to compare), `LISTING_SHUFFLE=1` turns it on for one
run in a repo that has not opted in. The seed is random per run, printed in the pytest header and
attached to every failing test; `LISTING_SHUFFLE_SEED=<n>` replays it. The order for a directory is
derived from the seed and the entry names alone, so it is the same across runs and temp folders.
A `.fleet.toml` that cannot be read is a usage error, never a silent "off".

`shuffled_listings(seed)` is the same patch as a context manager, for a test of its own.

Vendor-verbatim (manifest key `listing_shuffle`), stdlib + pytest only. Reference: `docs/listing-shuffle.md` in project-scaffolding.
"""

from __future__ import annotations

import contextlib
import glob as _glob
import os
import pathlib
import random
import re
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

#: Set to `0`/`off`/`false` to disable for one run, `1`/`on`/`true` to enable for one run.
SWITCH_ENV = "LISTING_SHUFFLE"
#: Set to an integer to replay the order of an earlier run.
SEED_ENV = "LISTING_SHUFFLE_SEED"
#: The `.fleet.toml` table that opts a repo in.
TABLE = "listing_shuffle"
#: Marks a wrapper so a test can tell the patched function from the real one.
MARKER = "_listing_shuffle_wrapper"

_INHERITED = object()
_OFF = ("0", "off", "false", "no")
_ON = ("1", "on", "true", "yes")
_SEED_KEY: pytest.StashKey[int] = pytest.StashKey()
_TABLE_HEADER = re.compile(r"^\s*\[\s*([A-Za-z0-9_.\-\"' ]+?)\s*\]\s*(?:#.*)?$")
_ENABLED_LINE = re.compile(r"^\s*enabled\s*=\s*(true|false)\s*(?:#.*)?$")


def _text(item: Any) -> Any:
    """The string or bytes an entry sorts by: a `DirEntry`'s name, a path-like's text, else the item."""
    if isinstance(item, os.DirEntry):
        return item.name
    if isinstance(item, os.PathLike):
        return os.fspath(item)
    return item


def _base(item: Any) -> str:
    """The last path component of an entry as text, which is what the order is keyed on (never a temp folder)."""
    text = _text(item)
    if isinstance(text, bytes):
        text = os.fsdecode(text)
    return os.path.basename(str(text).rstrip("/\\")) or str(text)


def shuffled_order(items: Sequence[Any], seed: int) -> list[Any]:
    """`items` in a seeded order that is not the sorted order (two or more distinct entries).

    The order depends on `seed` and the entry names only, never on the order `items` arrive in: the same
    directory contents give the same order on every run and under any temp folder, listing a directory twice
    gives the same answer twice, and a wrapped call that reads through another wrapped call (`Path.iterdir`
    over `os.scandir`) comes out the same as one that does not.
    """
    if len(items) < 2:
        return list(items)
    by_text = sorted(items, key=_text)
    sorted_texts = [_text(item) for item in by_text]
    if len(set(sorted_texts)) < 2:
        return list(items)
    rng = random.Random(f"{seed}\0" + "\0".join(_base(item) for item in by_text))
    candidate = list(by_text)
    for _ in range(32):
        rng.shuffle(candidate)
        if [_text(item) for item in candidate] != sorted_texts:
            return candidate
    # Unlucky draws: the reverse of the sorted order is unsorted whenever there are two distinct names.
    return list(reversed(by_text))


_state = threading.local()


@contextlib.contextmanager
def _reading() -> Iterator[bool]:
    """Yield whether this is the outermost wrapped call on the thread.

    A wrapped call that reads through another one (`Path.rglob` over `os.scandir`) is left in the real order
    and only the outermost reorders, so the entries are sorted and seeded once, not once per level.
    """
    depth = getattr(_state, "depth", 0)
    _state.depth = depth + 1
    try:
        yield depth == 0
    finally:
        _state.depth = depth


def _wrap(real: Callable[..., Any], seed: int, *, lazy: bool) -> Callable[..., Any]:
    """A function that returns `real`'s entries reordered; a lazy result is read through first."""

    def shuffled(*args: Any, **kwargs: Any) -> Any:
        with _reading() as outermost:
            entries = list(real(*args, **kwargs))
        out = shuffled_order(entries, seed) if outermost else entries
        return iter(out) if lazy else out

    setattr(shuffled, MARKER, True)
    shuffled.__name__ = getattr(real, "__name__", "shuffled")
    return shuffled


class _ShuffledScandir:
    """What `os.scandir` returns while shuffled: the same iterator and context-manager surface, reordered."""

    def __init__(self, entries: list[Any]) -> None:
        self._entries = iter(entries)

    def __iter__(self) -> _ShuffledScandir:
        return self

    def __next__(self) -> Any:
        return next(self._entries)

    def __enter__(self) -> _ShuffledScandir:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._entries = iter(())


def _wrap_scandir(real: Callable[..., Any], seed: int) -> Callable[..., Any]:
    def scandir(*args: Any, **kwargs: Any) -> _ShuffledScandir:
        with _reading() as outermost, real(*args, **kwargs) as it:
            entries = list(it)
        return _ShuffledScandir(shuffled_order(entries, seed) if outermost else entries)

    setattr(scandir, MARKER, True)
    return scandir


def _wrap_method(real: Callable[..., Any], seed: int) -> Callable[..., Any]:
    def method(self: Path, *args: Any, **kwargs: Any) -> Iterator[Path]:
        with _reading() as outermost:
            entries = list(real(self, *args, **kwargs))
        return iter(shuffled_order(entries, seed) if outermost else entries)

    setattr(method, MARKER, True)
    method.__name__ = getattr(real, "__name__", "method")
    return method


@contextlib.contextmanager
def shuffled_listings(seed: int) -> Iterator[None]:
    """Shuffle every wrapped listing call inside the block, then put the real functions back."""
    patches: list[tuple[Any, str, Any]] = [
        (os, "listdir", _wrap(os.listdir, seed, lazy=False)),
        (os, "scandir", _wrap_scandir(os.scandir, seed)),
        (_glob, "glob", _wrap(_glob.glob, seed, lazy=False)),
        (_glob, "iglob", _wrap(_glob.iglob, seed, lazy=True)),
        (pathlib.Path, "iterdir", _wrap_method(pathlib.Path.iterdir, seed)),
        (pathlib.Path, "glob", _wrap_method(pathlib.Path.glob, seed)),
        (pathlib.Path, "rglob", _wrap_method(pathlib.Path.rglob, seed)),
    ]
    # A method a class only inherits has no entry of its own to put back: restoring means deleting the patch.
    saved = [(owner, name, owner.__dict__.get(name, _INHERITED)) for owner, name, _ in patches]
    for owner, name, replacement in patches:
        setattr(owner, name, replacement)
    try:
        yield
    finally:
        for owner, name, real in saved:
            if real is _INHERITED:
                delattr(owner, name)
            else:
                setattr(owner, name, real)


def _enabled_in_fleet_toml(root: Path) -> bool:
    """Whether `<root>/.fleet.toml` carries `[listing_shuffle] enabled = true`; no file or no table is off.

    Raises `pytest.UsageError` for a file that exists and cannot be read: an unreadable opt-in is not "off".
    """
    path = root / ".fleet.toml"
    if not path.is_file():
        return False
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise pytest.UsageError(f"listing shuffle: cannot read {path}: {exc}") from exc
    try:
        import tomllib
    except ImportError:  # Python 3.9 / 3.10: read the one key from the lines
        return _enabled_by_lines(text)
    try:
        table = tomllib.loads(text).get(TABLE, {})
    except tomllib.TOMLDecodeError as exc:
        raise pytest.UsageError(f"listing shuffle: cannot parse {path}: {exc}") from exc
    return isinstance(table, dict) and table.get("enabled") is True


def _enabled_by_lines(text: str) -> bool:
    """The `enabled` key of the `[listing_shuffle]` table, for an interpreter with no `tomllib`."""
    inside = False
    for line in text.splitlines():
        header = _TABLE_HEADER.match(line)
        if header:
            inside = header.group(1) == TABLE
            continue
        match = _ENABLED_LINE.match(line)
        if inside and match:
            return match.group(1) == "true"
    return False


def _decide_enabled(root: Path, environ: Mapping[str, str]) -> bool:
    switch = environ.get(SWITCH_ENV, "").strip().lower()
    if switch in _OFF:
        return False
    if switch in _ON:
        return True
    return _enabled_in_fleet_toml(root)


def _choose_seed(environ: Mapping[str, str]) -> int:
    raw = environ.get(SEED_ENV, "").strip()
    if not raw:
        return random.SystemRandom().randrange(2**32)
    try:
        return int(raw)
    except ValueError as exc:
        raise pytest.UsageError(f"listing shuffle: {SEED_ENV}={raw!r} is not an integer") from exc


def pytest_configure(config: pytest.Config) -> None:
    if _decide_enabled(Path(str(config.rootpath)), os.environ):
        config.stash[_SEED_KEY] = _choose_seed(os.environ)


def pytest_report_header(config: pytest.Config) -> str | None:
    seed = config.stash.get(_SEED_KEY, None)
    if seed is None:
        return None
    return f"listing shuffle: on, seed={seed} (replay with {SEED_ENV}={seed})"


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Iterator[None]:
    seed = item.config.stash.get(_SEED_KEY, None)
    if seed is None:
        yield
        return
    with shuffled_listings(seed):
        yield


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Iterator[None]:
    outcome: Any = yield
    seed = item.config.stash.get(_SEED_KEY, None)
    if seed is None or call.when != "call":
        return
    report = outcome.get_result()
    if report.failed:
        report.sections.append(("listing shuffle", f"directory listings were shuffled; replay with {SEED_ENV}={seed}"))
