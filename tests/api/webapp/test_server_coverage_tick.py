"""Lifespan gating for the Jobs missed-fire coverage tick (issue #697).

The tick is what makes coverage independent of the Jobs tab being open — the
two real incidents (`config-map` / `sota-watch` with no registered task at
all) survived weeks precisely because nothing looked when nobody was looking.

But it must never run on a *disposable* instance: the e2e / verify-before-ship
autoboot webapp, pointed at a scratch config, would otherwise push a real
Pushover/Telegram alert to the user's phone every time the gate runs — the
same class of bug as #278's mirror-window slaughter, and identified by the
same ``LAUNCHER_SESSION_HOST_PORT`` marker.

That marker alone was too narrow (#736): a webapp booted out of a git
worktree carries the real config and real credentials but resolves its run
history under its own empty ``webapp/jobs/``, so it read "every scheduled
fire was missed" and pushed three false alerts to the phone on 2026-08-10.
The gate is now the broader :func:`src.instance_role.canonical_instance`.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.webapp import server
from src import instance_role
from src.webapp_config import SESSION_HOST_PORT_ENV


def _app(**cfg_kw) -> SimpleNamespace:
    defaults = {"jobs_coverage_interval_minutes": 60}
    defaults.update(cfg_kw)
    return SimpleNamespace(state=SimpleNamespace(webapp_config=SimpleNamespace(**defaults)))


@pytest.fixture(autouse=True)
def _no_canonical_override(monkeypatch):
    """Never let the ambient environment decide the instance's role."""
    monkeypatch.delenv(instance_role.CANONICAL_OVERRIDE_ENV, raising=False)


