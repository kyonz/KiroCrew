"""The reconciler: one loop that drives every Crew's sandbox toward its ``desired``.

Each pass reads every Crew and, one Crew at a time (a lock per Crew, so a pass
and an explicit start, stop or delete never interleave on the same Crew):

* ``desired`` running: asks the backend what it sees, starts a sandbox that is
  missing or stopped, and counts a failure when the backend reports one or a start
  raises. After :data:`MAX_FAILURES` in a row the Crew is ``failed`` with the
  backend's reason and its sandbox is stopped; only an explicit start (which
  resets the count) tries again. A Crew whose host connection is up is
  ``running``; one whose sandbox runs without it is ``starting``. While connected,
  an idle Crew (no relayed request for ``idle_stop_minutes``) is stopped and its
  ``desired`` set to stopped, and a backend whose sandboxes end on their own
  (:class:`~kiro_crew.private_crews.sandboxes.base.KeepaliveBackend`) is told the
  Crew is in use.
* ``desired`` stopped: stops whatever runs and marks the Crew ``stopped``.

A stop, an idle stop or a restart of a Crew whose host connection agreed the
drain extension drains it first (``sandboxes.drain_seconds``; 0 stops at once):
the hub asks the Crew to let its running turns and agent jobs finish
(:class:`~kiro_crew.private_crews.context.DrainingHub`), the Crew reads
``draining`` meanwhile, and the drain runs as a task of its own, so neither the
Crew's lock nor a reconcile slot waits on it. When the Crew answers (or the
bound runs out) the task wakes the Crew and the next reconcile stops it. A
restart also opens the hub's restart hold for ``sandboxes.restart_hold_seconds``
just before it stops the old sandbox, so viewers' requests wait for the new one.
Deleting a Crew, or giving up on one that keeps failing, never drains.

A start whose identity cannot be used (:func:`~kiro_crew.private_crews.run_as.resolve_identity`
raises: the owner disabled, a service account gone or not allowing the Crew's
kind, a sealed key that does not open) marks the Crew ``failed`` at once with
that reason: trying again cannot help until someone changes it. A
:meth:`SandboxOrchestrator.restart` stops a running sandbox so the next pass
launches it again with what the Crew is set to now (its ``run_as`` among it).

``running`` is the relay hub's word: the Crew holds a host connection
(``ctx.hub.is_connected``). The hub may set it itself as the connection comes up;
the reconciler only agrees with it. Every lifecycle action is an audit row.

The loop runs a full pass every ``interval`` seconds and on
:meth:`SandboxOrchestrator.wake` with no Crew. ``wake(crew_id)`` (a start, stop,
restart or a runner's report) reconciles that Crew alone before the next full
pass, so a busy server's lifecycle changes never turn into back-to-back passes
over every Crew. A full pass reads each profile's sandboxes in one batch from a
:class:`~kiro_crew.private_crews.sandboxes.base.BatchStatusBackend` (one list
call instead of one call per Crew), and asks a Crew alone only when the batch
left it out or something acted on its sandbox since the batch was read.

With ``leader`` set, a pass runs only while this process holds the reconciler's
leader lease in the database (:meth:`~kiro_crew.private_crews.store.Store.hold_leader`),
so several server processes sharing one database never reconcile the same Crew
twice; another process takes over within :data:`LEADER_TTL_SECONDS` of the
holder stopping.

The clock and the sleeper between passes are injected, so a test drives idle
stops by setting time and steps the loop pass by pass instead of waiting.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from typing import Awaitable, Callable, Mapping, Optional

from kiro_crew.private_crews import run_as as run_as_identity
from kiro_crew.private_crews.config import SandboxProfile
from kiro_crew.private_crews.context import DrainingHub, ServerContext
from kiro_crew.private_crews.sandboxes.base import (
    SANDBOX_DOWN,
    SANDBOX_FAILED,
    SANDBOX_PROVISIONING,
    SANDBOX_RUNNING,
    SANDBOX_STARTING,
    SANDBOX_STOPPING,
    BatchStatusBackend,
    KeepaliveBackend,
    LaunchSpec,
    SandboxBackend,
    SandboxError,
    SandboxReport,
    short_detail,
)
from kiro_crew.private_crews.store import DESIRED_RUNNING, DESIRED_STOPPED, Crew, StoreError

logger = logging.getLogger(__name__)

#: Failed starts in a row after which a Crew is ``failed`` until started again.
MAX_FAILURES = 3
#: Seconds between passes when nothing wakes the loop.
DEFAULT_INTERVAL = 30.0
#: Seconds between keepalives of one connected Crew.
DEFAULT_KEEPALIVE_SECONDS = 300.0
#: Crews reconciled at once; each backend call is network I/O.
CONCURRENCY = 8
#: Close code for the host connection of a Crew that is stopped or deleted.
CLOSE_STOPPED = 4000
#: A Crew stopped while idle is started this long before its next cron job runs
#: (a launch, its join and the gateway's start fit in it).
SCHEDULE_LEAD_SECONDS = 120.0
#: The reconciler's leader lease: its name, and how long one pass holds it.
LEADER_NAME = "sandbox-reconciler"
LEADER_TTL_SECONDS = 90.0

ACTOR = "sandboxes"

#: Waits until the event is set or ``timeout`` seconds pass, whichever is first.
Sleeper = Callable[[asyncio.Event, float], Awaitable[None]]


async def wait_for_wake(event: asyncio.Event, timeout: float) -> None:
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(event.wait(), timeout=timeout)


class SandboxOrchestrator:
    """Implements :class:`~kiro_crew.private_crews.context.Orchestrator`."""

    def __init__(
        self,
        ctx: ServerContext,
        backends: Mapping[str, SandboxBackend],
        *,
        interval: float = DEFAULT_INTERVAL,
        keepalive_seconds: float = DEFAULT_KEEPALIVE_SECONDS,
        clock: Optional[Callable[[], float]] = None,
        sleeper: Sleeper = wait_for_wake,
        leader: bool = False,
    ) -> None:
        self.ctx = ctx
        self.backends = dict(backends)
        self.interval = interval
        self.keepalive_seconds = keepalive_seconds
        self.clock = clock if clock is not None else ctx.clock
        self.sleeper = sleeper
        self._locks: dict[str, asyncio.Lock] = {}
        self._wake = asyncio.Event()
        self._last_keepalive: dict[str, float] = {}
        self._task: Optional[asyncio.Task[None]] = None
        self._closing = False
        #: Crews a ``wake(crew_id)`` asked for, reconciled before the next full pass.
        self._dirty: set[str] = set()
        self._full_requested = False
        #: What the last batch read saw, and the Crews acted on since it was read.
        self._seen: dict[str, tuple[float, SandboxReport]] = {}
        self._acted: set[str] = set()
        self.leader = leader
        self.holder = f"{uuid.uuid4()}"
        #: Drains running now, and how the finished ones ended, by Crew id.
        self._draining: dict[str, asyncio.Task[None]] = {}
        self._drained: dict[str, str] = {}
        #: Crews asked to restart whose drain has not finished yet.
        self._restart_pending: set[str] = set()

    # -- the Orchestrator protocol ---------------------------------------------------
    async def start(self, crew: Crew, *, actor: str) -> Crew:
        store = self.ctx.store
        async with self._lock(crew.id):
            fields: dict[str, object] = {
                "desired": DESIRED_RUNNING,
                "failures": 0,
                "idle_stopped": False,
            }
            current = await store.call(store.crew, crew.id)
            if current is None:
                raise StoreError("not_found", "no such Crew")
            if current.state == "failed":
                fields.update(state="stopped", state_detail="")
            updated = await store.call(store.update_crew, crew.id, **fields)
        self.ctx.audit(actor, "crew.start", crew.id)
        self.wake(crew.id)
        return updated or current

    async def restart(self, crew: Crew, *, actor: str) -> Crew:
        """Stop the sandbox now and want it running: the next pass launches it afresh."""
        store = self.ctx.store
        async with self._lock(crew.id):
            current = await store.call(store.crew, crew.id)
            if current is None:
                raise StoreError("not_found", "no such Crew")
            fields: dict[str, object] = {"desired": DESIRED_RUNNING, "failures": 0}
            profile, backend, _problem = self._resolve(current)
            if profile is not None and backend is not None and current.state != "stopped":
                if self._drainable(current):
                    # The reconciler drains it, then restarts it (``_toward_running``).
                    self._restart_pending.add(crew.id)
                else:
                    fields.update(await self._restart_now(current, profile, backend))
            elif current.state == "failed":
                fields.update(state="stopped", state_detail="")
            updated = await store.call(store.update_crew, crew.id, **fields)
        self.ctx.audit(actor, "crew.restart", crew.id)
        self.wake(crew.id)
        return updated or current

    async def _restart_now(
        self, crew: Crew, profile: SandboxProfile, backend: SandboxBackend
    ) -> dict[str, object]:
        """Stop the sandbox for a restart; the fields that record it.

        The hub's restart hold opens first, so a request a viewer sends while the
        old sandbox goes and the new one comes waits for the new one.
        """
        fields: dict[str, object] = {}
        self._acted.add(crew.id)
        hub = self.ctx.hub
        if isinstance(hub, DrainingHub):
            hub.begin_restart_hold(crew.endpoint_id, self.ctx.config.restart_hold_seconds)
        try:
            report = await backend.ensure_stopped(crew, profile)
        except Exception as exc:  # noqa: BLE001 - shown; a start follows anyway
            fields["state_detail"] = _failure_text(exc)
        else:
            fields["state"] = "stopped" if report.state in SANDBOX_DOWN else "stopping"
            fields["state_detail"] = report.detail
            if report.sandbox_ref is not None:
                fields["sandbox"] = report.sandbox_ref
        await self._disconnect(crew, "the Crew is restarting")
        self._last_keepalive.pop(crew.id, None)
        return fields

    # -- draining before a stop ----------------------------------------------------------
    def _drainable(self, crew: Crew) -> bool:
        """Whether a stop of *crew* drains it first."""
        if crew.id in self._draining:
            return True
        hub = self.ctx.hub
        return (
            self.ctx.config.drain_seconds > 0
            and isinstance(hub, DrainingHub)
            and self._connected(crew)
            and hub.can_drain(crew.endpoint_id)
        )

    async def _drain_first(
        self, crew: Crew, reason: str, profile: SandboxProfile, backend: SandboxBackend
    ) -> bool:
        """``True`` when the stop may go ahead now; else a drain runs and the Crew is ``draining``.

        A draining sandbox is kept alive like a running one: an E2B sandbox
        whose timeout passed mid-drain would pause with the work still running.
        """
        if crew.id in self._drained:
            return True
        if crew.id not in self._draining:
            if not self._drainable(crew):
                return True
            seconds = self.ctx.config.drain_seconds
            self._draining[crew.id] = asyncio.get_running_loop().create_task(
                self._drain(crew, seconds, reason), name=f"crew-drain-{crew.id}"
            )
            self.ctx.audit(ACTOR, "crew.draining", crew.id, seconds=seconds, reason=reason)
            # The drain's full bound starts now, whenever the last keepalive was.
            self._last_keepalive.pop(crew.id, None)
        await self._set(crew, state="draining", state_detail="")
        await self._keepalive(crew, profile, backend)
        return False

    async def _drain(self, crew: Crew, seconds: int, reason: str) -> None:
        hub = self.ctx.hub
        assert isinstance(hub, DrainingHub), "_drainable checked it"
        try:
            outcome = await hub.drain(crew.endpoint_id, seconds, reason=reason)
        except asyncio.CancelledError:
            self._draining.pop(crew.id, None)
            raise
        except Exception:  # noqa: BLE001 - the stop goes ahead; the bound is the server's
            logger.exception("private crews: draining %s failed", crew.id)
            outcome = "failed"
        self._draining.pop(crew.id, None)
        self._drained[crew.id] = outcome
        self.ctx.audit(ACTOR, "crew.drained", crew.id, outcome=outcome)
        self.wake(crew.id)

    def _drain_done(self, crew_id: str) -> None:
        self._drained.pop(crew_id, None)
        self._restart_pending.discard(crew_id)

    async def stop(self, crew: Crew, *, actor: str) -> Crew:
        store = self.ctx.store
        async with self._lock(crew.id):
            # A person's stop: no schedule starts the Crew again until someone does.
            updated = await store.call(
                store.update_crew, crew.id, desired=DESIRED_STOPPED, idle_stopped=False
            )
        if updated is None:
            raise StoreError("not_found", "no such Crew")
        self.ctx.audit(actor, "crew.stop", crew.id)
        self.wake(crew.id)
        return updated

    async def destroy(self, crew: Crew, *, actor: str) -> None:
        """Remove the sandbox and its storage, end the Crew's access, drop its record.

        A backend that fails leaves the record in place, marked ``failed`` with
        the reason, so nothing the server created is forgotten while it still
        exists; deleting again retries.
        """
        store = self.ctx.store
        async with self._lock(crew.id):
            current = await store.call(store.crew, crew.id) or crew
            profile = self.ctx.config.profile(current.profile_id)
            backend = self.backends.get(profile.backend) if profile else None
            if profile is not None and backend is not None:
                self._acted.add(crew.id)
                try:
                    await backend.destroy(current, profile)
                except Exception as exc:  # noqa: BLE001 - reported, record kept
                    detail = _failure_text(exc)
                    await store.call(
                        store.update_crew, crew.id, state="failed", state_detail=detail
                    )
                    self.ctx.audit(actor, "crew.delete_failed", crew.id, detail=detail)
                    raise StoreError("sandbox_unavailable", detail) from None
            drain = self._draining.pop(crew.id, None)
            if drain is not None:
                drain.cancel()
            self._drain_done(crew.id)
            await self._disconnect(current, "the Crew was deleted")
            await store.call(store.revoke_crew_key, crew.id)
            await store.call(store.delete_crew, crew.id)
        self._locks.pop(crew.id, None)
        self._last_keepalive.pop(crew.id, None)
        self.ctx.audit(actor, "crew.delete", crew.id)

    def wake(self, crew_id: Optional[str] = None) -> None:
        if crew_id is None:
            self._full_requested = True
        else:
            self._dirty.add(crew_id)
        self._wake.set()

    # -- the loop --------------------------------------------------------------------
    def begin(self) -> None:
        """Start the loop as a task on the running event loop."""
        if self._task is None:
            self._closing = False
            self._task = asyncio.get_running_loop().create_task(self.run())

    async def close(self) -> None:
        self._closing = True
        self._wake.set()
        drains = list(self._draining.values())
        for drain in drains:
            drain.cancel()
        await asyncio.gather(*drains, return_exceptions=True)
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if self.leader:
            store = self.ctx.store
            with contextlib.suppress(Exception):
                await store.call(store.release_leader, LEADER_NAME, self.holder)

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        full, deadline = True, 0.0
        while not self._closing:
            full = full or self._full_requested
            self._wake.clear()
            dirty, self._dirty = self._dirty, set()
            if full:
                self._full_requested = False
            try:
                if await self._leading():
                    if full:
                        await self.reconcile_once()
                    else:
                        await self._reconcile_each(sorted(dirty))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one bad pass never ends the loop
                logger.exception("private crews: a reconcile pass failed")
            if full:
                deadline = loop.time() + self.interval
                wait = self.interval
            else:
                wait = max(0.0, deadline - loop.time())
            await self.sleeper(self._wake, wait)
            # Woken for named Crews only: reconcile those; otherwise the interval ran out.
            full = not self._wake.is_set() or self._full_requested

    async def _leading(self) -> bool:
        if not self.leader:
            return True
        store = self.ctx.store
        return bool(
            await store.call(store.hold_leader, LEADER_NAME, self.holder, LEADER_TTL_SECONDS)
        )

    async def reconcile_once(self) -> None:
        """One full pass: every Crew, each profile's sandboxes read in one batch."""
        store = self.ctx.store
        crews = await store.call(store.all_crews)
        self._acted.clear()
        self._seen = await self._read_batches(crews)
        try:
            await self._reconcile_each([c.id for c in crews])
        finally:
            self._seen = {}

    async def _read_batches(self, crews: list[Crew]) -> dict[str, tuple[float, SandboxReport]]:
        """Each batch-read Crew's report, with the ``updated_at`` of the row it was read for."""
        wanted: dict[str, list[Crew]] = {}
        for crew in crews:
            if crew.desired == DESIRED_RUNNING and not (
                crew.state == "failed" and crew.failures >= MAX_FAILURES
            ):
                wanted.setdefault(crew.profile_id, []).append(crew)
        seen: dict[str, tuple[float, SandboxReport]] = {}
        for profile_id, group in wanted.items():
            profile = self.ctx.config.profile(profile_id)
            backend = self.backends.get(profile.backend) if profile else None
            if profile is None or not isinstance(backend, BatchStatusBackend):
                continue
            try:
                reports = await backend.statuses(group, profile)
                seen.update((c.id, (c.updated_at, reports[c.id])) for c in group if c.id in reports)
            except Exception as exc:  # noqa: BLE001 - each Crew is then asked alone
                logger.warning(
                    "private crews: reading %s sandboxes failed: %s",
                    profile_id,
                    _failure_text(exc),
                )
        return seen

    async def _reconcile_each(self, crew_ids: list[str]) -> None:
        """Reconcile at most ``CONCURRENCY`` Crews at a time.

        The gate is taken before each Crew's task exists, not inside it: a Crew whose
        reconcile does no network I/O never suspends, so thousands of tasks started
        at once would all run in one turn of the event loop and stall every
        connection the server holds for the length of the pass.
        """
        gate = asyncio.Semaphore(CONCURRENCY)

        async def one(crew_id: str) -> None:
            try:
                await self.reconcile_crew(crew_id)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one Crew never stops the pass
                logger.exception("private crews: reconciling %s failed", crew_id)
            finally:
                gate.release()

        tasks: list[asyncio.Future[None]] = []
        try:
            for crew_id in crew_ids:
                await gate.acquire()
                tasks.append(asyncio.ensure_future(one(crew_id)))
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        await asyncio.gather(*tasks)

    async def reconcile_crew(self, crew_id: str) -> None:
        store = self.ctx.store
        async with self._lock(crew_id):
            crew = await store.call(store.crew, crew_id)
            if crew is None:
                return
            if crew.desired != DESIRED_RUNNING and self._schedule_due(crew):
                crew = await self._wake_for_schedule(crew)
            if crew.desired == DESIRED_RUNNING:
                await self._toward_running(crew)
            else:
                await self._toward_stopped(crew)

    # -- one Crew --------------------------------------------------------------------
    def _lock(self, crew_id: str) -> asyncio.Lock:
        lock = self._locks.get(crew_id)
        if lock is None:
            lock = self._locks[crew_id] = asyncio.Lock()
        return lock

    def _resolve(
        self, crew: Crew
    ) -> tuple[Optional[SandboxProfile], Optional[SandboxBackend], str]:
        profile = self.ctx.config.profile(crew.profile_id)
        if profile is None:
            return None, None, f"the sandbox profile {crew.profile_id!r} no longer exists"
        backend = self.backends.get(profile.backend)
        if backend is None:
            return profile, None, f"no {profile.backend} sandbox backend is configured"
        return profile, backend, ""

    def _connected(self, crew: Crew) -> bool:
        hub = self.ctx.hub
        return bool(hub is not None and hub.is_connected(crew.endpoint_id))

    async def _set(self, crew: Crew, **fields: object) -> Crew:
        changed = {k: v for k, v in fields.items() if getattr(crew, k) != v}
        if not changed:
            return crew
        store = self.ctx.store
        updated = await store.call(store.update_crew, crew.id, **changed)
        return updated or crew

    async def _toward_running(self, crew: Crew) -> None:
        if crew.state == "failed" and crew.failures >= MAX_FAILURES:
            return
        profile, backend, problem = self._resolve(crew)
        if profile is None or backend is None:
            if crew.state != "failed":
                await self._set(crew, state="failed", state_detail=problem)
                self.ctx.audit(ACTOR, "crew.failed", crew.id, detail=problem)
            return
        if crew.id in self._restart_pending or crew.state == "draining":
            # A restart (or a stop a start overtook): drain, then relaunch.
            if await self._drain_first(crew, "restart", profile, backend):
                self._drain_done(crew.id)
                await self._set(crew, **await self._restart_now(crew, profile, backend))
                self.ctx.audit(ACTOR, "crew.restarting", crew.id)
                self.wake(crew.id)
            return
        # The batch read stands only for the row it was read with: a Crew acted on
        # since (restarted, launched, stopping) is asked again.
        batch = self._seen.get(crew.id)
        seen: Optional[SandboxReport] = None
        if batch is not None and batch[0] == crew.updated_at and crew.id not in self._acted:
            seen = batch[1]
        if seen is None:
            try:
                seen = await backend.status(crew, profile)
            except Exception as exc:  # noqa: BLE001 - a status that cannot be read is a failure
                await self._failed_attempt(crew, profile, backend, _failure_text(exc))
                return
        if seen.state == SANDBOX_FAILED:
            await self._failed_attempt(crew, profile, backend, seen.detail, retry=True)
            return
        if seen.state in SANDBOX_DOWN:
            await self._launch(crew, profile, backend)
            return
        if seen.state == SANDBOX_STOPPING:
            # A stop still in flight: start again once it has finished.
            await self._set(crew, state="stopping", state_detail=seen.detail)
            return
        connected = self._connected(crew)
        if connected:
            crew = await self._set(crew, state="running", state_detail="", failures=0)
            if await self._idle(crew, profile):
                return
            await self._keepalive(crew, profile, backend)
            return
        state = "provisioning" if seen.state == SANDBOX_PROVISIONING else "starting"
        await self._set(crew, state=state, state_detail=seen.detail)

    async def _launch(
        self,
        crew: Crew,
        profile: SandboxProfile,
        backend: SandboxBackend,
        *,
        counted: bool = False,
    ) -> None:
        """Start the sandbox; ``counted`` when this pass already counted a failure."""
        store = self.ctx.store
        crew = await self._set(
            crew, state="provisioning", state_detail=crew.state_detail if counted else ""
        )
        crew_id = crew.id
        try:
            # Resolved once: the check below and the launch use the same answer.
            resolved = await run_as_identity.resolve_identity(self.ctx, crew)
        except SandboxError as exc:
            problem = str(exc)
            await self._set(crew, state="failed", state_detail=problem, failures=MAX_FAILURES)
            self.ctx.audit(ACTOR, "crew.failed", crew.id, detail=problem)
            return

        async def mint() -> str:
            return await store.call(store.rotate_crew_key, crew_id)

        async def identity() -> dict[str, str]:
            return dict(resolved)

        self._acted.add(crew.id)
        launch = LaunchSpec.build(self.ctx.config, crew, profile, mint, identity)
        self.ctx.audit(ACTOR, "crew.launch", crew.id, profile=profile.id, backend=profile.backend)
        try:
            report = await backend.ensure_running(crew, profile, launch)
        except Exception as exc:  # noqa: BLE001 - counted and shown
            if counted:
                await self._set(crew, state="starting", state_detail=_failure_text(exc))
            else:
                await self._failed_attempt(crew, profile, backend, _failure_text(exc))
            return
        fields: dict[str, object] = {"state_detail": report.detail}
        if report.sandbox_ref is not None:
            fields["sandbox"] = report.sandbox_ref
        if report.state == SANDBOX_FAILED:
            if not report.detail:
                fields.pop("state_detail")
            crew = await self._set(crew, **fields)
            if not counted:
                await self._failed_attempt(crew, profile, backend, report.detail)
            return
        fields["state"] = (
            "starting" if report.state in (SANDBOX_STARTING, SANDBOX_RUNNING) else ("provisioning")
        )
        await self._set(crew, **fields)

    async def _failed_attempt(
        self,
        crew: Crew,
        profile: SandboxProfile,
        backend: SandboxBackend,
        detail: str,
        *,
        retry: bool = False,
    ) -> None:
        failures = crew.failures + 1
        detail = detail or "the sandbox failed to start"
        if failures < MAX_FAILURES:
            crew = await self._set(crew, failures=failures, state="starting", state_detail=detail)
            self.ctx.audit(ACTOR, "crew.start_failed", crew.id, attempt=failures, detail=detail)
            if retry:
                # The sandbox is there but cannot run as it is: a fresh launch
                # replaces it (each backend's ensure_running does).
                await self._launch(crew, profile, backend, counted=True)
            return
        await self._set(crew, failures=failures, state="failed", state_detail=detail)
        self.ctx.audit(ACTOR, "crew.failed", crew.id, detail=detail)
        # Nothing should keep restarting a Crew that is given up on.
        self._acted.add(crew.id)
        try:
            await backend.ensure_stopped(crew, profile)
        except Exception as exc:  # noqa: BLE001 - best effort; the Crew is failed already
            logger.warning("private crews: stopping failed %s: %s", crew.id, _failure_text(exc))

    # -- schedules ---------------------------------------------------------------------
    def _schedule_due(self, crew: Crew) -> bool:
        """Whether a Crew stopped while idle has a cron job due within the lead time."""
        return (
            crew.idle_stopped
            and crew.next_wake_at > 0
            and crew.woken_for != crew.next_wake_at
            and self.clock() >= crew.next_wake_at - SCHEDULE_LEAD_SECONDS
        )

    async def _wake_for_schedule(self, crew: Crew) -> Crew:
        store = self.ctx.store
        updated = await store.call(
            store.update_crew,
            crew.id,
            desired=DESIRED_RUNNING,
            failures=0,
            woken_for=crew.next_wake_at,
            idle_stopped=False,
        )
        self.ctx.audit(ACTOR, "crew.schedule_start", crew.id, run_at=int(crew.next_wake_at))
        return updated or crew

    def _schedule_soon(self, crew: Crew, idle_seconds: float) -> bool:
        """Whether a cron job runs before the Crew could be started again for it."""
        if crew.next_wake_at <= 0:
            return False
        now = self.clock()
        # Due within the lead time, or overdue by less than an idle window (still running).
        return crew.next_wake_at - SCHEDULE_LEAD_SECONDS <= now + idle_seconds and (
            crew.next_wake_at + idle_seconds > now
        )

    async def _idle(self, crew: Crew, profile: SandboxProfile) -> bool:
        minutes = profile.idle_stop_minutes
        if minutes <= 0:
            return False
        since = max(crew.last_activity_at, crew.connected_at)
        if not since or self.clock() - since < minutes * 60:
            return False
        if self._schedule_soon(crew, minutes * 60):
            # Stopping now would only start it again for the run; keep it up.
            return False
        store = self.ctx.store
        await store.call(store.update_crew, crew.id, desired=DESIRED_STOPPED, idle_stopped=True)
        self.ctx.audit(ACTOR, "crew.idle_stop", crew.id, idle_minutes=minutes)
        refreshed = await store.call(store.crew, crew.id)
        if refreshed is not None:
            await self._toward_stopped(refreshed)
        return True

    async def _keepalive(
        self, crew: Crew, profile: SandboxProfile, backend: SandboxBackend
    ) -> None:
        if not isinstance(backend, KeepaliveBackend):
            return
        now = self.clock()
        last = self._last_keepalive.get(crew.id)
        if last is not None and now - last < self.keepalive_seconds:
            return
        try:
            await backend.keepalive(crew, profile)
        except Exception as exc:  # noqa: BLE001 - the next pass tries again
            logger.warning(
                "private crews: keepalive for %s failed: %s", crew.id, _failure_text(exc)
            )
            return
        self._last_keepalive[crew.id] = now

    async def _toward_stopped(self, crew: Crew) -> None:
        if crew.state == "stopped":
            return
        profile, backend, _problem = self._resolve(crew)
        if profile is None or backend is None:
            # Nothing this server can reach runs it, so nothing is left to stop.
            await self._set(crew, state="stopped", state_detail="")
            await self._disconnect(crew, "the Crew was stopped")
            return
        if not await self._drain_first(crew, "stop", profile, backend):
            return
        self._drain_done(crew.id)
        self._acted.add(crew.id)
        if crew.state != "stopping":
            self.ctx.audit(ACTOR, "crew.stopping", crew.id)
        crew = await self._set(crew, state="stopping", state_detail="")
        try:
            report: SandboxReport = await backend.ensure_stopped(crew, profile)
        except Exception as exc:  # noqa: BLE001 - shown; the next pass tries again
            await self._set(crew, state_detail=_failure_text(exc))
            return
        fields: dict[str, object] = {"state_detail": report.detail}
        if report.sandbox_ref is not None:
            fields["sandbox"] = report.sandbox_ref
        if report.state in SANDBOX_DOWN:
            fields.update(state="stopped", state_detail="", failures=0)
            await self._set(crew, **fields)
            await self._disconnect(crew, "the Crew was stopped")
            self._last_keepalive.pop(crew.id, None)
            self.ctx.audit(ACTOR, "crew.stopped", crew.id)
            return
        await self._set(crew, **fields)

    async def _disconnect(self, crew: Crew, reason: str) -> None:
        hub = self.ctx.hub
        if hub is None:
            return
        try:
            await hub.disconnect(crew.endpoint_id, code=CLOSE_STOPPED, reason=reason)
        except Exception:  # noqa: BLE001 - the lease refuses a stopped Crew anyway
            logger.warning("private crews: closing %s's host connection failed", crew.id)


def _failure_text(exc: BaseException) -> str:
    """A failure as the owner sees it: the backend's own message, or its kind."""
    if isinstance(exc, (SandboxError, StoreError)):
        return short_detail(exc)
    return short_detail(f"the sandbox backend failed ({type(exc).__name__})")
