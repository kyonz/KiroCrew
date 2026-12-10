"""The sandboxes part on a clustered server (:mod:`~kiro_crew.private_crews.cluster`).

* :class:`LeaderRoutedOrchestrator` -- a Crew's start, stop, restart and delete
  run on the replica holding the reconciler's leader lease, wherever the request
  landed, so one process owns every Crew's lifecycle (its per-Crew locks, drains
  and restart bookkeeping) exactly as on a single node. The leader's answer is
  read back from the shared records. With no live leader (every replica just
  started), the replica that took the request runs it itself: nobody else is
  reconciling then.
* :class:`ClusterRunnerQueue` -- a runner's long poll may wait on any replica, and
  its work is queued by the leader. Queuing wakes every replica's poll for that
  runner, and a poll that missed the call still finds the work within
  :data:`QUEUE_PROBE_SECONDS`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any, Optional

from kiro_crew.private_crews.cluster import Cluster, ClusterCallFailed
from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_crews.sandboxes.orchestrator import LEADER_NAME, SandboxOrchestrator
from kiro_crew.private_crews.sandboxes.runners import RunnerQueue
from kiro_crew.private_crews.store import Crew, StoreError

logger = logging.getLogger(__name__)

#: How often a waiting long poll looks for queued work itself.
QUEUE_PROBE_SECONDS = 2.0
#: A lifecycle call may wait this long for the leader (a delete waits on the backend).
LIFECYCLE_CALL_SECONDS = 120.0
_OPERATIONS = ("start", "stop", "restart", "destroy")


class LeaderRoutedOrchestrator:
    """Implements :class:`~kiro_crew.private_crews.context.Orchestrator`; see the module."""

    def __init__(self, ctx: ServerContext, local: SandboxOrchestrator, cluster: Cluster) -> None:
        self.ctx = ctx
        self.local = local
        self.cluster = cluster
        # The leader lease names its holder by replica id, so peers find its URL.
        local.holder = cluster.replica_id
        for operation in _OPERATIONS:
            cluster.register(f"orchestrator.{operation}", self._serve(operation))
        cluster.register("orchestrator.wake", self._serve_wake)

    @property
    def backends(self) -> dict[str, Any]:
        return self.local.backends

    async def start(self, crew: Crew, *, actor: str) -> Crew:
        return await self._route("start", crew, actor)

    async def stop(self, crew: Crew, *, actor: str) -> Crew:
        return await self._route("stop", crew, actor)

    async def restart(self, crew: Crew, *, actor: str) -> Crew:
        return await self._route("restart", crew, actor)

    async def destroy(self, crew: Crew, *, actor: str) -> None:
        await self._route("destroy", crew, actor)

    def wake(self, crew_id: Optional[str] = None) -> None:
        self.local.wake(crew_id)
        self.cluster.spawn(self._wake_leader(crew_id))

    async def _wake_leader(self, crew_id: Optional[str]) -> None:
        url = await self.cluster.leader_url(LEADER_NAME)
        if url is not None:
            await self.cluster.call(url, "orchestrator.wake", {"crew_id": crew_id})

    async def _route(self, operation: str, crew: Crew, actor: str) -> Any:
        url = await self.cluster.leader_url(LEADER_NAME)
        if url is None:
            return await getattr(self.local, operation)(crew, actor=actor)
        try:
            answer = await self.cluster.call(
                url,
                f"orchestrator.{operation}",
                {"crew_id": crew.id, "actor": actor},
                timeout=LIFECYCLE_CALL_SECONDS,
            )
        except ClusterCallFailed as exc:
            logger.warning("private crews: the reconciler's leader did not answer: %s", exc)
            raise StoreError("busy", "The server is busy. Try again.") from None
        error = answer.get("error")
        if isinstance(error, dict):
            raise StoreError(str(error.get("code", "failed")), str(error.get("message", "")))
        if operation == "destroy":
            return None
        store = self.ctx.store
        fresh = await store.call(store.crew, crew.id)
        if fresh is None:
            raise StoreError("not_found", "no such Crew")
        return fresh

    def _serve(self, operation: str) -> Any:
        async def serve(payload: dict[str, Any]) -> dict[str, Any]:
            store = self.ctx.store
            crew = await store.call(store.crew, str(payload.get("crew_id", "")))
            if crew is None:
                return {"error": {"code": "not_found", "message": "no such Crew"}}
            try:
                await getattr(self.local, operation)(crew, actor=str(payload.get("actor", "")))
            except StoreError as exc:
                return {"error": {"code": exc.code, "message": str(exc)}}
            return {}

        return serve

    async def _serve_wake(self, payload: dict[str, Any]) -> dict[str, Any]:
        crew_id = payload.get("crew_id")
        self.local.wake(crew_id if isinstance(crew_id, str) else None)
        return {}


class ClusterRunnerQueue(RunnerQueue):
    """A :class:`RunnerQueue` whose wakes reach every replica; see the module docstring."""

    def __init__(
        self, ctx: ServerContext, cluster: Cluster, *, probe: float = QUEUE_PROBE_SECONDS
    ) -> None:
        super().__init__()
        self.ctx = ctx
        self.cluster = cluster
        self.probe = probe
        cluster.register("runners.notify", self._serve_notify)

    def notify(self, runner_id: str) -> None:
        super().notify(runner_id)
        self.cluster.spawn(self.cluster.broadcast("runners.notify", {"runner_id": runner_id}))

    async def _serve_notify(self, payload: dict[str, Any]) -> dict[str, Any]:
        super().notify(str(payload.get("runner_id", "")))
        return {}

    async def wait(self, runner_id: str, timeout: float) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        store = self.ctx.store
        while True:
            left = deadline - loop.time()
            if left <= 0:
                return False
            if await super().wait(runner_id, min(left, self.probe)):
                return True
            with contextlib.suppress(Exception):
                if await store.call(store.has_queued_work, runner_id):
                    return True
