"""The lane wake trail: did each lane's turn end reach the chief?

Settings > Diagnostics shows, for each chief-managed lane of the chosen window,
its newest turn ends and what became of each. A lane that sat idle did so for
one of two reasons, and the lane's ``cause`` says which:

* **A**: a turn end was never published, so nothing could wake the chief;
* **B**: the newest turn end was published and handled, then the lane waited;
* **unknown**: the evidence does not settle it, with the reason.

Read-only, from what is already on disk. fleet-config's hook keeps no log, so a
turn end is read from the lane's own Claude transcript (one ``stop_hook_summary``
record each) and set against the hook's ``.turn-end-<sid>`` stamp, which holds
the time of the last one it published and nothing older. An event file still in
the mailbox was not acked; one that is gone was taken, provided
``chief-doorbell.log`` shows the webapp saw it. A source that is missing or
cannot be read makes whatever rests on it ``unknown``, never a clean result.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Tuple

from src._json_io import read_json_or
from src.board.live.state import read_sessions_state
from src.chief import fleet_constants
from src.chief.lanes import lane_handover, ring_log
from src.monitoring import log_window
from src.session_view.reading.claude_folders import claude_project_folders_all_spellings

logger = logging.getLogger(__name__)

DOORBELL_LOG_NAME = "chief-doorbell.log"
#: Lanes and turn ends per lane, bounded so the whole card fits one phone screenshot, also with
#: the older-lanes count line and Apple's wider system font.
MAX_LANES = 7
MAX_TURNS = 2
#: A quieter spell than this after an unpublished turn end is a lane that carried on.
MISSED_AFTER_S = 120.0
#: The hook stamps while it runs and the transcript records the turn end once every hook
#: is done: 0.1-0.6 s later across 61 lanes here. The other sign is clock rounding.
MATCH_BEFORE_S, MATCH_AFTER_S = 1.0, 10.0
#: The webapp logs a published event within 4 minutes here, an autopilot pass included.
SEEN_WITHIN_S = 600.0
#: A lane's transcript opens 4-11 s after its dispatch is recorded.
OPENS_WITHIN_S = 90.0
#: Holds a transcript's first timestamp and its opening prompt.
_HEAD_BYTES = 128 * 1024
#: Weeks of doorbell lines.
_LOG_TAIL_BYTES = 4 * 1024 * 1024
SHORT_SID = 8

PUBLISHED = "published"
DEBOUNCED = "debounced"
NOT_PUBLISHED = "not published"
OVERWRITTEN = "stamp overwritten"
UNKNOWN = "unknown"

_MARK = re.compile(r"^\.(?:(?P<turn>turn-end)-(?P<sid>[^.]+)|(?P<end>session-end|stopped)-(?P<ended>.+)\.stamp)$")
_FIRST_STAMP = re.compile(r'"timestamp":\s*"([^"]+)"')
_NEW_EVENT = re.compile(r"chief autopilot \(.*new worker event")
_PASS = re.compile(r"closed=(\d+) left=(\d+) unknown=(\d+)")
_PENDING = re.compile(r"\bpending=[1-9]")
_EMPTY = "skip: mailbox empty"


@dataclass(frozen=True)
class Sources:
    """Every place the trail reads."""

    inbox: Path
    registry: Path
    sessions_state: Path
    projects_dir: Path
    doorbell_log: Path
    #: The hook's own drop rule in seconds; ``None`` when it could not be read.
    debounce_s: Optional[int]


@dataclass
class Turn:
    at: datetime
    verdict: str
    #: Seconds after the last published turn end, for a debounced one.
    since: Optional[int] = None
    ring: Optional[str] = None
    #: Why the newest lost ring failed, in plain words; ``None`` when its line does not say.
    ring_why: Optional[str] = None
    chief: Optional[str] = None


@dataclass
class Lane:
    sid: str
    ref: str = ""
    agent: str = ""
    repo: str = ""
    number: Any = None
    dispatched_at: Optional[datetime] = None
    #: The hook's last published turn end.
    stamp: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    ended_how: str = ""
    #: Why its own turn ends could not be read; empty when they were.
    unread: str = ""
    turns: List[Turn] = field(default_factory=list)
    #: It has turn ends older than the shown window.
    older_turns: bool = False

    @property
    def last_at(self) -> Optional[datetime]:
        times = [t.at for t in self.turns] + [t for t in (self.dispatched_at, self.ended_at, self.stamp) if t]
        return max(times, default=None)


@dataclass
class _Doorbell:
    ok: bool
    lines: List[Tuple[datetime, str]] = field(default_factory=list)


@dataclass
class _Mailbox:
    """The turn-end events nobody acked: ``(sid, published, claimed)``."""

    ok: bool
    events: List[Tuple[str, datetime, bool]] = field(default_factory=list)


def _local(raw: Any) -> Optional[datetime]:
    """An ISO instant as this PC's local time, the clock the log lines use."""
    try:
        return datetime.fromtimestamp(datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp())
    except (ValueError, OSError, OverflowError):
        return None


