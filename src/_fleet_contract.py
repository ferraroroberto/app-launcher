"""Load a fleet-config contract module from a path.

The one loader both ``active_issue_claims`` and ``quota_usage`` must use —
same ``lru_cache``, same ``spec_from_file_location`` /
``module_from_spec`` / ``exec_module`` sequence, same ``ImportError``
guard — so neither caller re-derives its own copy and silently drifts on
the loading semantics; each only varies the internal module-name alias and
the error message.

Both import a *contract* module out of the fleet-config checkout rather
than vendoring its logic, so the launcher and fleet-config cannot drift on
what a claim or a quota snapshot means. The alias keeps the two loaded
modules distinct in ``sys.modules`` terms.
"""

from __future__ import annotations

import importlib.util
import sys
from functools import lru_cache
from pathlib import Path
from types import ModuleType


# Room for every contract the launcher loads, so no poll re-executes one.
@lru_cache(maxsize=16)
def load_fleet_contract(path_text: str, alias: str, label: str) -> ModuleType:
    """Import ``path_text`` as a module named ``alias``.

    ``label`` names the caller in the ``ImportError`` a missing or
    unloadable contract raises, so the failure still says which contract it
    was. Cached like the two copies it replaces: a missing fleet-config
    checkout is a steady state under a five-second board poll.
    """
    path = Path(path_text)
    # security-exempt: every caller joins the owner's configured fleet-config folder with a constant file name
    spec = importlib.util.spec_from_file_location(alias, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"{label} contract loader unavailable")
    module = importlib.util.module_from_spec(spec)
    # A contract that declares a @dataclass looks its own module up by name
    # while it executes, so the alias has to resolve before exec_module runs.
    sys.modules[alias] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(alias, None)
        raise
    return module
