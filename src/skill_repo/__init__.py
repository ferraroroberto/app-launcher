"""One skill-repo library, shared byte for byte by every launcher that browses a skills checkout.

A skill repo is a checkout whose skills sit under ``.claude/skills`` (or
``.github/skills``), plus optional skill packs that hold more of them. The Life
OS tab here and Lite's Team OS tab both read one, so the parts that must not
drift live here once: the skill roots and their config record (:mod:`.roots`),
the path jail (:mod:`.roots`, :mod:`.links`), the recap paths (:mod:`.recap`),
the file listing and rename helpers (:mod:`.files`), the stat-keyed listing
cache (:mod:`.stat_cache`), the skill scan itself (:mod:`.skills`) and the
history-source seam (:mod:`.history`).

The package imports only the standard library, PyYAML (SKILL.md frontmatter) and itself, so the copy another
launcher holds is identical to this one and nothing here knows an app's config
or routes. ``.fleet.toml``'s ``[vendored]`` section names it as a source.
"""
