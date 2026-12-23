"""Coding tab: answering a Copilot CLI session's pending ``ask_user`` from the
Chat pane's question card, for ``POST .../answer`` in ``session_screen``.

Claude Code's and Antigravity's pickers take a fixed key per option, so their
answer is built once and typed. Copilot's form takes no digits: the cursor
starts on the default, Ctrl+N / Ctrl+P walk it, Space ticks and Enter accepts
the field. So the answer is worked through one field at a time: read the
screen, write what brings it to the answer, read it again, and press Enter
only once it shows exactly that (:mod:`src.session_view.screen.copilot_ask_screen`),
then see the Enter taken. Raw keys, never ``/input``: the form takes
keystrokes, and ``/input`` frames text as a paste.

A phone's terminal can be too short for the form: once the Other box opens
below the list, the list leaves the screen and the field can no longer be
read. So while an answer is typed the PTY is made tall enough for the whole
form, and given back its size afterwards. Another viewer may take the size
back mid-answer; it is then grown once more.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import (
    Any,
    AsyncIterator,
    Awaitable,
    Callable,
    Dict,
    List,
    Optional,
    Set,
    Tuple,
    Type,
)

from fastapi import HTTPException

from app.webapp.route_pools import SESSION_FILES, SESSION_HOST, run_on
from app.webapp.routers._helpers import audit_off_loop
from src import audit
from src.clients import session as session_client
from src.session_view.screen import copilot_ask_screen as form_screen
from src.session_view.screen.copilot_ask import (
    AnswerError,
    AskForm,
    Target,
    form_from_arguments,
    pending_call,
    targets,
)
from src.session_view.screen.vt_screen import read_vt_screen
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)

TypeKeys = Callable[[int, str, List[Tuple[str, bool]]], Awaitable[None]]

# The card shows a refusal as-is, so each is worded for the reader. Every
# failure after a write says "partly sent": the card then keeps the answer
# locked rather than offer a retry that would type over a half-set form.
_NOT_SHOWN = ("The terminal doesn't show this question where it can be answered, so nothing "
              "was sent: try again in a moment, or answer it in the terminal")
_BUSY = "This question is already being answered"
_PARTLY_SENT = "Answer only partly sent: check the terminal"
_NOT_PRESSED = "Answer only partly sent, Enter was not pressed: check the terminal"
_NOT_ACCEPTED = "Answer only partly sent: the terminal shows it but did not take Enter, press Enter there"

# How long the terminal gets to show a write's effect, and how often it is
# looked at: a repaint caught half-way must not be taken for the result.
_SETTLE_S = 2.5
_POLL_S = 0.25
# Writes one field may take besides two per option (one to scroll it into view,
# one to toggle it): the text box's. Past this the form is not behaving as read.
_MAX_WRITES = 10

# Rows the form takes besides its question and options: Copilot's own header
# and prompt lines, the field's tab and title, the Other row, the hint line
# (two once it wraps) and the Other box between its rules.
_FORM_CHROME_ROWS = 24
# Columns a list row's marks take before its label.
_ROW_INDENT = 6
# A form taller than this is typed at this height: the reader still walks a
# list that scrolls, and a taller screen only costs every read more.
_MAX_ANSWER_ROWS = 200

# The event log's tail read for the question still waiting: Copilot writes a
# few KB per tool event, and the question is the newest call.
_TAIL_BYTES = 256 * 1024

# Sessions with an answer being typed: two cards typing into one form at once
# would answer it with a mix of both.
_answering: Set[str] = set()


class _Stopped(Exception):
    """The terminal stopped showing what the answer needs; says how."""


class _NotAccepted(Exception):
    """Enter went in and the form still shows the same answer."""


async def _screen(cfg: WebappConfig, session: Dict[str, Any]) -> Optional[List[str]]:
    return await read_vt_screen(
        cfg.session_host_port, str(session.get("session_id")),
        int(session.get("rows") or 40), int(session.get("cols") or 120),
    )


def _pending_id(path: Path) -> Optional[str]:
    """The id of the ``ask_user`` call the event log's tail leaves waiting.
    Raises :class:`OSError` when the log can't be read: that is no answer."""
    with open(path, "rb") as handle:
        size = handle.seek(0, 2)
        handle.seek(max(0, size - _TAIL_BYTES))
        lines = handle.read().decode("utf-8", errors="replace").splitlines()
    objects = []
    # A tail cut mid-file starts on a torn line.
    for raw in lines[1 if size > _TAIL_BYTES else 0:]:
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if isinstance(obj, dict):
            objects.append(obj)
    call = pending_call(objects)
    return call["id"] if call else None


