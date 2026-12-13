"""Process-launch helpers — spawn ``*.bat`` files or coding-agent sessions.

Used by the FastAPI ``/api/apps/{id}/launch`` route:

- ``spawn_bat`` runs the bat in a new console. By default that console is
  a visible CMD window that stays open afterwards (so the user can
  interact when they're back at the PC); ``stealth=True`` runs the same
  command line with no window on screen.
- ``spawn_claude_session`` is the multi-agent session-launch helper for
  the Coding tab. It asks the loopback session-host to run whichever
  coding agent is requested (see :mod:`src.agents` for the full set).
  ``kind="pty"`` (full control) streams the session to and drives it
  from the phone inside a launcher-owned ConPTY. ``kind="remote"``
  (detached) opens a console window on the PC that the session-host only
  tracks — visible on the PC, killable from the phone, but not streamed.
- ``open_local_terminal_window`` opens the PC-side mirror window for a
  full-control session and (optionally) tracks its HWND so Stop & Close
  can dismiss it via WM_CLOSE.

The Coding tab chooses the mode via the ``/api/apps/{id}/launch``
``mode`` parameter (``pty`` | ``remote``) and the agent via ``agent``.
"""

from __future__ import annotations

import logging
import subprocess
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from src.app_runtime import find_child_process
from src.clients import session as session_client
from src.desktop.browser import find_browser
from src.runtime_data import runtime_data_dir
from src.subprocess_flags import NO_WINDOW
from src.webapp_settings.values import DEFAULT_MIRROR_BROWSER

# agy's per-session settings that turn on its "Context window" usage indicator.
# No spaces and no backslashes, so the JSON reaches agy as one argument through
# the session-host's pywinpty `cmd /c` spawn (probed).
AGY_CONTEXT_SETTINGS = '{"usageIndicators":["context"]}'

logger = logging.getLogger(__name__)

# `cmd /c start` returns as soon as it has created the app's console; this
# bounds the wait for that hop so a wedged cmd never hangs the launch route.
_START_HOP_TIMEOUT_SECONDS = 10.0

# WM_CLOSE from winuser.h. Inlined so callers don't need to import
# win32con just to dismiss a window.
_WM_CLOSE = 0x0010

# Title the PC mirror page sets on load (see terminal.js). EnumWindows
# matches on this substring to find the --app window that hosts the mirror, in
# Chrome or Edge alike (either appends its own name to the title) — a spawned
# browser PID can hand the request off to a running instance, so it is useless
# for closing the window.
_MIRROR_TITLE_PREFIX = "app-launcher-mirror-"

# How long to poll for the mirror window's HWND after spawn (seconds).
# Edge can take ~1 s to show the window + run JS that sets the title;
# 3 s is comfortable headroom on a cold launch.
_HWND_POLL_BUDGET_SECONDS = 3.0
_HWND_POLL_INTERVAL_SECONDS = 0.1

# sid → HWND of the Edge --app mirror window. Populated by the post-spawn
# polling thread; consumed by ``close_mirror_window`` on Stop & Close.
# Module-level (single launcher process) — no lock needed: writes happen
# from one polling thread per sid, reads happen from the FastAPI stop
# route, and dict ops are atomic under the GIL for single-key updates.
_mirror_hwnds: Dict[str, int] = {}


