"""The design-review synthetic instance (#1227): synthetic data only, and it cleans up after itself.

``scripts/design_review_synthetic.py`` boots a throwaway app-launcher that
fleet-config's ``/design-review --synthetic`` walks. The pure tests pin that
everything it seeds is synthetic and self-consistent: every config path lives
under its temp root, the Life OS skill, job and app resolve through the
production readers, and the Board state row joins the stub session exactly,
so Chat renders the synthetic transcript. The integration test boots the
real thing once (Windows only: the stub shim is a ``.cmd``) and checks the
launcher contract end to end, including that closing stdin stops the
servers and deletes the temp tree.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

from scripts import design_review_states as states
from scripts import design_review_synthetic as syn
from scripts import synthetic_gh
from src.board.live import sessions as board_sessions
from src.chief.lanes import playbooks
from src.clients import github as github_client
from src.inspiration import ideas
from src.jobs.registry.config import load_jobs
from src.launching.channel_profiles import label_profile_id, load_channel_profiles
from src.session_view.reading.transcript import claude_entries
from src.skill_repo.skills import scan_skills
from src.subprocess_flags import NO_WINDOW
from src.webapp_settings.chief_gates import load_gate_hosts

REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
PATH_FIELDS = ("projects_dir", "apps_scan_root", "life_os_dir", "fleet_config_dir", "sessions_state_file",
               "rate_limits_file", "chief_plan_file", "context_filter_mode_file", "context_filter_log_file")


def _seed(tmp_path: Path) -> syn.Paths:
    app = tmp_path / "app"
    (app / "config").mkdir(parents=True)
    return syn.seed(tmp_path, app, session_host_port=50001, webapp_port=50002)


def _lines(path: Path):
    raw, pos, out = path.read_bytes(), 0, []
    for chunk in raw.split(b"\n"):
        if chunk.strip():
            out.append((pos, chunk.decode("utf-8")))
        pos += len(chunk) + 1
    return out


def test_every_data_path_is_under_the_temp_root(tmp_path: Path) -> None:
    p = _seed(tmp_path)
    cfg = json.loads(p.webapp_config.read_text(encoding="utf-8"))
    root = tmp_path.resolve()
    for field in PATH_FIELDS:
        assert root in Path(cfg[field]).resolve().parents, f"{field} escapes the temp root: {cfg[field]}"
    assert cfg["session_host_port"] == 50001 and cfg["port"] == 50002 and cfg["host"] == "127.0.0.1"
    assert {cfg["voice_transcriber_url"], cfg["photo_ocr_url"], cfg["llm_hub_url"]} == {syn.CLOSED_URL}
    assert not cfg["notify_on_failure"] and not cfg["telegram_bot_token"] and not cfg["claude_show_local_window"]
    env = syn.isolated_env(p, 50001)
    for key in ("USERPROFILE", "HOME", "CLAUDE_CONFIG_DIR", "LAUNCHER_AUDIT_DIR", "LAUNCHER_UPLOAD_ROOT",
                "LAUNCHER_STARTUP_DIR", "LAUNCHER_WEBAPP_CONFIG"):
        assert root in Path(env[key]).resolve().parents, f"{key} escapes the temp root: {env[key]}"
    assert env["LAUNCHER_SESSION_HOST_PORT"] == "50001"  # marks the instance disposable (src/instance_role.py)
    # #1286: the Board's GitHub refresh runs the synthetic gh out of the copy, never the real CLI.
    gh = json.loads(env[github_client.GH_CMD_ENV])
    assert gh[1:] == [str(p.app / "scripts" / "synthetic_gh.py")] and root in Path(env["GH_CONFIG_DIR"]).resolve().parents
    assert cfg["github_owner"] == synthetic_gh.OWNER
    jobs = json.loads((p.app / "config" / "jobs.json").read_text(encoding="utf-8"))["jobs"]
    apps = json.loads((p.app / "config" / "apps.json").read_text(encoding="utf-8"))["apps"]
    assert all(root in Path(j["script_path"]).resolve().parents for j in jobs)
    assert all(root in Path(a["bat_path"]).resolve().parents for a in apps)


def test_seeded_data_resolves_through_the_production_readers(tmp_path: Path) -> None:
    p = _seed(tmp_path)
    assert [s.name for s in scan_skills(p.life_os)] == [syn.SKILL_NAME]
    jobs = load_jobs(p.app / "config" / "jobs.json").jobs
    assert [j.id for j in jobs] == ["synthetic-weekly-report"] and jobs[0].schedule.type == "weekly"
    kinds = [e["kind"] for e in claude_entries(_lines(p.transcript))]
    assert kinds == ["user", "assistant", "tool_call", "assistant", "assistant"], kinds


def test_named_states_are_held_by_the_production_readers(tmp_path: Path) -> None:
    """The walk clicks on the word of ``STATES=``: each file-backed name must read back as real data."""
    p = _seed(tmp_path)
    cfg = json.loads(p.webapp_config.read_text(encoding="utf-8"))

    board = ideas.read_board_ideas(cfg["fleet_config_dir"], cfg["github_owner"])
    assert board["state"] == "ok" and [i["id"] for i in board["ideas"]] == ["synthetic-idea"]
    assert load_gate_hosts(cfg) == states.GATE_HOSTS
    profiles, problems = load_channel_profiles(p.app / "config" / "channel_profiles.json")
    assert [x.id for x in profiles] == ["demo"] and not problems
    # The seeded session must belong to no profile, or the bot reads as running and the heal loop acts on it.
    assert label_profile_id(states.CHANNEL_SESSION_LABEL) not in {x.id for x in profiles}
    rows = json.loads((tmp_path / "audit" / "briefs" / "playbooks.json").read_text(encoding="utf-8"))
    assert all(playbooks.clean_name(r["name"]) == r["name"] and r["text"] for r in rows.values()) and rows
    assert (p.project / "docs" / "summary.md").is_file() and "`docs/summary.md`" in p.transcript.read_text(encoding="utf-8")


def test_state_row_joins_the_stub_session_exactly(tmp_path: Path) -> None:
    p = _seed(tmp_path)
    live = [{"session_id": "stub-sid", "kind": "pty", "agent": "claude", "project_dir": str(p.project),
             "name": syn.PROJECT_NAME, "alive": True, "started_at": "2026-09-24T10:00:00Z"}]
    row = board_sessions.state_row_for_session(live, syn.state_rows(p, "stub-sid"), "stub-sid")
    assert row is not None and row["transcript_path"] == str(p.transcript)
    assert board_sessions.state_row_for_session(live, syn.state_rows(p, "other-sid"), "stub-sid") is None


@pytest.mark.skipif(sys.platform != "win32", reason="the stub session's claude shim is a .cmd")
def test_synthetic_no_go_lets_the_walk_open_a_board_session_card() -> None:
    """#1633: a Board session card is an ``.action-row-main`` whose tap only toggles the drawer.

    A bare ``.action-row-main`` in the synthetic ``no_go`` refuses the Chat and
    Terminal steps' first click (``NO_GO``), so COMP-18 reads unmeasured: the
    walk never reaches a rendered transcript. The veto must spare the session
    card's own class; the rendered card carrying it is asserted in
    tests/e2e/board/test_board_tab.py.
    """
    import tomllib

    fleet = tomllib.loads((REPO_ROOT / ".fleet.toml").read_text(encoding="utf-8"))
    review = fleet["design"]["review"]
    no_go = review["synthetic"]["no_go"]
    assert ".action-row-main" not in no_go
    vetoed = [s for s in no_go if s.startswith(".action-row-main")]
    assert vetoed == [".action-row-main" + "".join(f":not({spared})" for spared in (
        ".board-card-session", ".lifeos-convo-row .action-row-main", ".board-plan-row .action-row-main",
        ".job-row .action-row-main", "#lifeOsFileList .lifeos-file-row .action-row-main"))]
    # The live list keeps the bare veto: a live walk never opens a session's drawer.
    assert ".action-row-main" in review["no_go"]
    chat = next(s for s in review["extra_steps"] if s["id"] == "session-chat")
    assert chat["synthetic"] is True and chat["clicks"][0] == ".board-item[data-session-id] .board-card"


def test_walk_step_selectors_name_classes_and_ids_the_app_still_has() -> None:
    """#3495: a step clicking a removed control silently stops measuring its surface."""
    import tomllib

    review = tomllib.loads((REPO_ROOT / ".fleet.toml").read_text(encoding="utf-8"))["design"]["review"]
    static = REPO_ROOT / "app" / "webapp" / "static"
    source = "".join(f.read_text(encoding="utf-8") for f in static.rglob("*") if f.suffix in (".js", ".html"))
    selectors = [c for s in review["extra_steps"] for c in s.get("clicks", [s.get("click", "")])]
    names = {n for c in selectors for n in re.findall(r"[.#]([A-Za-z][\w-]*)", c)}
    assert not sorted(n for n in names if not re.search(rf"(?<![\w-]){n}(?![\w-])", source))


