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

A start whose identity cannot be used (:func:`~kiro_crew.private_crews.run_as.launch_problem`:
the owner disabled, a service account gone or not allowing the Crew's
kind, a sealed key that does not open) marks the Crew ``failed`` at once with
that reason: trying again cannot help until someone changes it. A
:meth:`SandboxOrchestrator.restart` stops a running sandbox so the next pass
launches it again with what the Crew is set to now (its ``run_as`` among it).

``running`` is the relay hub's word: the Crew holds a host connection
(``ctx.hub.is_connected``). The hub may set it itself as the connection comes up;
the reconciler only agrees with it. Every lifecycle action is an audit row.

The loop wakes on :meth:`SandboxOrchestrator.wake` or every ``interval`` seconds.
The clock and the sleeper between passes are injected, so a test drives idle
stops by setting time and steps the loop pass by pass instead of waiting.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Awaitable, Callable, Mapping, Optional

from kiro_crew.private_crews import run_as as run_as_identity
from kiro_crew.private_crews.config import SandboxProfile
from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_crews.sandboxes.base import (
    SANDBOX_DOWN,
    SANDBOX_FAILED,
    SANDBOX_PROVISIONING,
    SANDBOX_RUNNING,
    SANDBOX_STARTING,
    SANDBOX_STOPPING,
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

    # -- the Orchestrator protocol ---------------------------------------------------
    async def start(self, crew: Crew, *, actor: str) -> Crew:
        store = self.ctx.store
        async with self._lock(crew.id):
            fields: dict[str, object] = {"desired": DESIRED_RUNNING, "failures": 0}
            current = await store.call(store.crew, crew.id)
            if current is None:
                raise StoreError("not_found", "no such Crew")
            if current.state == "failed":
                fields.update(state="stopped", state_detail="")
            updated = await store.call(store.update_crew, crew.id, **fields)
        self.ctx.audit(actor, "crew.start", crew.id)
        self.wake()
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
                try:
                    report = await backend.ensure_stopped(current, profile)
                except Exception as exc:  # noqa: BLE001 - shown; a start follows anyway
                    fields["state_detail"] = _failure_text(exc)
                else:
                    fields["state"] = "stopped" if report.state in SANDBOX_DOWN else "stopping"
                    fields["state_detail"] = report.detail
                    if report.sandbox_ref is not None:
                        fields["sandbox"] = report.sandbox_ref
                await self._disconnect(current, "the Crew is restarting")
                self._last_keepalive.pop(crew.id, None)
            elif current.state == "failed":
                fields.update(state="stopped", state_detail="")
            updated = await store.call(store.update_crew, crew.id, **fields)
        self.ctx.audit(actor, "crew.restart", crew.id)
        self.wake()
        return updated or current

    async def stop(self, crew: Crew, *, actor: str) -> Crew:
        store = self.ctx.store
        async with self._lock(crew.id):
            updated = await store.call(store.update_crew, crew.id, desired=DESIRED_STOPPED)
        if updated is None:
            raise StoreError("not_found", "no such Crew")
        self.ctx.audit(actor, "crew.stop", crew.id)
        self.wake()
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
                try:
                    await backend.destroy(current, profile)
                except Exception as exc:  # noqa: BLE001 - reported, record kept
                    detail = _failure_text(exc)
                    await store.call(
                        store.update_crew, crew.id, state="failed", state_detail=detail
                    )
                    self.ctx.audit(actor, "crew.delete_failed", crew.id, detail=detail)
                    raise StoreError("sandbox_unavailable", detail) from None
            await self._disconnect(current, "the Crew was deleted")
            await store.call(store.revoke_crew_key, crew.id)
            await store.call(store.delete_crew, crew.id)
        self._locks.pop(crew.id, None)
        self._last_keepalive.pop(crew.id, None)
        self.ctx.audit(actor, "crew.delete", crew.id)

    def wake(self) -> None:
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
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def run(self) -> None:
        while not self._closing:
            self._wake.clear()
            try:
                await self.reconcile_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one bad pass never ends the loop
                logger.exception("private crews: a reconcile pass failed")
            await self.sleeper(self._wake, self.interval)

    async def reconcile_once(self) -> None:
        store = self.ctx.store
        crews = await store.call(store.all_crews)
        gate = asyncio.Semaphore(CONCURRENCY)

        async def one(crew: Crew) -> None:
            async with gate:
                try:
                    await self.reconcile_crew(crew.id)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - one Crew never stops the pass
                    logger.exception("private crews: reconciling %s failed", crew.id)

        await asyncio.gather(*(one(c) for c in crews))

    async def reconcile_crew(self, crew_id: str) -> None:
        store = self.ctx.store
        async with self._lock(crew_id):
            crew = await store.call(store.crew, crew_id)
            if crew is None:
                return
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
        problem = await store.call(run_as_identity.launch_problem, self.ctx, crew)
        if problem:
            await self._set(crew, state="failed", state_detail=problem, failures=MAX_FAILURES)
            self.ctx.audit(ACTOR, "crew.failed", crew.id, detail=problem)
            return

        async def mint() -> str:
            return await store.call(store.rotate_crew_key, crew_id)

        async def identity() -> dict[str, str]:
            return await run_as_identity.resolve_identity(self.ctx, crew)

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
        try:
            await backend.ensure_stopped(crew, profile)
        except Exception as exc:  # noqa: BLE001 - best effort; the Crew is failed already
            logger.warning("private crews: stopping failed %s: %s", crew.id, _failure_text(exc))

    async def _idle(self, crew: Crew, profile: SandboxProfile) -> bool:
        minutes = profile.idle_stop_minutes
        if minutes <= 0:
            return False
        since = max(crew.last_activity_at, crew.connected_at)
        if not since or self.clock() - since < minutes * 60:
            return False
        store = self.ctx.store
        await store.call(store.update_crew, crew.id, desired=DESIRED_STOPPED)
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