def spawn_bat(bat_path: Path, stealth: bool = False) -> Optional[int]:
    """Run the bat in a new console — visible by default, hidden on ``stealth``.

    ``stealth=False`` (the default, and what the Apps tab's ⚡ button asks
    for) opens a real CMD window that stays open, so the user can read the
    app's output when they're back at the PC. ``stealth=True`` (the 🚫👁
    button) runs the identical command line with no window on
    screen — the phone-first case, where a console popping up on an
    unattended PC is pure noise.

    The app's ``cmd /k`` is re-parented off this process through
    ``cmd /c start``: a launcher restart tree-kills the tray's whole
    subtree (``taskkill /T``), and a launched app — with whatever run it is
    in the middle of — must outlive that. ``DETACHED_PROCESS`` and
    ``CREATE_NEW_PROCESS_GROUP`` do not escape ``/T``; only re-parenting
    does.

    Returns the PID of the detached ``cmd /k`` process, or ``None`` when it
    could not be identified (the app still launched; it just can't be
    tracked). The actual app server runs as a descendant of it — the caller
    pairs this PID with :func:`src.diagnostics.listening_port_for_pid_tree`
    to learn which port the app eventually bound.
    """
    if not bat_path.is_file():
        raise OSError(f"BAT file not found: {bat_path}")
    # `start` opens the new console (visible) or reuses the hidden transient
    # one (`/b`, stealth), then the outer cmd exits — orphaning `cmd /k` out
    # of this process's tree. CREATE_NO_WINDOW hides the transient cmd.
    window = ["/b"] if stealth else []
    cmd = ["cmd", "/c", "start", "", *window, "cmd", "/k", str(bat_path)]
    spawned_after = time.time()
    proc = subprocess.Popen(
        cmd,
        cwd=str(bat_path.parent),
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=NO_WINDOW,
        close_fds=True,
    )
    try:
        proc.wait(timeout=_START_HOP_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        logger.warning(
            f"⚠️ `cmd /c start` for {bat_path} still running after "
            f"{_START_HOP_TIMEOUT_SECONDS:.0f}s; looking for its child anyway"
        )
    pid = find_child_process(proc.pid, "cmd.exe", spawned_after)
    how = "stealth" if stealth else "visible"
    if pid is None:
        logger.warning(
            f"⚠️ spawned bat ({how}): {bat_path}, but its detached cmd "
            f"(child of start hop {proc.pid}) was not found; not tracked"
        )
        return None
    logger.info(f"🚀 spawned bat ({how}, detached): {bat_path} (pid {pid})")
    return pid


# A tray's own restart (reclaim, start, build check) is measured in seconds;
# past this the outcome is reported as not confirmed rather than waited on.
TRAY_RESTART_TIMEOUT_SECONDS = 120.0


def restart_tray_bat(bat_path: Path, timeout: float = TRAY_RESTART_TIMEOUT_SECONDS) -> int:
    """Run ``<tray.bat> --restart``, the repo's own safe restart, and return its exit code.

    Output goes to DEVNULL, never a pipe: the fresh tray inherits this
    process's handles, and a pipe it still holds would keep a read open until
    the timeout. Raises ``OSError`` when the bat is missing and
    ``subprocess.TimeoutExpired`` when the restart did not finish in time.
    """
    if not bat_path.is_file():
        raise OSError(f"BAT file not found: {bat_path}")
    logger.info(f"♻️ restarting tray via {bat_path} --restart")
    proc = subprocess.run(
        ["cmd", "/c", str(bat_path), "--restart"],
        cwd=str(bat_path.parent),
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=NO_WINDOW,
        close_fds=True,
        timeout=timeout,
    )
    logger.info(f"♻️ tray restart of {bat_path} exited {proc.returncode}")
    return proc.returncode


def spawn_claude_session(
    project_dir: Path,
    name: str,
    flags: str,
    session_host_port: int,
    kind: str = "pty",
    agent: str = "claude",
    rows: int = 40,
    cols: int = 120,
    history_lines: Optional[int] = None,
    label: str = "",
) -> Dict[str, Any]:
    """Ask the session-host to run ``<agent> <flags>`` for ``project_dir``.

    ``agent`` selects the coding CLI; see :data:`src.agents.AGENTS`.
    ``kind="pty"`` (default) spawns a launcher-owned ConPTY streamed to the
    phone; ``kind="remote"`` spawns a detached console window the host only
    tracks. ``rows``/``cols`` are the phone's real terminal dimensions, so a
    ``pty`` session paints its first frame at the right width;
    they are ignored for ``remote`` (no PTY). ``history_lines`` bounds a
    full-screen agent's reconnect scrollback (Settings-tab
    configurable) — ``None`` falls back to the session-host's
    own default; ignored for ``remote`` and for non-fullscreen agents.
    ``label`` tags the session with a role (e.g. ``"chief"``) that
    rides through ``to_api()`` and board cards; ``""`` for normal sessions.
    Returns the new session's API dict (``session_id``, ``kind``, ``agent``,
    ``name``, …). Raises :class:`session_client.SessionHostError` when the
    session-host is down or rejects the request — the caller surfaces that
    to the UI.
    """
    if not project_dir.is_dir():
        raise OSError(f"Project directory not found: {project_dir}")
    # Codex's Windows fallback paste-burst detector is designed for terminals
    # that cannot identify a paste.  A launcher-owned PTY *can*: the browser
    # explicitly wraps compose/paste payloads in DECSET 2004 bracketed-paste
    # markers and PtySession paces large writes.  Leaving Codex's heuristic on
    # makes it reclassify that already-framed bulk input as a synthetic burst
    # and deliberately turn the first Enter into a newline.  Disable
    # only for streamed PTYs; a detached native console still owns its input
    # path and may need Codex's fallback detector.
    if (
        agent == "codex"
        and kind == "pty"
        and "-c disable_paste_burst=true" not in flags
    ):
        flags = f"{flags} -c disable_paste_burst=true".strip()
        logger.info(
            "ℹ️ Codex PTY input: disabled fallback paste-burst detection; "
            "launcher bracketed-paste framing is authoritative"
        )
    # agy paints its own context figure ("ctx 5%") on the prompt divider once
    # its usage indicator is on; the overlay's context ring reads it off the
    # PTY. `--settings` holds for this session only and is never saved. PTY
    # only: a detached console's `cmd /c` strips the JSON's quotes and agy
    # then refuses to start, and a detached session has no screen to read.
    if agent == "antigravity" and kind == "pty" and "--settings" not in flags:
        flags = f"--settings {AGY_CONTEXT_SETTINGS} {flags}".strip()
    session = session_client.create_session(
        session_host_port, str(project_dir), name, flags,
        kind=kind, agent=agent, rows=rows, cols=cols,
        history_lines=history_lines, label=label,
    )
    logger.info(
        f"🚀 spawned {agent} {kind} session "
        f"{str(session.get('session_id'))[:8]} in {project_dir}"
    )
    return session


# Which browser to try first, and which to fall back to, for each ``mirror_browser`` choice.
# "system" has no app-window browser at all: the page goes to the Windows default.
_MIRROR_BROWSER_ORDER = {"chrome": ("chrome", "edge"), "edge": ("edge", "chrome"), "system": ()}


def _mirror_browser_choice() -> str:
    """The saved ``mirror_browser`` setting, read fresh so a Settings change applies to the next
    window without a restart. An unreadable config falls back to the default."""
    from src.webapp_config import DEFAULT_MIRROR_BROWSER, load_webapp_config

    try:
        return load_webapp_config().mirror_browser
    except Exception as exc:  # noqa: BLE001 — a bad config must never stop a session window
        logger.warning(f"⚠️  could not read mirror_browser ({exc}); using {DEFAULT_MIRROR_BROWSER}")
        return DEFAULT_MIRROR_BROWSER


def pick_mirror_browser(
    choice: str, finder: Optional[Callable[[str], Optional[str]]] = None
) -> Optional[Tuple[str, str]]:
    """``(name, executable)`` of the browser a session window opens in, or ``None`` for the
    Windows default browser.

    The chosen browser when installed, else the other one, else ``None``.
    """
    find = finder or find_browser
    for name in _MIRROR_BROWSER_ORDER.get(choice, _MIRROR_BROWSER_ORDER[DEFAULT_MIRROR_BROWSER]):
        exe = find(name)
        if exe:
            return name, exe
    return None


def _mirror_profile_dir(browser: str) -> Path:
    """The mirror windows' own profile folder for ``browser``.

    Without ``--user-data-dir`` a browser that is already running takes the new window over
    and ignores ``--app`` and ``--ignore-certificate-errors``, which brings back the
    certificate warning and a tabbed window. One folder per browser: the two profile
    formats are not interchangeable.
    """
    return runtime_data_dir("app-launcher") / f"mirror-window-{browser}"


def open_local_terminal_window(url: str, sid: Optional[str] = None) -> None:
    """Open ``url`` in a window on the PC — the launcher-owned terminal mirror.

    Prefers the Settings-chosen browser (Chrome or Edge) in ``--app`` mode for a
    clean, dedicated window that feels like a terminal rather than a browser tab;
    falls back to the other one, then to the default browser. ``--ignore-certificate-errors`` is passed because the
    window only ever points at this launcher's own loopback origin, whose
    self-signed cert is intentionally not trusted on the PC — that risk
    doesn't apply to ``127.0.0.1``. ``--test-type`` suppresses the flag
    warning bar. Best-effort — a failure here never breaks the launch.

    When ``sid`` is provided, spawn a background thread that polls
    ``EnumWindows`` for a top-level window whose title contains
    ``app-launcher-mirror-<sid>`` (set by the mirror page on load) and
    stashes its HWND so :func:`close_mirror_window` can post
    ``WM_CLOSE`` to it on Stop & Close.
    """
    _spawn_terminal_window(url)
    if sid:
        logger.debug(
            f"starting mirror HWND lookup for sid {sid[:8]} "
            f"(title prefix '{_MIRROR_TITLE_PREFIX}')"
        )
        _run_in_thread(lambda: _safe_poll(sid))


def _spawn_terminal_window(url: str) -> None:
    """Spawn the Chrome/Edge ``--app`` window for ``url``, with browser fallback."""
    choice = _mirror_browser_choice()
    picked = pick_mirror_browser(choice)
    if picked is not None:
        name, exe = picked
        try:
            subprocess.Popen(
                [
                    exe,
                    f"--app={url}",
                    "--window-size=1024,720",
                    "--ignore-certificate-errors",
                    "--test-type",
                    f"--user-data-dir={_mirror_profile_dir(name)}",
                    "--no-first-run",
                    "--no-default-browser-check",
                ],
                creationflags=NO_WINDOW,
                close_fds=True,
            )
            note = "" if name == choice else f" (chosen {choice} not installed)"
            logger.info(f"🖥️  opened local terminal window in {name}{note}: {url}")
            return
        except OSError as exc:
            logger.warning(f"⚠️  --app launch via {exe} failed: {exc}")
    try:
        webbrowser.open(url)
        logger.info(f"🖥️  opened local terminal window (default browser, chosen {choice}): {url}")
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"⚠️  could not open local terminal window: {exc}")