def _seconds(later: datetime, earlier: datetime) -> float:
    return (later - earlier).total_seconds()


# ---- sources ------------------------------------------------------------------


def _read_doorbell(path: Path, opens: datetime) -> _Doorbell:
    """The doorbell log since ``opens``; not ``ok`` when it does not reach back that far."""
    try:
        whole = path.stat().st_size <= _LOG_TAIL_BYTES
        lines = log_window.tail(path, _LOG_TAIL_BYTES)
    except OSError as exc:
        logger.warning(f"⚠️ lane wake trail: {path.name} unreadable ({type(exc).__name__})")
        return _Doorbell(ok=False)
    dated = [(at, line) for line in lines if (at := log_window.line_time(line))]
    reaches = whole or bool(dated and dated[0][0] <= opens)
    return _Doorbell(ok=reaches, lines=[(at, line) for at, line in dated if at >= opens])


def _read_mailbox(inbox: Path) -> _Mailbox:
    box = _Mailbox(ok=True)
    for folder, claimed in ((inbox, False), (inbox / ".claimed", True)):
        try:
            paths = [p for p in folder.iterdir() if p.suffix == ".json" and not p.name.startswith(".")]
        except OSError as exc:
            # The chief makes the claim folder with its first claim.
            box.ok = box.ok and claimed and isinstance(exc, FileNotFoundError)
            continue
        for path in paths:
            event = read_json_or(path, None, "chief mailbox event", expect=dict)
            if event is None:
                # One that is gone was claimed or acked meanwhile.
                box.ok = box.ok and not path.exists()
                continue
            at = _local(event.get("ts")) if event.get("kind") == "turn-end" else None
            if at:
                box.events.append((str(event.get("launcher_sid") or ""), at, claimed))
    return box


def _read_lanes(sources: Sources, opens: datetime) -> Tuple[List[Lane], bool, bool]:
    """``(lanes, lane marks read, stamps read)``: every lane the registry or a fresh stamp names."""
    rows = lane_handover.read_marks(sources.registry)
    lanes: Dict[str, Lane] = {}
    for sid, row in (rows or {}).items():
        row = row if isinstance(row, dict) else {}
        repo, number = str(row.get("repo") or ""), row.get("number")
        ref = f"{repo}#{number}" if repo and number else repo
        lanes[sid] = Lane(sid, ref, str(row.get("agent") or "").lower(), repo, number, _local(row.get("dispatched_at")))
    try:
        marks = [(m, p) for p in sources.inbox.iterdir() if (m := _MARK.match(p.name))]
    except OSError as exc:
        logger.warning(f"⚠️ lane wake trail: stamps unreadable ({type(exc).__name__})")
        return list(lanes.values()), rows is not None, False
    stamps_ok = True
    for mark, path in marks:
        sid = mark["sid"] or mark["ended"]
        try:
            at = datetime.fromtimestamp(path.stat().st_mtime)
        except OSError:
            stamps_ok = stamps_ok and sid not in lanes
            continue
        if sid not in lanes:
            if at < opens:
                continue
            lanes[sid] = Lane(sid)
        _apply_mark(lanes[sid], mark["turn"] or mark["end"], at)
    return list(lanes.values()), rows is not None, stamps_ok


