"""Package versions: which repos pin a versioned fleet package, how far behind, and moving them.

The list (``listing``) changes nothing. A sync run (``run``) is one repo at a time, with a
result per repo (merged, open, failed, skipped, unknown or current) and a reason. Each repo's
own gate decides and every pass whose release has a changelog entry merges, majors included; a session mid-turn skips its repo and
nothing restarts unasked.
Reference: docs/jobs/package-sync.md.
"""

#: Set to ``1``, the package sync routes only read. The disposable test webapp sets it: its
#: pinned scan root lists a real checkout, which a run would cut, merge and push.
READ_ONLY_ENV = "LAUNCHER_PACKAGE_SYNC_READ_ONLY"