def _run_in_thread(fn: Callable[[], None]) -> None:
    """Spawn a daemon thread that runs ``fn``. Seam for tests to run inline."""
    threading.Thread(target=fn, name="mirror-hwnd-poll", daemon=True).start()


# ----------------------------------------------------------- HWND tracking


def register_mirror_hwnd(sid: str, hwnd: int) -> None:
    """Stash the mirror window's HWND for later WM_CLOSE."""
    _mirror_hwnds[sid] = hwnd
    logger.debug(
        f"registered mirror HWND {hwnd} for sid {sid[:8]} "
        f"(registry now: {len(_mirror_hwnds)} entries)"
    )


def forget_mirror_hwnd(sid: str) -> None:
    """Drop any HWND stashed for ``sid`` — safe if none was ever stored."""
    _mirror_hwnds.pop(sid, None)


def _post_wm_close(win32gui: Any, hwnd: int, tag: str) -> bool:
    """``PostMessage(hwnd, WM_CLOSE)`` — True on success, False if it raised.

    ``tag`` is only for the log line (a sid prefix, or ``"orphan"``).
    """
    try:
        win32gui.PostMessage(hwnd, _WM_CLOSE, 0, 0)
        logger.debug(f"PostMessage(WM_CLOSE) → hwnd {hwnd} for {tag}")
        return True
    except Exception as exc:  # noqa: BLE001 — pywintypes.error et al.
        logger.warning(
            f"🪟 PostMessage(WM_CLOSE) → hwnd {hwnd} for {tag} failed: {exc}"
        )
        return False


