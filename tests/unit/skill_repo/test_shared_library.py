"""``src/skill_repo`` is shared byte for byte with the other launchers, so it must stay vendorable.

``.fleet.toml`` ``[provides.skill_repo]`` declares the digest of the copy other
repos hold; this tree must hash to it, and it may import only the standard
library, PyYAML (every consumer already depends on it for SKILL.md frontmatter)
and itself, or the copy would not run where it lands.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

from src.skill_repo.digest import tree_digest

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_LIBRARY = _REPO_ROOT / "src" / "skill_repo"
_THIRD_PARTY = {"yaml"}


def _declared_digest() -> str:
    text = (_REPO_ROOT / ".fleet.toml").read_text(encoding="utf-8")
    block = text.split("[provides.skill_repo]", 1)[1]
    block = re.split(r"\n\[", block, maxsplit=1)[0]
    match = re.search(r'digest\s*=\s*"([0-9a-f]{64})"', block)
    assert match, "[provides.skill_repo] has no digest"
    return match.group(1)


def test_the_library_hashes_to_the_digest_the_consumers_pin() -> None:
    assert tree_digest(_LIBRARY) == _declared_digest(), (
        "src/skill_repo changed: every launcher that vendors it must take the new copy. "
        "Print the new digest with `python -m src.skill_repo.digest`, put it in .fleet.toml "
        "[provides.skill_repo], and say in the PR which consumers must re-vendor."
    )


def test_the_library_imports_only_the_standard_library_yaml_and_itself() -> None:
    stdlib = set(sys.stdlib_module_names) | _THIRD_PARTY
    offenders = []
    for path in sorted(_LIBRARY.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = (
                [a.name for a in node.names] if isinstance(node, ast.Import)
                else [node.module or ""] if isinstance(node, ast.ImportFrom) and node.level == 0
                else []
            )
            for name in names:
                root = name.split(".")[0]
                if root not in stdlib and not name.startswith("src.skill_repo"):
                    offenders.append(f"{path.name}: {name}")
    assert not offenders, "not vendorable, imports outside the package: " + ", ".join(offenders)
