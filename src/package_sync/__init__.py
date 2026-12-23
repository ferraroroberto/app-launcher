"""Package versions: which repos pin a versioned fleet package, how far behind, and moving them.

The list (``listing``) changes nothing. A sync run (``run``) is one repo at a time, with a
result per repo (merged, open, failed, skipped, unknown or current) and a reason. Each repo's
own gate decides; a session mid-turn skips its repo and nothing restarts unasked; a pass
merges only where the repo switched auto-merge on and the bump is a patch or a minor, or, under
Update all, wherever the gate passed.
Reference: docs/jobs/package-sync.md.
"""
