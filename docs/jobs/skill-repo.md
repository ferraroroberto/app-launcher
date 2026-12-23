# The skill-repo library

`src/skill_repo/` is the code the Life OS tab here and another launcher's skills tab (Lite's Team OS) both need to browse a skills checkout. It lives once and is vendored byte for byte, so a fix lands in both instead of drifting.

## What it holds

| Module | Owns |
|---|---|
| `roots.py` | `SkillRepo`, the one config record (`engine`, `packs`, `skill_subdirs` highest precedence first, the identity folder), the path jail (`resolve`, `rel`; `resolve` refuses a drive path on every platform), pack status, `is_conversation_file`, `skill_file` |
| `skills.py` | `Skill`, `scan_skills(checkout, subdirs)`: the folders under the skill roots that are skills, their slash-command, description and icon, a duplicate folder or command shadowed by the higher-precedence root, a linked folder never read |
| `recap.py` | the `_recap` skill's ledger and proposals paths, `staleness`, `recap_status` (the payload of a recap-status route) |
| `files.py` | the text-file and skip-folder rules, `walk_files`, the slug and rename helpers |
| `stat_cache.py` | `DirListingCache`: a listing kept while its folders' mtimes hold |
| `history.py` | the history-source registry: `register_source`, `open_source` |
| `copilot_history.py` | the `"copilot"` history source: `CopilotHistory`, registered on import |
| `links.py` | `is_link`, the one symlink-or-junction test every jail shares |
| `digest.py` | `tree_digest`, so a consumer can prove its copy matches |

The package imports only the standard library, PyYAML (both launchers already depend on it for `SKILL.md` frontmatter) and itself, so a copy runs wherever it lands. `tests/unit/skill_repo/test_shared_library.py` pins that and pins the folder's digest.

## What stays per app

The webapp config, the routes, the audit event names and the index reconcile on a rename. `LifeOsLayout` is `SkillRepo` plus the config reader and the pack merge over `scan_skills`: the engine and each pack are scanned by the library, and a pack's skill wins over an engine skill with the same id. A launcher chooses its skill roots through `SkillRepo.skill_subdirs`; this app reads the `.claude` skills folder alone, Lite reads the `.github` one first and then the `.claude` one.

## History is a source

A tab reads captures through `open_source(name, **config)`. This app registers `"index"` (the Claude and Codex captures the fleet's shared parser reads) in `src/life_os/history.py`. The library itself registers `"copilot"` (`copilot_history.py`): a capture whose header names agent `copilot` and a UUID session id, which is the folder name Copilot CLI keeps under its session-state directory and what `copilot --resume=<id>` reopens. Opened with a `state_dir`, it also requires that folder's `workspace.yaml` to carry the same id before it calls the capture resumable. A capture it cannot identify (no header, another harness, a bad id, no matching folder) still reads, with a `reason` and `native: false`; a file it cannot read comes back unreadable with its reason. A harness with no source is not a silent empty history: an unknown name raises and lists the registered ones.

## Changing it

`.fleet.toml` `[provides.skill_repo]` declares the digest of the copy consumers hold. Edit the library, print the new digest with `python -m src.skill_repo.digest`, put it in `.fleet.toml`, and say in the PR which consumers must take the new copy. A consumer copies the folder, pins the digest in its own `.fleet.toml` and fails its own test when its folder hashes to another.
