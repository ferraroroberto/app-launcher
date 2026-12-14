"""Run the vendored static ratchet with an ignore list that fits on Windows.

``static_ratchet.py`` passes two ``--ignore`` globs per ``[vendored]`` entry to
jscpd, and ``npx`` is a ``.cmd`` file, so past about 8,000 characters
``cmd.exe`` refuses the command and the check ends "not confirmed". A glob for
a ``_vendored/`` folder repeats what ``[static_ratchet] exclude`` already says
with ``**/_vendored/**``, so those are left out; what is scanned is unchanged.
"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path

# The vendored script sits beside this one, also when a test imports this module.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import static_ratchet  # noqa: E402

COVERING_GLOB = "**/_vendored/**"
_declared_globs = static_ratchet.vendored_globs


def uncovered_globs(toml_text: str) -> tuple[str, ...]:
    """The vendored globs the configured exclude does not already cover."""
    globs = _declared_globs(toml_text)
    configured = tomllib.loads(toml_text).get("static_ratchet", {}).get("exclude", [])
    if COVERING_GLOB not in configured:
        return globs
    return tuple(glob for glob in globs if "/_vendored/" not in glob)


if __name__ == "__main__":
    static_ratchet.vendored_globs = uncovered_globs
    sys.exit(static_ratchet.main(sys.argv[1:]))