@pytest.mark.windows_only
def test_launcher_contract_end_to_end() -> None:
    proc = subprocess.Popen([sys.executable, "scripts/design_review_synthetic.py"], cwd=REPO_ROOT,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                            encoding="utf-8", creationflags=NO_WINDOW)
    try:
        lines = {}
        while "URL" not in lines:
            line = proc.stdout.readline()
            assert line, f"launcher exited ({proc.wait()}) before printing URL="
            key, _, value = line.strip().partition("=")
            lines[key] = value

        def get(path: str) -> dict:
            with urllib.request.urlopen(lines["URL"] + path, timeout=30) as res:
                return json.loads(res.read().decode("utf-8"))

        sid = lines["SESSION"]
        assert lines["STATES"].split(",") == list(states.STATES)
        sessions = {s["session_id"]: s.get("label") or "" for s in get("/api/claude-code/sessions")["sessions"]}
        assert sorted(sessions.values()) == ["", states.CHANNEL_SESSION_LABEL] and sessions[sid] == ""
        assert get("/api/inspiration/ideas")["state"] == "ok"
        assert [p["name"] for p in get("/api/board/playbooks")["playbooks"]] == ["Synthetic playbook"]
        assert [e["kind"] for e in get(f"/api/claude-code/sessions/{sid}/transcript")["entries"]] == [
            "user", "assistant", "tool_call", "assistant", "assistant"]
        assert sid in json.dumps(get("/api/board"))
        assert [s["name"] for s in get("/api/life-os/skills")["skills"]] == [syn.SKILL_NAME]
        # #1286: the Board's GitHub refresh reads the synthetic gh, so no real repo reaches a walk.
        req = urllib.request.Request(lines["URL"] + "/api/board/github/refresh", data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=60) as res:
            assert json.loads(res.read().decode("utf-8"))["error"] is None
        board = get("/api/board")
        github_cards = [c for col in ("backlog", "other", "done") for c in board["columns"][col] if c.get("kind") != "job"]
        assert github_cards and {c["repo"] for c in github_cards} == {synthetic_gh.REPO}, sorted({c["repo"] for c in github_cards})
        assert [j["id"] for j in get("/api/jobs")["jobs"]] == ["synthetic-weekly-report"]
    finally:
        proc.stdin.close()
        rc = proc.wait(timeout=120)
    assert rc == 0
    assert not Path(lines["ROOT"]).exists(), "the temp tree must be gone once stdin closes"
