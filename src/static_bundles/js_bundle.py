"""The page's ES modules as a handful of responses.

``index.html`` loads ``main.js``, whose static import graph is ~155 modules.
Even over HTTP/2 each one is a request with its own round trip of discovery
(a module's imports are only known once it arrives), so on the phone profile
the graph, not the bytes, sets when the page is ready. At server start the
graph is bundled with a pinned esbuild into one entry plus shared and lazy
chunks; the views ``shared/lazy-views.js`` imports on first open stay their
own chunks. Contributors run no build step: the server builds, as it does
``/static/bundle.css``.

The source files stay the source of truth. A build is cached on disk under
its key (the fleet hash, so any module edit rebuilds) and a restart with no
asset change reads the cache. The build before it is kept and stays
servable, because a page opened on it still lazy-imports its chunks by their
old names until it reloads. When Node or esbuild is unavailable the build
returns ``None`` and the page loads the separate modules, so a failed build
costs speed, not function.

Each served file carries ``?v=<fleet hash>`` on its URL, chunk imports
included: ``perf-timing.js`` and the vendored build watch read their own
stamp from ``import.meta.url``, and a chunk loaded under two URLs would be
two module instances.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple

from src import runtime_files
from src.subprocess_flags import NO_WINDOW

_log = logging.getLogger(__name__)

ENTRY = "main.js"
BUNDLE_DIR = "js-bundle"
# Pinned exactly: the bundle's shape is part of the build, so an upgrade is a reviewed change.
ESBUILD_VERSION = "0.24.0"
_ESBUILD_FLAGS = (
    "--bundle",
    "--splitting",
    "--format=esm",
    "--sourcemap",
    "--log-level=error",
)
# First use downloads esbuild into the npm cache; a cached run takes ~2 s.
BUILD_TIMEOUT_S = 120
_COMPLETE_MARKER = ".complete"
# The server builds on a thread per app instance; one build at a time per
# process keeps one from sweeping a folder another is still reading.
_BUILD_LOCK = threading.Lock()

# A page load carrying this cookie set to ``off`` gets the separate modules:
# a test that imports a live module by its URL needs the page to share it.
UNBUNDLED_COOKIE = "launcher_js_bundle"

_ENTRY_SCRIPT_RE = re.compile(r"""(<script type="module" src=")/static/main\.js(?:\?v=[^"]*)?(")""")

_MEDIA_TYPES = {".js": "text/javascript", ".map": "application/json"}

Runner = Callable[[Path, Path], None]


class BundleError(RuntimeError):
    """The bundler could not produce a bundle (no Node, a failed or timed-out build)."""


def link_js_bundle(shell: str) -> str:
    """``shell`` with its ``main.js`` entry script pointed at the bundle's entry."""
    return _ENTRY_SCRIPT_RE.sub(rf"\g<1>/static/{BUNDLE_DIR}/{ENTRY}\g<2>", shell)


def bundle_key(fleet_hash: str) -> str:
    """The cache key of a build: the sources' fleet hash plus how they are bundled."""
    recipe = "\n".join([fleet_hash, ESBUILD_VERSION, *_ESBUILD_FLAGS])
    return hashlib.sha256(recipe.encode("utf-8")).hexdigest()[:16]