def close_mirror_window(sid: str) -> bool:
    """Dismiss the PC mirror window for ``sid`` via ``WM_CLOSE``.

    Tries the HWND stashed at spawn time first; when none is stashed or
    it's already dead, falls back to a fresh ``EnumWindows`` title-scan
    for ``app-launcher-mirror-<sid>``. The close-time scan is
    what makes Stop & Close survive a webapp restart — the in-memory
    ``_mirror_hwnds`` registry is wiped on every restart, and a lost
    spawn-time poll race never registers an HWND at all. Returns ``True``
    when a ``WM_CLOSE`` was posted to some window.

    The registry entry (if any) is always dropped so a stale HWND can't
    be retried.
    """
    hwnd = _mirror_hwnds.pop(sid, None)
    try:
        import win32gui  # type: ignore
    except ImportError:
        logger.warning(
            "pywin32 not available — mirror window close skipped for "
            f"sid {sid[:8]}"
        )
        return False
    if hwnd is not None and _post_wm_close(win32gui, hwnd, sid[:8]):
        return True
    # No registered HWND, or PostMessage to it failed (restart wiped the
    # registry / window re-created / poll race lost). Scan live windows by
    # title and close a match if one is still on the desktop.
    scanned = _find_mirror_hwnd(win32gui, _MIRROR_TITLE_PREFIX + sid)
    if scanned is not None:
        logger.debug(
            f"close_mirror_window({sid[:8]}): no usable registered HWND — "
            f"close-time title-scan found hwnd {scanned}"
        )
        return _post_wm_close(win32gui, scanned, sid[:8])
    logger.debug(
        f"close_mirror_window({sid[:8]}): no HWND and no window titled "
        f"'{_MIRROR_TITLE_PREFIX + sid}' on the desktop"
    )
    return False


