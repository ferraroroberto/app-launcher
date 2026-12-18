"""What every tool shares: the spoken errors, one guarded launcher read and
one guarded write, and short plain wording for times and long text.

An answer is spoken by a vendor's voice model, so it is a small dict of plain
values and a ``message`` sentence where a list is empty; never a table, never
an id longer than the 8-character short id.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Tuple

from src.voice_connector.launcher import (
    Fetch,
    LauncherError,
    LauncherUnreachable,
    Post,
    WriteOutcomeUnknown,
)

#: The webapp did not answer at all. Never an empty list.
LAUNCHER_DOWN = "The launcher is not reachable right now, so nothing can be read."
#: The webapp answered but could not reach the session-host behind it.
SESSIONS_UNREADABLE = "The sessions cannot be read right now: the launcher cannot reach its session host."
#: The session was in the list a moment ago and is gone now.
SESSION_ENDED = "That session has ended."

#: The webapp did not answer a write at all; nothing happened.
LAUNCHER_DOWN_WRITE = "The launcher is not reachable right now, so nothing was done."
#: A write went out and no answer came back.
WRITE_UNKNOWN = (
    "The launcher did not answer in time, so it is not known whether that happened. "
    "Check before asking again."
)

#: Length of the session handle spoken and accepted back, as fleet-config's
#: chief_ops addresses sessions.
SHORT_ID = 8


class VoiceToolError(Exception):
    """A tool's refusal, spoken to the owner as it is."""