def _apply_mark(lane: Lane, kind: str, at: datetime) -> None:
    if kind == "turn-end":
        lane.stamp = at
        return
    lane.ended_at = min(at, lane.ended_at) if lane.ended_at else at
    if kind == "stopped" or not lane.ended_how:
        lane.ended_how = "the chief stopped the lane" if kind == "stopped" else "the lane ended"


# ---- a lane's own turn ends ---------------------------------------------------


def _opened_for(path: Path, lane: Lane) -> bool:
    """Whether ``path`` is the conversation ``lane``'s dispatch started: opened right after it,
    on its issue. Raises ``OSError``."""
    with open(path, "rb") as fh:
        head = fh.read(_HEAD_BYTES).decode("utf-8", errors="replace")
    first = _FIRST_STAMP.search(head)
    at = _local(first[1]) if first else None
    if at is None or lane.dispatched_at is None or abs(_seconds(at, lane.dispatched_at)) > OPENS_WITHIN_S:
        return False
    return re.search(rf'/issue-\w+[^"]{{0,60}}\b{re.escape(str(lane.number))}\b', head) is not None


def _find_transcript(lane: Lane, projects_dir: Path) -> Optional[Path]:
    """The one conversation ``lane``'s dispatch opened, or ``None`` for none or several.
    Raises ``OSError``."""
    if not lane.repo or not lane.number or lane.dispatched_at is None:
        return None
    since = lane.dispatched_at.timestamp() - OPENS_WITHIN_S
    folders = claude_project_folders_all_spellings(str(projects_dir / lane.repo)) or []
    found = [p for folder in folders for p in folder.glob("*.jsonl")
             if p.stat().st_mtime >= since and _opened_for(p, lane)]
    return found[0] if len(found) == 1 else None


def _turn_ends(path: Path) -> Iterator[datetime]:
    """When each turn of the conversation ended. Raises ``OSError``."""
    with open(path, "rb") as fh:
        for line in fh:
            if b'"stop_hook_summary"' not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("subtype") == "stop_hook_summary" and not row.get("isSidechain"):
                if at := _local(row.get("timestamp")):
                    yield at


def judge(ends: List[datetime], stamp: Optional[datetime], debounce_s: Optional[int]) -> List[Turn]:
    """Each turn end with what the hook made of it, oldest first.

    The stamp proves one turn end published and every later one not. An earlier
    one's stamp is gone: it is ``debounced`` when the hook's own rule drops it,
    else only known to be overwritten.
    """
    ends = sorted(ends)
    proven = None
    if stamp:
        proven = next((t for t in ends if -MATCH_BEFORE_S <= _seconds(t, stamp) <= MATCH_AFTER_S), stamp)
        ends = sorted({*ends, proven})
    turns: List[Turn] = []
    last: Optional[datetime] = None
    for at in ends:
        since = int(_seconds(at, last)) if last else None
        dropped = since is not None and debounce_s is not None and since < debounce_s
        if at == proven:
            turns.append(Turn(at, PUBLISHED))
        elif dropped:
            turns.append(Turn(at, DEBOUNCED, since=since))
            continue
        else:
            turns.append(Turn(at, OVERWRITTEN if proven and at < proven else NOT_PUBLISHED))
            if turns[-1].verdict == NOT_PUBLISHED:
                continue
        last = at
    return turns


def _read_turns(lane: Lane, sources: Sources, live: Mapping[str, Mapping[str, Any]]) -> None:
    """Fill ``lane.turns``, or say in ``lane.unread`` why its own turn ends are not known."""
    row = live.get(lane.sid) or {}
    agent = lane.agent or str(row.get("agent") or "").lower()
    ends: List[datetime] = []
    if agent != "claude":
        lane.unread = "only a Claude lane records its own turn ends"
    else:
        try:
            named = str(row.get("transcript_path") or "")
            path = Path(named) if named else _find_transcript(lane, sources.projects_dir)
            if path is None:
                lane.unread = "its conversation could not be told apart"
            else:
                ends = list(_turn_ends(path))
        except OSError as exc:
            logger.warning(f"⚠️ lane wake trail: a transcript is unreadable ({type(exc).__name__})")
            lane.unread = "its conversation could not be read"
    # Before the dispatch the session was not the chief's; after a stop the hook is silent on purpose.
    ends = [t for t in ends if (lane.dispatched_at is None or t >= lane.dispatched_at)
            and (lane.ended_at is None or t <= lane.ended_at)]
    lane.turns = judge(ends, lane.stamp, sources.debounce_s)