# SW_RESTORE from winuser.h — un-minimize (and leave a normal window as-is)
# before foregrounding. Inlined like _WM_CLOSE so callers needn't import
# win32con.
_SW_RESTORE = 9


def _is_window(win32gui: Any, hwnd: int) -> bool:
    """``IsWindow(hwnd)`` — False (never raises) if the handle is dead."""
    try:
        return bool(win32gui.IsWindow(hwnd))
    except Exception:  # noqa: BLE001 — pywintypes.error
        return False


def _bring_to_front(win32gui: Any, hwnd: int, tag: str) -> None:
    """Restore (if minimized) and foreground ``hwnd`` — best-effort, never raises.

    Windows forbids ``SetForegroundWindow`` from a background process, so the
    call may only flash the taskbar button rather than raise the window. That
    is acceptable: the point of focusing is to *avoid spawning a duplicate*
    window, not to guarantee a raise — a flashing taskbar button is a fine
    fallback. ``tag`` is a sid prefix for the log line.
    """
    try:
        win32gui.ShowWindow(hwnd, _SW_RESTORE)
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"ShowWindow(SW_RESTORE) → hwnd {hwnd} for {tag} skipped: {exc}")
    try:
        win32gui.SetForegroundWindow(hwnd)
        logger.debug(f"SetForegroundWindow → hwnd {hwnd} for {tag}")
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"SetForegroundWindow → hwnd {hwnd} for {tag} failed: {exc}")


def focus_mirror_window(sid: str) -> bool:
    """Foreground ``sid``'s existing mirror window if one is live.

    Returns ``True`` when a live mirror window for ``sid`` was found (and a
    best-effort foreground attempted), ``False`` when none exists — in which
    case the caller should spawn a fresh window. A stale registered HWND (its
    window already closed) is re-validated and dropped, then a fresh
    ``EnumWindows`` title-scan re-finds and re-registers the window — so a
    mirror opened before a webapp restart (registry wiped) is still focused,
    not duplicated.
    """
    try:
        import win32gui  # type: ignore
    except ImportError:
        logger.warning(
            "pywin32 not available — mirror window focus skipped for "
            f"sid {sid[:8]}"
        )
        return False
    hwnd = _mirror_hwnds.get(sid)
    if hwnd is not None and not _is_window(win32gui, hwnd):
        forget_mirror_hwnd(sid)
        hwnd = None
    if hwnd is None:
        hwnd = _find_mirror_hwnd(win32gui, _MIRROR_TITLE_PREFIX + sid)
        if hwnd is not None:
            register_mirror_hwnd(sid, hwnd)
    if hwnd is None:
        return False
    _bring_to_front(win32gui, hwnd, sid[:8])
    return True


def open_or_focus_mirror_window(url: str, sid: str) -> str:
    """Focus ``sid``'s existing mirror window if live, else open a fresh one.

    Returns ``"focused"`` or ``"opened"``. This is what makes a
    desktop click on an existing session row behave like the new-session
    launch — a dedicated Edge window — without ever spawning a *second* window
    for the same session: the HWND registry is keyed by sid, so a duplicate
    spawn would orphan the first window's tracked HWND and break Stop & Close.
    """
    if focus_mirror_window(sid):
        return "focused"
    open_local_terminal_window(url, sid)
    return "opened"