def _primary_checkout(tmp_path):
    """A directory shaped like a primary checkout: ``.git`` is a directory."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _linked_worktree(tmp_path):
    """A directory shaped like a linked worktree: ``.git`` is a *file*."""
    (tmp_path / ".git").write_text(
        "gitdir: E:/sample/app-launcher/.git/worktrees/app-launcher-wt-727\n",
        encoding="utf-8",
    )
    return tmp_path


class TestIntervalCoercion:
    def test_missing_key_falls_back_to_the_schema_default(self):
        assert server._coverage_interval_minutes(SimpleNamespace()) == 60.0

    def test_zero_disables(self):
        assert server._coverage_interval_minutes(
            SimpleNamespace(jobs_coverage_interval_minutes=0)
        ) == 0.0

    def test_garbage_disables_rather_than_raising(self):
        assert server._coverage_interval_minutes(
            SimpleNamespace(jobs_coverage_interval_minutes="soon")
        ) == 0.0


class TestCanonicalInstancePredicate:
    """The role predicate itself (#736), independent of the lifespan."""

    def test_primary_checkout_is_canonical(self, tmp_path, monkeypatch):
        monkeypatch.delenv(SESSION_HOST_PORT_ENV, raising=False)
        canonical, reason = instance_role.canonical_instance(
            _primary_checkout(tmp_path)
        )
        assert canonical is True
        assert reason == instance_role.REASON_CANONICAL

    def test_linked_worktree_is_not_canonical(self, tmp_path, monkeypatch):
        monkeypatch.delenv(SESSION_HOST_PORT_ENV, raising=False)
        canonical, reason = instance_role.canonical_instance(
            _linked_worktree(tmp_path)
        )
        assert canonical is False
        assert reason == instance_role.REASON_LINKED_WORKTREE

    def test_root_without_git_stands_down_rather_than_guessing(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.delenv(SESSION_HOST_PORT_ENV, raising=False)
        canonical, reason = instance_role.canonical_instance(tmp_path)
        assert canonical is False
        assert reason == instance_role.REASON_ROOT_UNVERIFIABLE

    def test_disposable_marker_wins_over_a_forcing_override(
        self, tmp_path, monkeypatch
    ):
        # The e2e/verify autoboot exemption must be unconditional — an
        # override must never re-arm the gate's throwaway webapp.
        monkeypatch.setenv(SESSION_HOST_PORT_ENV, "54321")
        monkeypatch.setenv(instance_role.CANONICAL_OVERRIDE_ENV, "1")
        canonical, reason = instance_role.canonical_instance(
            _primary_checkout(tmp_path)
        )
        assert canonical is False
        assert reason == instance_role.REASON_DISPOSABLE

    def test_override_can_silence_a_second_clone(self, tmp_path, monkeypatch):
        monkeypatch.delenv(SESSION_HOST_PORT_ENV, raising=False)
        monkeypatch.setenv(instance_role.CANONICAL_OVERRIDE_ENV, "0")
        canonical, reason = instance_role.canonical_instance(
            _primary_checkout(tmp_path)
        )
        assert canonical is False
        assert reason == instance_role.REASON_FORCED_OFF

    def test_override_can_arm_a_root_with_no_git(self, tmp_path, monkeypatch):
        monkeypatch.delenv(SESSION_HOST_PORT_ENV, raising=False)
        monkeypatch.setenv(instance_role.CANONICAL_OVERRIDE_ENV, "true")
        canonical, reason = instance_role.canonical_instance(tmp_path)
        assert canonical is True
        assert reason == instance_role.REASON_FORCED_ON

    def test_this_very_checkout_matches_its_own_git_shape(self, monkeypatch):
        # The regression guard's other half: whatever the predicate does to
        # synthetic roots, it must classify the checkout it is *actually*
        # running in correctly.
        #
        # The expectation is derived, not hardcoded (#740). Linked worktrees
        # are how this fleet does concurrent same-repo work, so this file is
        # routinely run from one; asserting a flat `True` here passes only in
        # the primary tree and fails every worktree agent — which is exactly
        # what happened to #737's gate run.
        monkeypatch.delenv(SESSION_HOST_PORT_ENV, raising=False)
        expected = (
            (True, instance_role.REASON_CANONICAL)
            if (instance_role.PROJECT_ROOT / ".git").is_dir()
            else (False, instance_role.REASON_LINKED_WORKTREE)
        )
        assert instance_role.canonical_instance() == expected


@pytest.mark.asyncio
class TestLifespanGate:
    async def _run_lifespan(self, app, monkeypatch):
        created = []
        real_create_task = asyncio.create_task

        def _spy(coro, *a, **k):
            task = real_create_task(coro, *a, **k)
            # The jobs snapshot tick (#1324) and the header's load sampler
            # (#1522) start on every instance; they are pinned by the
            # *_runs_on_every_instance tests below. The chief doorbell (#1645)
            # and the relay idle close are canonical-only, pinned in their own
            # tests, as is the night auto-restart. All are named
            # tick_forever, so their module tells them apart.
            module = coro.cr_frame.f_globals.get("__name__") if coro.cr_frame else ""
            if coro.__qualname__ == "tick_forever" and module == "src.jobs.history.snapshot":
                self.snapshot_ticks.append(task)
            elif coro.__qualname__ == "tick_forever" and module == "src.system_load":
                self.load_ticks.append(task)
            elif coro.__qualname__ == "tick_forever" and module == "app.webapp.loop_lag":
                self.lag_ticks.append(task)
            elif coro.__qualname__ == "ListenerSampler.tick_forever":
                self.listener_ticks.append(task)
            elif coro.__qualname__ == "watch_forever" and module == "src.monitoring.stall_watch":
                self.stall_watches.append(task)
            elif coro.__qualname__ == "DemandCache.tick_forever":
                self.demand_ticks.append(task)
            elif coro.__qualname__ == "tick_forever" and module in (
                    "app.webapp.chief_doorbell", "app.webapp.chief_fallback",
                    "app.webapp.relay_idle_close",
                    "app.webapp.channel_heal", "app.webapp.supervisor",
                    "app.webapp.worktree_sweep",
                    "src.process_auto_restart", "src.chief.events.machine_critical",
                    "src.board.live.state_reconcile", "src.desktop.prevent_lock",
                    "app.webapp.web_push_watch", "app.webapp.tunnel_expiry",
                    "app.webapp.coding_flow_tick", "app.webapp.package_go_live",
                    "app.webapp.routers.life_os.life_os_names"):
                self.doorbell_ticks.append(task)
                self.canonical_modules.append(module)
            elif coro.__qualname__ == "resume_answer_jobs":
                # The Board answers a restart left waiting: run once, canonical only.
                self.doorbell_ticks.append(task)
                self.canonical_modules.append(module)
            elif coro.__qualname__ == "run_all" and module == "src.snapshots.read_snapshot":
                pass  # the slow reads' startup fill: every instance
            elif coro.__qualname__ == "fetch_tick_forever":
                self.fetch_ticks.append(task)
            else:
                created.append(task)
            return task

        self.snapshot_ticks = []
        self.load_ticks = []
        self.lag_ticks = []
        self.stall_watches = []
        self.demand_ticks = []
        self.listener_ticks = []
        self.doorbell_ticks = []
        self.canonical_modules = []
        self.fetch_ticks = []
        monkeypatch.setattr(server.asyncio, "create_task", _spy)
        # Never let the real tick body run — it would sleep two minutes and
        # then shell out to schtasks.
        monkeypatch.setattr(
            server, "_coverage_tick", lambda a: asyncio.sleep(3600)
        )
        monkeypatch.setattr(
            server, "_reconcile_orphan_mirror_windows", _noop_async
        )
        async with server._lifespan(app):
            pass
        return created

    async def test_jobs_snapshot_tick_runs_on_every_instance(self, monkeypatch):
        """Unlike the coverage tick, the jobs snapshot tick (#1324) is not
        gated on the canonical checkout: /api/jobs and /api/board read the
        snapshot on every instance, and the tick only walks while they poll.
        It is cancelled with the lifespan like the others."""
        monkeypatch.setenv(SESSION_HOST_PORT_ENV, "54321")  # disposable
        await self._run_lifespan(_app(), monkeypatch)
        assert len(self.snapshot_ticks) == 1
        assert self.snapshot_ticks[0].cancelled()

    async def test_the_stall_watch_runs_on_every_instance(self, monkeypatch):
        """It idles by itself where stderr is not the webapp's log, as in a test run."""
        monkeypatch.setenv(SESSION_HOST_PORT_ENV, "54321")  # disposable
        await self._run_lifespan(_app(), monkeypatch)
        assert len(self.stall_watches) == 1
        assert self.stall_watches[0].done()

    async def test_the_stall_watch_runs_on_every_instance(self, monkeypatch):
        """It idles by itself where stderr is not the webapp's log, as in a test run."""
        monkeypatch.setenv(SESSION_HOST_PORT_ENV, "54321")  # disposable
        await self._run_lifespan(_app(), monkeypatch)
        assert len(self.stall_watches) == 1
        assert self.stall_watches[0].done()

    async def test_system_load_sampler_runs_on_every_instance(self, monkeypatch):
        """The header's CPU reading (#1522) polls on every instance, so its
        sampler starts on every instance too (it only samples while polled),
        and is cancelled with the lifespan like the others."""
        monkeypatch.setenv(SESSION_HOST_PORT_ENV, "54321")  # disposable
        await self._run_lifespan(_app(), monkeypatch)
        assert len(self.load_ticks) == 1
        assert self.load_ticks[0].cancelled()

    async def test_port_listeners_sampler_runs_on_every_instance(self, monkeypatch):
        """The Apps tab's listener list reads the sampler's cache on every instance, so
        its tick starts on every instance (it scans only while the list is read) and is
        cancelled with the lifespan like the others."""
        monkeypatch.setenv(SESSION_HOST_PORT_ENV, "54321")  # disposable
        await self._run_lifespan(_app(), monkeypatch)
        assert len(self.listener_ticks) == 1
        assert self.listener_ticks[0].cancelled()

    async def test_loop_lag_monitor_runs_on_every_instance(self, monkeypatch):
        """The event-loop lag monitor idles until its switch is on, on any instance."""
        monkeypatch.setenv(SESSION_HOST_PORT_ENV, "54321")  # disposable
        await self._run_lifespan(_app(), monkeypatch)
        assert len(self.lag_ticks) == 1
        assert self.lag_ticks[0].cancelled()

    async def test_polled_snapshots_refresh_on_every_instance(self, monkeypatch):
        """/api/version, the health light, the channel list, the context filter, the quota rows and
        the next lanes to start are read on every instance, so their snapshots tick on every instance (each only rebuilds while its
        route is polled) and are cancelled with the lifespan."""
        monkeypatch.setenv(SESSION_HOST_PORT_ENV, "54321")  # disposable
        await self._run_lifespan(_app(), monkeypatch)
        assert len(self.demand_ticks) == 6
        assert all(task.cancelled() for task in self.demand_ticks)

    async def test_git_fetch_cadence_never_starts_on_a_disposable_instance(self, monkeypatch):
        """The Projects fetch cadence makes network calls, so a gate webapp never starts it."""
        monkeypatch.setenv(SESSION_HOST_PORT_ENV, "54321")  # disposable
        await self._run_lifespan(_app(), monkeypatch)
        assert self.fetch_ticks == []

    async def test_git_fetch_cadence_starts_and_cancels_on_the_canonical_instance(self, monkeypatch):
        monkeypatch.delenv(SESSION_HOST_PORT_ENV, raising=False)
        monkeypatch.setattr(
            instance_role,
            "canonical_instance",
            lambda project_root=None: (True, instance_role.REASON_CANONICAL),
        )
        await self._run_lifespan(_app(), monkeypatch)
        assert len(self.fetch_ticks) == 1
        assert self.fetch_ticks[0].cancelled()

    async def test_the_state_reconcile_tick_is_canonical_only(self, monkeypatch):
        """It rewrites the real state file against the real session-host, so a gate webapp never runs it."""
        monkeypatch.delenv(SESSION_HOST_PORT_ENV, raising=False)

        def state_ticks():
            return [m for m in self.canonical_modules if m == "src.board.live.state_reconcile"]

        monkeypatch.setattr(
            instance_role, "canonical_instance",
            lambda project_root=None: (True, instance_role.REASON_CANONICAL),
        )
        await self._run_lifespan(_app(), monkeypatch)
        assert len(state_ticks()) == 1
        monkeypatch.setattr(
            instance_role, "canonical_instance",
            lambda project_root=None: (False, instance_role.REASON_LINKED_WORKTREE),
        )
        await self._run_lifespan(_app(), monkeypatch)
        assert state_ticks() == []

    @pytest.mark.parametrize("loop", [
        "src.desktop.prevent_lock", "app.webapp.coding_flow_tick", "app.webapp.package_go_live",
        "app.webapp.routers.life_os.life_os_names",
    ])
    async def test_a_loop_that_acts_on_the_real_box_is_canonical_only(self, monkeypatch, loop):
        """One moves the pointer, one reads GitHub, one restarts apps, one writes into Life OS: a gate webapp runs none."""
        monkeypatch.delenv(SESSION_HOST_PORT_ENV, raising=False)

        def loop_ticks():
            return [m for m in self.canonical_modules if m == loop]

        monkeypatch.setattr(
            instance_role, "canonical_instance",
            lambda project_root=None: (True, instance_role.REASON_CANONICAL),
        )
        await self._run_lifespan(_app(), monkeypatch)
        assert len(loop_ticks()) == 1
        monkeypatch.setattr(
            instance_role, "canonical_instance",
            lambda project_root=None: (False, instance_role.REASON_LINKED_WORKTREE),
        )
        await self._run_lifespan(_app(), monkeypatch)
        assert loop_ticks() == []

    async def test_the_startup_update_check_starts_on_the_canonical_checkout_only(self, monkeypatch):
        """It fetches, and with Update automatically on it pulls, the primary checkout.

        A gate webapp or a linked worktree must never do either, and the
        check must start once per process: the lifespan is what starts it,
        because the router's own startup handler does not run under one.
        """
        monkeypatch.delenv(SESSION_HOST_PORT_ENV, raising=False)
        started: list = []
        app = _app()
        app.state.restart_startup_handlers = (lambda: started.append("check"),)
        monkeypatch.setattr(
            instance_role, "canonical_instance",
            lambda project_root=None: (False, instance_role.REASON_LINKED_WORKTREE),
        )
        await self._run_lifespan(app, monkeypatch)
        assert started == []
        monkeypatch.setattr(
            instance_role, "canonical_instance",
            lambda project_root=None: (True, instance_role.REASON_CANONICAL),
        )
        await self._run_lifespan(app, monkeypatch)
        assert started == ["check"]

    async def test_disposable_instance_never_starts_the_tick(
        self, monkeypatch
    ):
        monkeypatch.setenv(SESSION_HOST_PORT_ENV, "54321")
        assert await self._run_lifespan(_app(), monkeypatch) == []

    async def test_zero_interval_never_starts_the_tick(self, monkeypatch):
        monkeypatch.delenv(SESSION_HOST_PORT_ENV, raising=False)
        created = await self._run_lifespan(
            _app(jobs_coverage_interval_minutes=0), monkeypatch
        )
        assert created == []

    async def test_canonical_instance_starts_and_cancels_the_tick(
        self, monkeypatch
    ):
        monkeypatch.delenv(SESSION_HOST_PORT_ENV, raising=False)
        # Assert the gate's *wiring*, not the filesystem this test happens to
        # run on (#740). Run from a linked worktree the real predicate
        # correctly returns False, the gate correctly starts no tick, and this
        # test's subject would never exist.
        monkeypatch.setattr(
            instance_role,
            "canonical_instance",
            lambda project_root=None: (True, instance_role.REASON_CANONICAL),
        )
        created = await self._run_lifespan(_app(), monkeypatch)
        assert len(created) == 1
        # Shutdown must not leave the tick running against a torn-down app.
        assert created[0].cancelled()

    async def test_worktree_instance_never_starts_the_tick(
        self, tmp_path, monkeypatch, caplog
    ):
        """#736 regression: the stray instance that alerted the phone.

        No ``LAUNCHER_SESSION_HOST_PORT`` — this webapp was started by hand
        out of ``app-launcher-wt-727``, not by the e2e autoboot — yet it read
        an empty ``webapp/jobs/`` and pushed three false "scheduled run never
        fired" alerts on 2026-08-10.
        """
        monkeypatch.delenv(SESSION_HOST_PORT_ENV, raising=False)
        root = _linked_worktree(tmp_path)
        monkeypatch.setattr(instance_role, "PROJECT_ROOT", root)
        with caplog.at_level("WARNING", logger=server._log.name):
            created = await self._run_lifespan(_app(), monkeypatch)
        assert created == []
        # Findable after the fact: a stray instance that silently declines is
        # only marginally better than one that alerts wrongly.
        assert any(
            instance_role.REASON_LINKED_WORKTREE in record.getMessage()
            and str(root) in record.getMessage()
            for record in caplog.records
            if record.levelname == "WARNING"
        ), caplog.text

    async def test_unverifiable_root_never_starts_the_tick(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.delenv(SESSION_HOST_PORT_ENV, raising=False)
        monkeypatch.setattr(instance_role, "PROJECT_ROOT", tmp_path)
        assert await self._run_lifespan(_app(), monkeypatch) == []


async def _noop_async(*a, **k):
    return None


@pytest.mark.asyncio
class TestCoverageCycle:
    """One tick cycle (#809): reap stranded runs, then scan coverage —
    both under the same tick, so reap gets the same canonical-instance gate
    and interval coverage already had, instead of depending on the Jobs tab
    or Board being polled."""

    async def test_reap_runs_before_coverage_check(self, monkeypatch):
        calls = []

        def _reap():
            calls.append("reap")
            return {}

        def _check(cfg):
            calls.append("check")
            return []

        monkeypatch.setattr(server, "run_on", _passthrough_run_on)
        monkeypatch.setattr("src.jobs.run.reap.reap_stranded_runs_all", _reap)
        monkeypatch.setattr("src.jobs.schedule.coverage.check_and_alert", _check)

        await server._coverage_cycle(SimpleNamespace())

        assert calls == ["reap", "check"]

    async def test_logs_when_something_was_reaped(self, monkeypatch, caplog):
        monkeypatch.setattr(server, "run_on", _passthrough_run_on)
        monkeypatch.setattr(
            "src.jobs.run.reap.reap_stranded_runs_all",
            lambda: {"insights-weekly": [{"status": "failed"}]},
        )
        monkeypatch.setattr(
            "src.jobs.schedule.coverage.check_and_alert", lambda cfg: []
        )

        with caplog.at_level("WARNING", logger=server._log.name):
            await server._coverage_cycle(SimpleNamespace())

        assert any(
            "insights-weekly" in record.getMessage()
            for record in caplog.records
        ), caplog.text

    async def test_nothing_reaped_stays_quiet(self, monkeypatch, caplog):
        monkeypatch.setattr(server, "run_on", _passthrough_run_on)
        monkeypatch.setattr(
            "src.jobs.run.reap.reap_stranded_runs_all", lambda: {}
        )
        monkeypatch.setattr(
            "src.jobs.schedule.coverage.check_and_alert", lambda cfg: []
        )

        with caplog.at_level("WARNING", logger=server._log.name):
            await server._coverage_cycle(SimpleNamespace())

        assert caplog.records == []


async def _passthrough_run_on(_pool, fn, *a, **k):
    return fn(*a, **k)