# ---- what followed ------------------------------------------------------------


def _follow(turn: Turn, lane: Lane, mailbox: _Mailbox, doorbell: _Doorbell) -> None:
    """Whether a ring and a chief turn followed the published ``turn``."""
    stamp = lane.stamp or turn.at
    after = [(at, line) for at, line in doorbell.lines if at >= stamp.replace(microsecond=0)]
    soon = [(at, line) for at, line in after if _seconds(at, stamp) <= SEEN_WITHIN_S]
    passed = next(((at, line) for at, line in soon if _NEW_EVENT.search(line)), None)
    waiting = [claimed for sid, at, claimed in mailbox.events
               if sid == lane.sid and abs(_seconds(at, stamp)) <= MATCH_AFTER_S]
    counts = _PASS.search(passed[1]) if passed else None
    if waiting:
        turn.chief = "claimed" if waiting[0] else "none"
    elif not (mailbox.ok and doorbell.ok) or not (passed or any(_PENDING.search(line) for _, line in soon)):
        turn.chief = UNKNOWN
    elif counts and int(counts[1]) and not int(counts[2]) and not int(counts[3]):
        # The pass closed all it found, so the chief was never due a ring.
        turn.chief = "autopilot"
        return
    else:
        turn.chief = "handled"
    if not doorbell.ok:
        turn.ring = UNKNOWN
        return
    opened = passed[0] if passed else stamp
    until = next((at for at, line in after if at >= opened and _EMPTY in line), None)
    rings = [line for at, line in after if until is None or at <= until]
    lost = [line for line in rings if ring_log.RING_LOST.search(line)]
    if any(ring_log.RANG.search(line) for line in rings):
        turn.ring = "rang"
    elif lost:
        turn.ring, turn.ring_why = "failed", ring_log.read_why(lost[-1])
    else:
        turn.ring = "none"


def _quiet_s(lane: Lane, index: int, now: datetime) -> float:
    """Seconds from a turn end to the lane's next one, its end, or now."""
    if index + 1 < len(lane.turns):
        until = lane.turns[index + 1].at
    else:
        until = lane.ended_at or now
    return _seconds(until, lane.turns[index].at)


