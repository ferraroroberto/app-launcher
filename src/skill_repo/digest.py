"""A content digest of one copy of this package, so two launchers can prove theirs match.

``python -m src.skill_repo.digest`` prints the digest of this folder; each
launcher's ``.fleet.toml`` declares the digest of the copy it holds and a test
fails when the folder no longer hashes to it. Line endings are normalised
first, so a Windows checkout and a POSIX one agree.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from typing import Optional, Sequence


def tree_digest(folder: Path) -> str:
    """sha256 over every file under ``folder``: its relative path, then its bytes with LF endings."""
    digest = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        digest.update(path.relative_to(folder).as_posix().encode("utf-8") + b"\0")
        digest.update(path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest()


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    folder = Path(args[0]) if args else Path(__file__).resolve().parent
    if not folder.is_dir():
        print(f"not a folder: {folder}", file=sys.stderr)
        return 2
    print(tree_digest(folder))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