def run_esbuild(static_dir: Path, out_dir: Path) -> None:
    """Bundle ``static_dir/main.js`` into ``out_dir`` with the pinned esbuild."""
    npx = shutil.which("npx")
    if npx is None:
        raise BundleError("npx not found on PATH (Node.js is not installed)")
    cmd = [npx, "--yes", "--prefer-offline", f"esbuild@{ESBUILD_VERSION}", ENTRY,
           *_ESBUILD_FLAGS, f"--outdir={out_dir}"]
    try:
        done = subprocess.run(cmd, cwd=static_dir, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=BUILD_TIMEOUT_S, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired as exc:
        raise BundleError(f"esbuild did not finish within {BUILD_TIMEOUT_S} s") from exc
    except OSError as exc:
        raise BundleError(f"could not run npx: {exc}") from exc
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip()[-2000:]
        raise BundleError(f"esbuild exited {done.returncode}: {detail}")


def _remove_tree(path: Path) -> None:
    shutil.rmtree(runtime_files.checked(path), ignore_errors=True)


def _is_complete(folder: Path) -> bool:
    """A finished build: the marker and the entry both there; a marker alone is a damaged cache."""
    return (folder / _COMPLETE_MARKER).is_file() and (folder / ENTRY).is_file()


def _mark_complete(folder: Path, fleet_hash: str) -> None:
    """Write the marker. It names the stamp a later build serves this one under,
    and its mtime says when this build was last the current one."""
    runtime_files.save_text(folder / _COMPLETE_MARKER, fleet_hash)


def _previous_build(cache_root: Path, key: str) -> Optional[Path]:
    """The complete build other than ``key`` that was current most recently."""
    if not cache_root.is_dir():
        return None
    others = [p for p in cache_root.iterdir()
              if p.name != key and ".tmp-" not in p.name and _is_complete(p)]
    return max(others, key=lambda p: (p / _COMPLETE_MARKER).stat().st_mtime_ns, default=None)


def _build_into_cache(static_dir: Path, cache_root: Path, fleet_hash: str, run: Runner) -> Path:
    """The cache folder holding this source state's build, building it first when absent or damaged."""
    key = bundle_key(fleet_hash)
    dest = cache_root / key
    if _is_complete(dest):
        _mark_complete(dest, fleet_hash)
        return dest
    runtime_files.make_dirs(cache_root)
    # Unique per build, so builds in other processes never share or remove it;
    # ``.tmp-`` keeps the stale sweep below off it.
    tmp = Path(tempfile.mkdtemp(prefix=f"{key}.tmp-{os.getpid()}-", dir=runtime_files.checked(cache_root)))
    _remove_tree(tmp)
    try:
        run(static_dir, tmp)
        if not (tmp / ENTRY).is_file():
            raise BundleError(f"esbuild wrote no {ENTRY}")
        _mark_complete(tmp, fleet_hash)
        if not _is_complete(dest):
            _remove_tree(dest)
            try:
                runtime_files.replace(tmp, dest)
            except OSError:
                # Another process starting from the same sources finished first.
                if not _is_complete(dest):
                    raise
    finally:
        _remove_tree(tmp)
    keep = {key}
    previous = _previous_build(cache_root, key)
    if previous is not None:
        keep.add(previous.name)
    for stale in cache_root.iterdir():
        if stale.name not in keep and ".tmp-" not in stale.name:
            _remove_tree(stale)
    return dest


def _stamp_chunks(body: str, names: list, fleet_hash: str) -> str:
    """Every ``"./<output>.js"`` specifier in ``body`` with ``?v=<fleet hash>``, bare imports included."""
    for name in names:
        body = body.replace(f'"./{name}"', f'"./{name}?v={fleet_hash}"')
    return body


def _map_sources_to_static(body: str, out_dir: Path, static_dir: Path) -> str:
    """A source map whose ``sources`` name the served ``/static/`` paths, not the cache folder's."""
    doc = json.loads(body)
    sources = []
    for src in doc.get("sources", []):
        try:
            rel = (out_dir / src).resolve().relative_to(static_dir.resolve()).as_posix()
            sources.append(f"/static/{rel}")
        except ValueError:
            sources.append(src)
    doc["sources"] = sources
    return json.dumps(doc)


def build_js_bundle(static_dir: Path, cache_root: Path, fleet_hash: str,
                    run: Runner = run_esbuild) -> Optional[Dict[str, Tuple[bytes, str]]]:
    """``{file name: (body, media type)}`` for the bundle of ``static_dir/main.js``, or ``None``.

    ``None`` when there is nothing to bundle (no entry, no fleet hash).
    Raises ``BundleError`` or ``OSError`` when the build fails; the caller
    serves the separate modules then.
    """
    if not fleet_hash or not (static_dir / ENTRY).is_file():
        return None
    with _BUILD_LOCK:
        served = _read_bundle(static_dir, _build_into_cache(static_dir, cache_root, fleet_hash, run), fleet_hash)
    if ENTRY not in served:
        # Linked anyway, every page would load a 404 and run no script.
        raise BundleError(f"the bundle has no {ENTRY}")
    return served


def read_previous_js_bundle(static_dir: Path, cache_root: Path,
                            fleet_hash: str) -> Optional[Tuple[str, Dict[str, Tuple[bytes, str]]]]:
    """``(its fleet hash, its files)`` for the build before ``fleet_hash``'s, or ``None``.

    Stamped with its own hash, so a chunk an open page loads resolves its
    imports to the modules that page already holds. ``None`` too for a folder
    whose marker does not name the hash it was built from.
    """
    with _BUILD_LOCK:
        try:
            folder = _previous_build(cache_root, bundle_key(fleet_hash))
            if folder is None:
                return None
            stamp = (folder / _COMPLETE_MARKER).read_text(encoding="utf-8").strip()
            if bundle_key(stamp) != folder.name:
                return None
            return stamp, _read_bundle(static_dir, folder, stamp)
        except (OSError, ValueError) as exc:
            _log.warning("⚠️ could not read the previous ES-module bundle; an open page must reload: %s", exc)
            return None


def _read_bundle(static_dir: Path, out_dir: Path, fleet_hash: str) -> Dict[str, Tuple[bytes, str]]:
    """``{file name: (body, media type)}`` for the cached build in ``out_dir``, every URL stamped."""
    files = sorted(p for p in out_dir.iterdir() if p.is_file() and p.suffix in _MEDIA_TYPES)
    js_names = [p.name for p in files if p.suffix == ".js"]
    served: Dict[str, Tuple[bytes, str]] = {}
    for path in files:
        body = path.read_text(encoding="utf-8")
        if path.suffix == ".js":
            body = _stamp_chunks(body, js_names, fleet_hash)
        else:
            body = _map_sources_to_static(body, out_dir, static_dir)
        served[path.name] = (body.encode("utf-8"), _MEDIA_TYPES[path.suffix])
    return served