def close_orphan_mirror_windows(live_sids: Iterable[str]) -> int:
    """Close every Edge mirror window not backed by a live session.

    Sweeps top-level windows whose title carries the mirror marker
    ``app-launcher-mirror-`` and ``WM_CLOSE``s any whose sid isn't in
    ``live_sids``. This reconciles the orphans the in-memory HWND registry
    can't — it's dropped on every webapp restart, so mirrors opened before
    a restart would otherwise pile up forever. Returns the count closed.

    Membership is tested by marker substring (``app-launcher-mirror-<sid>``
    in the title) rather than parsing the sid out, so an Edge-wrapped title
    can't make a live window look orphaned. Callers must pass a *reliable*
    live-session list — an empty list because the session-host was
    unreachable would sweep every mirror, including live ones.
    """
    try:
        import win32gui  # type: ignore
    except ImportError:
        return 0
    live_markers = [_MIRROR_TITLE_PREFIX + s for s in live_sids]
    orphans: List[int] = []

    def _cb(hwnd: int, _extra: Any) -> bool:
        try:
            title = win32gui.GetWindowText(hwnd) or ""
        except Exception:  # noqa: BLE001
            return True
        if _MIRROR_TITLE_PREFIX in title and not any(
            marker in title for marker in live_markers
        ):
            orphans.append(hwnd)
        return True

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception as exc:  # noqa: BLE001 — pywintypes.error
        logger.debug(f"orphan mirror sweep EnumWindows failed: {exc}")
        return 0
    closed = sum(_post_wm_close(win32gui, hwnd, "orphan") for hwnd in orphans)
    if closed:
        logger.info(f"🧹 closed {closed} orphaned mirror window(s)")
    return closed


def _find_mirror_hwnd(
    win32gui: Any, target: str, title_sink: Optional[List[str]] = None
) -> Optional[int]:
    """One ``EnumWindows`` sweep → HWND of the first top-level window whose
    title contains ``target``, else ``None``.

    Substring (not exact) match because some browser modes (PWA, certain
    Edge channels) prepend the app name to the page title. When
    ``title_sink`` is given, every non-empty title seen is appended to it
    for timeout diagnostics.
    """
    found: List[int] = []

    def _cb(hwnd: int, _extra: Any) -> bool:
        if found:
            return False
        try:
            title = win32gui.GetWindowText(hwnd) or ""
        except Exception:  # noqa: BLE001
            return True
        if title and title_sink is not None:
            title_sink.append(title)
        if target in title:
            found.append(hwnd)
            return False
        return True

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception as exc:  # noqa: BLE001 — pywintypes.error
        logger.debug(f"EnumWindows failed: {exc}")
    return found[0] if found else None


def _safe_poll(sid: str) -> None:
    """Wrap ``_poll_for_mirror_hwnd`` so a thread-killing exception is logged.

    A bare ``Thread(target=fn)`` swallows any exception that escapes ``fn``
    silently, which would leave us debugging a registry that's mysteriously
    empty. Catch everything here and log it instead.
    """
    try:
        _poll_for_mirror_hwnd(sid)
    except Exception as exc:  # noqa: BLE001
        logger.exception(f"⚠️  mirror HWND poll thread crashed for sid {sid[:8]}: {exc}")


def _poll_for_mirror_hwnd(sid: str) -> None:
    """Find the top-level window whose title contains ``app-launcher-mirror-<sid>``.

    Polls ``EnumWindows`` every ~100 ms for up to ~3 s; first match wins.
    The mirror page sets its ``document.title`` on load, so we can't
    expect the window to exist immediately after spawning Edge. Uses a
    substring match rather than exact equality because some browser
    modes (PWA, certain Edge channels) prepend the app name to the
    page title.
    """
    try:
        import win32gui  # type: ignore
    except ImportError:
        logger.warning(
            "pywin32 not available — mirror window auto-close disabled"
        )
        return

    target = _MIRROR_TITLE_PREFIX + sid
    deadline = time.monotonic() + _HWND_POLL_BUDGET_SECONDS
    attempts = 0
    last_titles: List[str] = []

    while time.monotonic() < deadline:
        attempts += 1
        # Fresh sink each sweep so the timeout diagnostic stays bounded.
        last_titles = []
        hwnd = _find_mirror_hwnd(win32gui, target, last_titles)
        if hwnd is not None:
            logger.debug(
                f"found mirror HWND {hwnd} for sid {sid[:8]} "
                f"after {attempts} sweep(s)"
            )
            register_mirror_hwnd(sid, hwnd)
            return

        time.sleep(_HWND_POLL_INTERVAL_SECONDS)

    # Timeout — show a sample of what WAS enumerated so we can see if the
    # title is being set differently than expected (Edge wrapping it,
    # mirror page bypassing the isMirror branch, …).
    sample = [t for t in last_titles if t][:8]
    logger.warning(
        f"⚠️  mirror HWND lookup timed out for sid {sid[:8]} after "
        f"{attempts} sweep(s) — no top-level window title contained "
        f"'{target}'. Sample of titles seen in the last sweep: {sample}"
    )
