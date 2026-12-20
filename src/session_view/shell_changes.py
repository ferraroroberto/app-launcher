"""Files a shell command removed or moved, read from the command text.

The session's *Changed files* is folded from the agent's own edit steps, which
never see ``rm``, ``git rm``, ``mv`` or ``git mv`` run in a shell. This reads
those four off a recorded command so the fold can list them as ``D`` / ``R``.

Best effort by design: the text is all there is, so a path that depends on the
shell (a glob, a variable, a substitution, ``xargs``, ``find -delete``) is not
guessed — the command counts as *unsure* and the panel says so, pointing at
the repo diff, which reads the disk instead. Only paths inside the session's
project folder are reported; a temp file removed elsewhere is not a change to
this work.
"""

from __future__ import annotations

import posixpath
import re
import shlex
from typing import List, NamedTuple, Optional, Tuple

_SEPARATORS = frozenset({"&&", "||", ";", "|", "&", "(", ")", "|&", ";;"})
_WRAPPERS = frozenset({"sudo", "command", "time", "nohup", "builtin"})
_DYNAMIC = re.compile(r"[*?\[\]$`{}~]")
# A cheap pre-check on raw text so the fold parses only commands that can matter.
MAY_CHANGE_FILES = re.compile(r"(?<![\w.-])(?:rm|mv)(?![\w.-])|\s-delete\b")
_INDIRECT = frozenset({"xargs", "find", "parallel"})
_GIT_VALUE_OPTIONS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})


class FileOp(NamedTuple):
    """One removal (``dest`` None) or move, with absolute forward-slash paths."""
    via: str                  # "rm" | "git rm" | "mv" | "git mv"
    src: str
    dest: Optional[str] = None


def _slashes(path: str) -> str:
    return path.replace("\\", "/")


def _windows(project: str) -> bool:
    return bool(re.match(r"^[A-Za-z]:", project))


def _is_absolute(path: str, cwd: str) -> bool:
    return bool(re.match(r"^[A-Za-z]:/", path)) or (path.startswith("/") and not _windows(cwd))


def _absolute(path: str, cwd: str) -> str:
    """``path`` made absolute against ``cwd``. A Git Bash drive path
    (``/c/dir``) becomes ``C:/dir`` when the project is a Windows folder."""
    path = _slashes(path)
    if _windows(cwd):
        drive = re.match(r"^/([A-Za-z])(?:/|$)", path)
        if drive:
            path = drive.group(1).upper() + ":" + path[2:]
    if _is_absolute(path, cwd):
        return posixpath.normpath(path)
    return posixpath.normpath(posixpath.join(cwd, path))


def _inside(path: str, project: str) -> bool:
    root = _slashes(project).rstrip("/").lower()
    return path.lower().startswith(root + "/")


def _tokens(command: str) -> List[str]:
    """Shell words of ``command``, with ``&&`` ``;`` ``|`` and the like as
    their own tokens and a newline read as ``;``. Raises ValueError on an
    unbalanced quote. A heredoc body is dropped: it is text, not commands."""
    head = command.split("<<", 1)[0]
    lex = shlex.shlex(head.replace("\r", "").replace("\n", " ; "), posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""
    return list(lex)


def _segments(tokens: List[str]) -> List[List[str]]:
    out: List[List[str]] = [[]]
    for tok in tokens:
        if tok in _SEPARATORS:
            out.append([])
        else:
            out[-1].append(tok)
    return [s for s in out if s]


def _words(segment: List[str]) -> List[str]:
    """The command's own words: leading ``VAR=value`` and wrappers dropped,
    and everything from a redirection on."""
    words = list(segment)
    while words and (words[0] in _WRAPPERS or re.match(r"^[A-Za-z_]\w*=", words[0])):
        words.pop(0)
    for i, word in enumerate(words):
        if i and set(word) <= set("<>&|"):
            # `2>&1` arrives as `2`, `>&`, `1`: the fd number goes with it.
            return words[:i - 1] if words[i - 1].isdigit() else words[:i]
    return words


def _split_flags(args: List[str]) -> Tuple[List[str], List[str]]:
    """``(flags, operands)``: flags up to ``--``, operands after the first
    non-flag (rm and mv take flags anywhere, so each non-flag is an operand)."""
    flags: List[str] = []
    operands: List[str] = []
    ended = False
    for arg in args:
        if ended:
            operands.append(arg)
        elif arg == "--":
            ended = True
        elif arg.startswith("-") and len(arg) > 1:
            flags.append(arg)
        else:
            operands.append(arg)
    return flags, operands


def _into(dest: str, src: str, is_dir) -> str:
    return posixpath.join(dest, posixpath.basename(src.rstrip("/"))) if is_dir(dest) else dest


def file_ops(command: str, project: Optional[str], is_dir=lambda _p: False) -> Tuple[List[FileOp], bool]:
    """``(ops, unsure)``: the removals and moves ``command`` makes inside
    ``project``, and whether it also does something it could not name.

    ``is_dir(path)`` says whether a path is a directory now, to tell
    ``mv a dir`` (into it) from ``mv a b`` (a rename).
    """
    if not project or not MAY_CHANGE_FILES.search(command):
        return [], False
    try:
        segments = _segments(_tokens(command))
    except ValueError:
        return [], True
    cwd = _slashes(project).rstrip("/")
    ops: List[FileOp] = []
    unsure = False
    for segment in segments:
        words = _words(segment)
        if not words:
            continue
        head = words[0]
        if head == "cd":
            target = words[1] if len(words) == 2 and not _DYNAMIC.search(words[1]) and words[1] != "-" else None
            if target is None:
                cwd = ""        # a later relative path has nowhere to resolve
            elif cwd:
                cwd = _absolute(target, cwd)
            elif _is_absolute(_slashes(target), project):
                cwd = _absolute(target, project)
            continue
        if head in _INDIRECT:
            unsure = unsure or bool(MAY_CHANGE_FILES.search(" ".join(words)) or "-delete" in words)
            continue
        via = head
        args = words[1:]
        if head == "git":
            dir_override: Optional[str] = None
            while args and args[0].startswith("-"):
                opt = args.pop(0)
                if opt in _GIT_VALUE_OPTIONS and args:
                    value = args.pop(0)
                    if opt == "-C":
                        dir_override = value
            if not args or args[0] not in ("rm", "mv"):
                continue
            via = "git " + args[0]
            args = args[1:]
            base = cwd if dir_override is None else (_absolute(dir_override, cwd) if cwd else "")
        elif head in ("rm", "mv"):
            base = cwd
        else:
            continue
        flags, operands = _split_flags(args)
        if not base:
            unsure = True       # a cd the fold could not follow
            continue
        if "--cached" in flags:
            continue            # leaves the file on disk
        if via.endswith("mv") and any(f in ("-t", "--target-directory") or f.startswith("--target-directory=")
                                      for f in flags):
            unsure = True
            continue
        if not operands or any(_DYNAMIC.search(o) for o in operands):
            unsure = True
            continue
        paths = [_absolute(o, base) for o in operands]
        if via.endswith("rm"):
            ops.extend(FileOp(via, p) for p in paths if _inside(p, project))
            continue
        if len(paths) < 2:
            unsure = True
            continue
        *sources, dest = paths
        for src in sources:
            target = _into(dest, src, is_dir) if len(sources) == 1 else posixpath.join(dest, posixpath.basename(src))
            if not _inside(src, project):
                continue
            ops.append(FileOp(via, src, target if _inside(target, project) else None))
    return ops, unsure