def duration(seconds: float) -> str:
    minutes = int(max(0.0, seconds) // 60)
    if not minutes:
        return f"{int(max(0.0, seconds))}s"
    return f"{minutes // 60}h {minutes % 60}m" if minutes >= 60 else f"{minutes}m"


_NOT_HANDLED = {
    "none": "the chief has not taken it",
    "claimed": "the chief claimed it but has not finished",
    UNKNOWN: "nothing shows whether the chief got it",
}


def classify(lane: Lane, now: datetime, *, stamps_ok: bool) -> Tuple[str, str]:
    """``(cause, why)``: ``A``, ``B`` or ``unknown``."""
    if not stamps_ok:
        return UNKNOWN, "the turn-end stamps could not be read"
    if lane.unread:
        return UNKNOWN, lane.unread
    if not lane.turns:
        return UNKNOWN, "no turn end in this window" if lane.older_turns else "no turn end yet"
    quiet = [_quiet_s(lane, i, now) for i in range(len(lane.turns))]
    missed = [(quiet[i], t) for i, t in enumerate(lane.turns) if t.verdict in (DEBOUNCED, NOT_PUBLISHED)]
    if missed:
        longest, turn = max(missed, key=lambda pair: pair[0])
        if longest >= MISSED_AFTER_S:
            how = "debounced, " if turn.verdict == DEBOUNCED else ""
            return "A", f"turn end {how}not published, quiet {duration(longest)}"
        if missed[-1][1] is lane.turns[-1] and lane.ended_at is None:
            return UNKNOWN, "the last turn end was not published, moments ago"
    index = next((i for i, t in enumerate(lane.turns) if t.verdict == PUBLISHED), None)
    if index is None:
        return UNKNOWN, "no published turn end in this window"
    if why := _NOT_HANDLED.get(lane.turns[index].chief or UNKNOWN):
        return UNKNOWN, f"turn end published; {why}"
    return "B", f"published and handled, then quiet {duration(quiet[index])}"


# ---- the trail ----------------------------------------------------------------


def _lane_row(lane: Lane, cause: str, why: str, now: datetime) -> Dict[str, Any]:
    idle = int(_seconds(now, lane.turns[-1].at)) if lane.turns and lane.ended_at is None else None
    return {
        "lane": lane.ref or lane.sid[:SHORT_SID], "cause": cause, "why": why, "idle_s": idle,
        "ended": lane.ended_how or None,
        "turns": [{"at": t.at.isoformat(timespec="seconds"), "verdict": t.verdict, "since_s": t.since,
                   "ring": t.ring, "ring_why": t.ring_why, "chief": t.chief}
                  for t in reversed(lane.turns[-MAX_TURNS:])],
        "earlier": max(0, len(lane.turns) - MAX_TURNS),
    }


def _in_window(lanes: List[Lane], opens: datetime) -> List[Lane]:
    """The lanes with anything since ``opens``, newest first, each cut to its turn ends since then."""
    kept = []
    for lane in lanes:
        at = lane.last_at
        if at is None or at < opens:
            continue
        shown = [t for t in lane.turns if t.at >= opens]
        lane.older_turns = len(shown) < len(lane.turns)
        lane.turns = shown
        kept.append((at, lane))
    return [lane for _, lane in sorted(kept, key=lambda pair: pair[0], reverse=True)]


def build(sources: Sources, minutes: int, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The trail over the last ``minutes``: when it was built, ``lanes`` newest first, and the
    ``unreadable`` sources by name."""
    now = now or datetime.now()
    opens = now - timedelta(minutes=minutes)
    lanes, marks_ok, stamps_ok = _read_lanes(sources, opens)
    state = read_sessions_state(sources.sessions_state)
    live = {str(row.get("launcher_session_id")): row
            for row in [*state["ended_rows"].values(), *state["rows"].values()] if row.get("launcher_session_id")}
    # A lane that ended before the window opened has nothing to show in it.
    lanes = [lane for lane in lanes if lane.ended_at is None or lane.ended_at >= opens]
    for lane in lanes:
        _read_turns(lane, sources, live)
    doorbell, mailbox = _read_doorbell(sources.doorbell_log, opens), _read_mailbox(sources.inbox)
    newest = _in_window(lanes, opens)
    out = []
    for lane in newest[:MAX_LANES]:
        for turn in lane.turns:
            if turn.verdict == PUBLISHED:
                _follow(turn, lane, mailbox, doorbell)
        cause, why = classify(lane, now, stamps_ok=stamps_ok)
        out.append(_lane_row(lane, cause, why, now))
    states = {"turn-end stamps": stamps_ok, "lane marks": marks_ok, "chief mailbox": mailbox.ok,
              "doorbell log": doorbell.ok, "session states": state["available"],
              "the hook's drop rule": sources.debounce_s is not None}
    return {"built_at": now.isoformat(timespec="seconds"), "minutes": minutes,
            "lanes": out, "more": max(0, len(newest) - MAX_LANES),
            "unreadable": [name for name, ok in states.items() if not ok]}


def build_from_config(cfg: Any, minutes: int) -> Dict[str, Any]:
    """The trail over the paths ``cfg`` names (``WebappConfig``)."""
    return build(Sources(
        inbox=Path(cfg.chief_inbox_dir), registry=Path(cfg.chief_managed_file),
        sessions_state=Path(cfg.sessions_state_file), projects_dir=Path(cfg.projects_dir),
        doorbell_log=log_window.LOG_DIR / DOORBELL_LOG_NAME,
        debounce_s=fleet_constants.turn_end_debounce_seconds(cfg.fleet_config_dir)), minutes)