async def _closed(path: Path, call_id: str) -> bool:
    """Whether the event log no longer leaves ``call_id`` waiting; ``False``
    when the log can't be read."""
    try:
        return await run_on(SESSION_FILES, _pending_id, path) != call_id
    except OSError:
        return False


class _Typist:
    """Types one answer into one session's form. ``sent`` counts the writes,
    ``entered`` the Enters among them; ``confirmed`` once the log shows the
    question closed."""

    def __init__(
        self, cfg: WebappConfig, session: Dict[str, Any], form: AskForm,
        closed: Callable[[], Awaitable[bool]], type_keys: TypeKeys,
    ) -> None:
        self.cfg, self.session, self.form, self.closed = cfg, session, form, closed
        self.type_keys = type_keys
        self.sid = str(session.get("session_id"))
        self.sent = self.entered = 0
        self.confirmed = False
        self.home: Optional[Tuple[int, int]] = None  # the size to give back
        self._remade = False

    def size(self) -> Tuple[int, int]:
        return int(self.session.get("rows") or 0), int(self.session.get("cols") or 0)

    async def make_room(self, index: int = 0) -> None:
        """Grow the PTY to show the whole form, remembering the size it had."""
        rows, cols = self.size()
        tall = _rows_needed(self.form, cols) if rows and cols else 0
        if tall > rows and await _resize(self, tall, cols):
            logger.info("ℹ️ answer %s: terminal %dx%d grown to %d rows for the form",
                        self.sid[:8], rows, cols, tall)
            self.home = (rows, cols)
            self.session = {**self.session, "rows": tall}
            await self.repainted(index)

    async def _remake_room(self, index: int) -> bool:
        """Once per answer: whether the PTY was resized under us, and room was
        made again at its new size (the Terminal view, or another device)."""
        if self._remade:
            return False
        try:
            now = await run_on(SESSION_HOST, session_client.get_session,
                               self.cfg.session_host_port, self.sid)
        except session_client.SessionHostError:
            return False
        rows, cols = int(now.get("rows") or 0), int(now.get("cols") or 0)
        if not (rows and cols) or (rows, cols) == self.size():
            return False
        logger.info("ℹ️ answer %s: terminal resized to %dx%d mid-answer", self.sid[:8], rows, cols)
        self._remade, self.home = True, None
        self.session = {**self.session, "rows": rows, "cols": cols}
        await self.make_room(index)
        return True

    async def _write(self, data: str) -> None:
        await self.type_keys(self.cfg.session_host_port, self.sid, [(data, False)])
        self.sent += 1

    async def _lines(self) -> List[str]:
        return await _screen(self.cfg, self.session) or []

    async def _field(self, index: int) -> form_screen.Screen:
        """Field ``index`` once the terminal shows it."""
        loop = asyncio.get_running_loop()
        end = loop.time() + _SETTLE_S
        # request-budget-exempt: a one-shot wait inside an answer someone is sending, capped by _SETTLE_S
        while True:
            lines = await self._lines()
            screen = form_screen.read_form(lines, self.form, index)
            if screen is not None:
                return screen
            if loop.time() >= end:
                if not await self._remake_room(index):
                    rows, cols = self.size()
                    raise _Stopped(f"field {index + 1} not readable on a {rows}x{cols} screen "
                                   f"({form_screen.glimpse(lines)})")
                end = loop.time() + _SETTLE_S
            await asyncio.sleep(_POLL_S)

    async def _changed(self, index: int, before: form_screen.Screen) -> form_screen.Screen:
        """Field ``index`` once it differs from ``before`` and two reads agree."""
        loop = asyncio.get_running_loop()
        end = loop.time() + _SETTLE_S
        last: Optional[form_screen.Screen] = None
        # request-budget-exempt: a one-shot wait inside an answer someone is sending, capped by _SETTLE_S
        while True:
            screen = await self._field(index)
            if screen != before and screen == last:
                return screen
            # Two reads at least: making room again can outlast the settle time.
            if last is not None and loop.time() >= end:
                raise _Stopped(f"field {index + 1} did not take the keys")
            last = screen
            await asyncio.sleep(_POLL_S)

    async def _set_field(self, index: int, target: Target) -> form_screen.Screen:
        """Bring field ``index`` to ``target``; the screen that shows it."""
        field = self.form.fields[index]
        screen = known = await self._field(index)
        settled = False
        for _ in range(_MAX_WRITES + 2 * len(field.labels)):
            settled = settled or form_screen.box_settled(field, target, screen)
            data = form_screen.next_write(field, target, known, settled)
            if data is None:
                return screen
            await self._write(data)
            screen = await self._changed(index, screen)
            known = form_screen.remember(known, screen)
        raise _Stopped(f"field {index + 1} did not settle")

    async def _accept(self, index: int, shown: form_screen.Screen) -> None:
        """Press Enter on the screen that shows the answer, and see it taken.
        The submitting Enter goes in once more when the form still shows that
        answer; an earlier field's does not, since a late repaint would let the
        second one accept the next field unseen."""
        submits = index + 1 == len(self.form.fields)
        for _ in range(2 if submits else 1):
            await self._write(form_screen.ENTER)
            self.entered += 1
            if not await self._still_shows(index, shown, submits):
                return
        raise _NotAccepted()

    async def _still_shows(self, index: int, shown: form_screen.Screen, submits: bool) -> bool:
        """Whether the form still shows ``shown`` after the settle time, with
        the question still waiting."""
        loop = asyncio.get_running_loop()
        end = loop.time() + _SETTLE_S
        # request-budget-exempt: a one-shot wait inside an answer someone is sending, capped by _SETTLE_S
        while True:
            if submits and await self.closed():
                self.confirmed = True
                return False
            screen = form_screen.read_form(await self._lines(), self.form, index)
            if not submits and screen != shown:
                return False
            if loop.time() >= end:
                return screen == shown
            await asyncio.sleep(_POLL_S)

    async def repainted(self, index: int) -> None:
        """Wait, up to the settle time, for two reads of field ``index`` to
        agree: a resize is followed by a repaint, and a frame caught half-way
        must not be the one the answer starts from."""
        loop = asyncio.get_running_loop()
        end, last = loop.time() + _SETTLE_S, None
        # request-budget-exempt: a one-shot wait inside an answer someone is sending, capped by _SETTLE_S
        while True:
            screen = form_screen.read_form(await self._lines(), self.form, index)
            if (screen is not None and screen == last) or loop.time() >= end:
                return
            last = screen
            await asyncio.sleep(_POLL_S)

    async def answer(self, wanted: List[Target]) -> None:
        for index, target in enumerate(wanted):
            await self._accept(index, await self._set_field(index, target))