def read(fetch: Fetch, path: str, params: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """One launcher read, its failures turned into spoken errors."""
    try:
        return fetch(path, params)
    except LauncherUnreachable as exc:
        raise VoiceToolError(LAUNCHER_DOWN) from exc
    except ValueError as exc:
        # A name that cannot be part of a launcher path (launcher.READ_ROUTES).
        raise VoiceToolError("That name cannot be looked up.") from exc
    except LauncherError as exc:
        if exc.status == 404:
            raise VoiceToolError("The launcher does not know that item.") from exc
        raise VoiceToolError(f"The launcher refused the read ({exc.status}).") from exc


def write(post: Post, path: str, body: Mapping[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """One launcher write. No answer becomes a spoken error; an error status
    is left to the caller as :class:`LauncherError`, since what it means
    depends on the route."""
    try:
        return post(path, body)
    except LauncherUnreachable as exc:
        raise VoiceToolError(LAUNCHER_DOWN_WRITE) from exc
    except WriteOutcomeUnknown as exc:
        raise VoiceToolError(WRITE_UNKNOWN) from exc
    except ValueError as exc:
        raise VoiceToolError("That name cannot be used.") from exc


def refused(exc: LauncherError) -> VoiceToolError:
    """The launcher's own refusal, spoken."""
    detail = clip(exc.detail, 200)
    return VoiceToolError(f"The launcher refused that: {detail}." if detail else
                          f"The launcher refused that ({exc.status}).")


def pick(rows: List[Dict[str, Any]], ref: Any, title_of: Any, what: str) -> Dict[str, Any]:
    """The one row ``ref`` names: its number in the spoken list (from 1), its
    title exactly, or a part of the title only one row has."""
    wanted = " ".join(str(ref or "").split()).lower()
    if not wanted:
        raise VoiceToolError(f"Say which {what}: its number in the list or its title.")
    if wanted.isdigit():
        index = int(wanted) - 1
        if 0 <= index < len(rows):
            return rows[index]
        raise VoiceToolError(f"There is no {what} number {wanted}; the list has {len(rows)}.")
    titles = [" ".join(str(title_of(r) or "").split()).lower() for r in rows]
    exact = [r for r, t in zip(rows, titles) if t == wanted]
    if len(exact) == 1:
        return exact[0]
    partial = exact or [r for r, t in zip(rows, titles) if wanted in t]
    if len(partial) == 1:
        return partial[0]
    if partial:
        raise VoiceToolError(f"More than one {what} matches that. Say its number in the list.")
    raise VoiceToolError(f"No {what} matches {ref}. List them and say a number.")


def _words(text: Any) -> str:
    """Lower case, punctuation as spaces, one space between words."""
    return " ".join(re.sub(r"[^\w]+", " ", str(text or "").lower()).split())


#: Conversations spoken per page: a voice list, not an archive.
PAGE_SIZE = 15


def paged(rows: List[Dict[str, Any]], page: Any, title: Any, title_of: Any,
          what: str = "conversations") -> Tuple[List[Tuple[int, Dict[str, Any]]], Dict[str, Any]]:
    """One page of ``rows`` as ``(number, row)`` pairs, and what to say about
    the rest.

    ``number`` is the row's place in the whole list, from 1, whatever the page
    or the title filter, so :func:`pick` over the whole list finds it again.
    ``title`` keeps the rows whose title holds every one of its words.
    """
    numbered = list(enumerate(rows, start=1))
    wanted = _words(title).split()
    if wanted:
        numbered = [(n, r) for n, r in numbered if all(w in _words(title_of(r)) for w in wanted)]
    total = len(numbered)
    pages = max(1, -(-total // PAGE_SIZE))
    try:
        number = int(page) if page is not None else 1
    except (TypeError, ValueError):
        number = 1
    if number < 1:
        number = 1
    if number > pages:
        raise VoiceToolError(f"There {'is' if pages == 1 else 'are'} only {pages} "
                             f"page{'' if pages == 1 else 's'} of {what}.")
    shown = numbered[(number - 1) * PAGE_SIZE:number * PAGE_SIZE]
    info: Dict[str, Any] = {"page": number, "pages": pages, "total": total}
    if shown and pages > 1:
        more = f" Ask for page {number + 1} for older ones." if number < pages else ""
        info["message"] = f"Page {number} of {pages}: {len(shown)} of {total} {what}.{more}"
    return shown, info


def options_list(labels: List[str]) -> str:
    """``"1 Yes; 2 No"``: the options as a voice model reads them out."""
    return "; ".join(f"{n} {clip(label, 80)}" for n, label in enumerate(labels, start=1))


def choose(labels: List[str], choice: Any) -> int:
    """The index of the one option ``choice`` names: its number ("2",
    "option 2"), its label, or words only one label holds. Never a guess:
    no match or several is a spoken error that lists the options."""
    wanted = _words(choice)
    if not wanted:
        raise VoiceToolError(f"Say which option. The options are: {options_list(labels)}. Nothing was sent.")
    number = re.fullmatch(r"(?:option |number )?(\d+)", wanted)
    if number:
        index = int(number.group(1)) - 1
        if 0 <= index < len(labels):
            return index
        raise VoiceToolError(f"There is no option {number.group(1)}. The options are: "
                             f"{options_list(labels)}. Nothing was sent.")
    words = [_words(label) for label in labels]
    exact = [i for i, w in enumerate(words) if w == wanted]
    found = exact or [i for i, w in enumerate(words) if f" {wanted} " in f" {w} "]
    if len(found) == 1:
        return found[0]
    if found:
        several = options_list(labels)
        raise VoiceToolError(f"More than one option matches {clip(choice, 60)}. The options are: {several}. "
                             "Say its number. Nothing was sent.")
    raise VoiceToolError(f"No option matches {clip(choice, 60)}. The options are: {options_list(labels)}. "
                         "Nothing was sent.")


def cut_middle(text: Any, limit: int) -> Tuple[str, bool]:
    """``(text, cut)``: ``text`` on one line, its middle cut out past
    ``limit`` characters. The end of a command is what changes something,
    so it is kept as surely as the start."""
    flat = " ".join(str(text or "").split())
    if len(flat) <= limit:
        return flat, False
    head = limit // 2
    return f"{flat[:head].rstrip()} … {flat[-(limit - head):].lstrip()}", True


def short_id(session_id: Any) -> str:
    return str(session_id or "")[:SHORT_ID]


def age_words(seconds: Any) -> str:
    """``"4 minutes"``, ``"2 hours"``; ``""`` when unknown."""
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds < 0:
        return ""
    minutes = int(seconds // 60)
    if minutes < 1:
        return "under a minute"
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} hour{'s' if hours != 1 else ''}"
    days = hours // 24
    return f"{days} days"


def clip(text: Any, limit: int) -> str:
    """``text`` on one line, cut at a word under ``limit`` characters."""
    flat = " ".join(str(text or "").split())
    if len(flat) <= limit:
        return flat
    cut = flat[:limit].rsplit(" ", 1)[0] or flat[:limit]
    return cut.rstrip(" ,;:.") + "…"