def _rows_needed(form: AskForm, cols: int) -> int:
    """Rows that show the whole form, its tallest field and the Other box
    included, on a terminal ``cols`` wide."""
    width = max(cols - _ROW_INDENT, 10)

    def lines(text: str) -> int:
        return -(-len(text) // width)

    tallest = max((lines(f.description) + sum(lines(label) for label in f.labels)
                   for f in form.fields), default=0)
    return min(lines(form.message) + tallest + _FORM_CHROME_ROWS, _MAX_ANSWER_ROWS)


async def _resize(typist: _Typist, rows: int, cols: int) -> bool:
    try:
        await run_on(SESSION_HOST, session_client.resize, typist.cfg.session_host_port,
                     typist.sid, rows, cols)
    except session_client.SessionHostError as exc:
        logger.info("ℹ️ answer %s: resize to %dx%d failed: %s", typist.sid[:8], rows, cols, exc)
        return False
    return True


@asynccontextmanager
async def _room_for_form(typist: _Typist) -> AsyncIterator[None]:
    """Make the PTY tall enough for the whole form while the answer is typed,
    then give it its size back, unless another viewer set one meanwhile."""
    await typist.make_room()
    try:
        yield
    finally:
        if typist.home:
            await _give_back(typist, *typist.home)


async def _give_back(typist: _Typist, rows: int, cols: int) -> None:
    try:
        now = await run_on(SESSION_HOST, session_client.get_session,
                           typist.cfg.session_host_port, typist.sid)
    except session_client.SessionHostError as exc:
        logger.info("ℹ️ answer %s: size not given back, session unreadable: %s", typist.sid[:8], exc)
        return
    if (now.get("rows"), now.get("cols")) != typist.size():
        logger.info("ℹ️ answer %s: the terminal was resized to %sx%s meanwhile, so it keeps that",
                    typist.sid[:8], now.get("rows"), now.get("cols"))
        return
    await _resize(typist, rows, cols)


async def answer(
    cfg: WebappConfig, session: Dict[str, Any], path: Path, pending: Dict[str, Any],
    answers: Any, type_keys: TypeKeys, partial_error: Type[Exception],
) -> Dict[str, Any]:
    """Type the card's ``answers`` into the form of ``pending`` (the call the
    event log leaves waiting, already checked against the card's id).

    ``type_keys`` writes raw keys to the PTY and raises ``partial_error``
    (carrying ``sent`` and ``detail``) when its socket fails. ``delivered`` is
    ``"confirmed"`` once the event log shows the question closed, else
    ``"unconfirmed"``: Enter went in on a screen that showed the answer and the
    form left it. A 409 means nothing was typed; a failure after a write is a
    502, since the form has to be looked at.
    """
    form = form_from_arguments(pending.get("input"))
    try:
        wanted = targets(form, answers)
    except AnswerError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if str(session.get("kind") or "pty") == "remote":
        raise HTTPException(
            status_code=409,
            detail="Chat can't see a detached session's screen, so nothing was sent: "
                   "answer it in the PC console",
        )
    sid = str(session.get("session_id"))
    if sid in _answering:
        raise HTTPException(status_code=409, detail=_BUSY)
    _answering.add(sid)
    try:
        typist = _Typist(cfg, session, form, lambda: _closed(path, pending["id"]), type_keys)
        await _type_answer(typist, wanted, partial_error)
    finally:
        _answering.discard(sid)
    return {"ok": True, "delivered": "confirmed" if typist.confirmed else "unconfirmed",
            "steps": typist.sent, "kind": "pty"}


async def _type_answer(typist: _Typist, wanted: List[Target], partial_error: Type[Exception]) -> None:
    """Type the answer, or raise an :class:`HTTPException` saying how far it
    got: nothing sent, not accepted, or partly sent."""
    sid, why, socket_failed, ignored = typist.sid, "", False, False
    try:
        async with _room_for_form(typist):
            await typist.answer(wanted)
    except _Stopped as exc:
        why = str(exc)
    except _NotAccepted:
        why, ignored = "Enter was not accepted", True
    except partial_error as exc:
        typist.sent += int(getattr(exc, "sent", 0))
        why, socket_failed = str(getattr(exc, "detail", exc)), True
    # Counts and screen facts only, never the answer, which may be private.
    outcome = "error" if why else "confirmed" if typist.confirmed else "unverified"
    await audit_off_loop(
        audit.session_log, sid, "answer", kind="pty", steps=typist.sent, reason=outcome,
        detail=why[:200],
    )
    if not why:
        logger.info("⌨️ answer %s typed into Copilot's form (%d writes, %s)", sid[:8], typist.sent, outcome)
        return
    # A warning, so the reason is on disk: the tray discards the webapp's info lines.
    logger.warning("⚠️ answer %s stopped after %d writes (%d Enter): %s",
                   sid[:8], typist.sent, typist.entered, why[:200])
    if typist.sent == 0:
        raise HTTPException(
            status_code=502 if socket_failed else 409,
            detail="Answer not sent: nothing reached the question" if socket_failed else _NOT_SHOWN,
        )
    if ignored:
        raise HTTPException(status_code=502, detail=_NOT_ACCEPTED)
    raise HTTPException(status_code=502, detail=_PARTLY_SENT if typist.entered else _NOT_PRESSED)
