"""The relay hub of one replica in a cluster (:mod:`~kiro_crew.private_crews.cluster`).

A :class:`ClusterRelayHub` is a :class:`~kiro_crew.private_crews.relay.hub.RelayHubImpl`
for the connections this replica holds, and answers for the rest of the cluster
through the shared records and the other replicas:

* **Routes.** A connection that attaches here claims its endpoint's route
  (``host_routes``) and ends any restart hold; one that ends here releases the
  route only while it is still its own, so a Crew that redialled another replica
  is not marked disconnected by the end of its old connection. A local
  connection whose route moved to another replica (a newer connection there) is
  closed as replaced at the next heartbeat. ``is_connected`` and
  ``connected_people`` read this replica's connections and the routes the
  heartbeat read.
* **Close, drain, re-check.** Asked of the replica holding the connection
  (``hub.disconnect``, ``hub.drain``) or of every replica (``hub.end_viewer``,
  ``hub.recheck_viewers``). A drain whose connection went away and came back on
  another replica is asked there with the time left, as one replica asks a
  reconnected connection again.
* **Restart holds.** Opened in the records as well as here, so a viewer request
  that lands on any replica while the Crew restarts waits for the new connection
  (:meth:`wait_for_host`), wherever it comes up, and is relayed or handed over.
  The waits are bounded per replica, as on a single node.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Optional

from kiro_crew.private_crews.cluster import CALL_TIMEOUT_SECONDS, Cluster, ClusterCallFailed
from kiro_crew.private_crews.relay.hub import RelayHubImpl, _mark_disconnected
from kiro_crew.private_crews.relay.restarts import (
    HOLD_WAIT_MAX_SECONDS,
    OUTCOME_DISCONNECTED,
    HoldRefused,
)
from kiro_crew.private_crews.store_cluster import HostRoute
from kiro_crew.relay_client.protocol import DRAIN_OUTCOME_TIMEOUT, FEATURE_CREW_DRAIN

if TYPE_CHECKING:
    from kiro_crew.private_crews.context import ServerContext
    from kiro_crew.private_crews.relay.host_leg import HostConnection, HostLegTimings

logger = logging.getLogger(__name__)

#: How often a viewer request held for a restart looks for the new connection
#: on another replica.
HOLD_POLL_SECONDS = 0.25
#: Close code for a local connection another replica's newer one replaced.
_CLOSE_REPLACED = 4409


class ClusterRelayHub(RelayHubImpl):
    """See the module docstring."""

    def __init__(
        self,
        ctx: "ServerContext",
        cluster: Cluster,
        *,
        timings: Optional["HostLegTimings"] = None,
        hold_poll: float = HOLD_POLL_SECONDS,
    ) -> None:
        super().__init__(ctx, timings=timings)
        self.cluster = cluster
        self.hold_poll = hold_poll
        #: When each local connection attached, as its route records it.
        self._attached_at: dict[str, float] = {}
        self._people_sent: dict[str, int] = {}
        self._held: dict[str, int] = {}
        self._held_total = 0
        cluster.register("hub.disconnect", self._rpc_disconnect)
        cluster.register("hub.drain", self._rpc_drain)
        cluster.register("hub.end_viewer", self._rpc_end_viewer)
        cluster.register("hub.recheck_viewers", self._rpc_recheck)
        cluster.heartbeat_listeners.append(self._upkeep)

    # -- what the rest of the server reads -----------------------------------------------
    def _remote(self, endpoint_id: str) -> Optional[HostRoute]:
        return self.cluster.routes.get(endpoint_id)

    def is_connected(self, endpoint_id: str) -> bool:
        return self.connection(endpoint_id) is not None or self._remote(endpoint_id) is not None

    def connected_people(self, endpoint_id: str) -> int:
        conn = self.connection(endpoint_id)
        if conn is not None:
            return conn.people()
        route = self._remote(endpoint_id)
        return route.people if route is not None else 0

    async def remote_route(self, endpoint_id: str) -> Optional[HostRoute]:
        """The live route of ``endpoint_id`` on another replica, read now."""
        if self.connection(endpoint_id) is not None:
            return None
        store = self.ctx.store
        route = await store.call(store.route, endpoint_id)
        if route is None or route.replica_id == self.cluster.replica_id:
            return None
        return route

    # -- attach and detach ---------------------------------------------------------------
    async def attach(self, conn: "HostConnection") -> None:
        store = self.ctx.store
        at = self.ctx.clock()
        await store.call(
            store.claim_route,
            conn.endpoint_id,
            self.cluster.replica_id,
            conn.instance_id,
            FEATURE_CREW_DRAIN in conn.features,
            at,
        )
        self._attached_at[conn.endpoint_id] = at
        self.cluster.routes.pop(conn.endpoint_id, None)
        self.cluster.holds.pop(conn.endpoint_id, None)
        await store.call(store.end_restart_hold, conn.endpoint_id)
        await super().attach(conn)

    async def detach(self, conn: "HostConnection") -> None:
        if self._connections.get(conn.endpoint_id) is not conn:
            return
        del self._connections[conn.endpoint_id]
        self.restarts.detached(conn.endpoint_id)
        self._people_sent.pop(conn.endpoint_id, None)
        at = self._attached_at.pop(conn.endpoint_id, None)
        store = self.ctx.store
        owned = at is not None and await store.call(
            store.release_route, conn.endpoint_id, self.cluster.replica_id, at
        )
        if owned:
            await store.call(_mark_disconnected, store, conn.crew_id)
        logger.info(
            "relay: crew %s disconnected (close %s)", conn.crew_id, conn.close_code or "none"
        )

    async def _upkeep(self) -> None:
        """Each heartbeat: close a connection another replica took over; send people counts."""
        store = self.ctx.store
        candidates = [
            (endpoint_id, conn)
            for endpoint_id, conn in list(self._connections.items())
            if endpoint_id in self.cluster.routes
        ]
        moved = []
        for endpoint_id, conn in candidates:
            # The cached routes may predate this replica's own claim: the records
            # say who holds the endpoint now.
            route = await store.call(store.route, endpoint_id)
            if route is not None and route.replica_id != self.cluster.replica_id:
                moved.append(conn)
        for conn in moved:
            # In the background: a close waits for the Crew's answer, and the
            # heartbeat must never wait on a peer.
            self.cluster.spawn(conn.close(_CLOSE_REPLACED, "replaced by a newer connection"))
        counts = {
            endpoint_id: conn.people()
            for endpoint_id, conn in self._connections.items()
            if self._people_sent.get(endpoint_id) != conn.people()
        }
        if counts:
            await store.call(store.record_people, self.cluster.replica_id, counts)
            self._people_sent.update(counts)

    # -- close and re-check, wherever the connection is ----------------------------------
    async def disconnect(self, endpoint_id: str, *, code: int, reason: str) -> None:
        if self._connections.get(endpoint_id) is not None:
            await super().disconnect(endpoint_id, code=code, reason=reason)
            return
        store = self.ctx.store
        route = await store.call(store.route, endpoint_id)
        if route is None or route.replica_id == self.cluster.replica_id:
            return
        await self.cluster.call(
            route.replica_url,
            "hub.disconnect",
            {"endpoint_id": endpoint_id, "code": code, "reason": reason},
        )

    async def _rpc_disconnect(self, payload: dict[str, Any]) -> dict[str, Any]:
        endpoint_id = str(payload.get("endpoint_id", ""))
        store = self.ctx.store
        # A restart opened its hold in the records: hold here too, so the viewers
        # this connection carried are told the Crew is restarting.
        until = await store.call(store.restart_hold, endpoint_id)
        if until:
            self.restarts.begin_hold(endpoint_id, max(0.0, until - self.ctx.clock()))
        await super().disconnect(
            endpoint_id, code=int(payload.get("code", 1000)), reason=str(payload.get("reason", ""))
        )
        return {}

    async def end_viewer(self, member_id: str, *, crew_id: Optional[str] = None) -> int:
        ended = await super().end_viewer(member_id, crew_id=crew_id)
        answers = await self.cluster.broadcast(
            "hub.end_viewer", {"member_id": member_id, "crew_id": crew_id}
        )
        return ended + sum(int(a.get("ended", 0)) for a in answers)

    async def _rpc_end_viewer(self, payload: dict[str, Any]) -> dict[str, Any]:
        crew_id = payload.get("crew_id")
        ended = await super().end_viewer(
            str(payload.get("member_id", "")),
            crew_id=str(crew_id) if isinstance(crew_id, str) else None,
        )
        return {"ended": ended}

    async def recheck_viewers(self, crew_id: str) -> int:
        ended = await super().recheck_viewers(crew_id)
        answers = await self.cluster.broadcast("hub.recheck_viewers", {"crew_id": crew_id})
        return ended + sum(int(a.get("ended", 0)) for a in answers)

    async def _rpc_recheck(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {"ended": await super().recheck_viewers(str(payload.get("crew_id", "")))}

    # -- drains --------------------------------------------------------------------------
    def can_drain(self, endpoint_id: str) -> bool:
        if self.connection(endpoint_id) is not None:
            return super().can_drain(endpoint_id)
        route = self._remote(endpoint_id)
        return route is not None and route.drain

    async def drain(self, endpoint_id: str, seconds: int, *, reason: str = "stop") -> str:
        """Drain the Crew on whichever replica holds it, following it if it moves."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        margin = self.restarts.answer_margin
        while True:
            left = max(0, int(deadline - loop.time()))
            if self.connection(endpoint_id) is not None:
                outcome = await super().drain(endpoint_id, left, reason=reason)
            else:
                store = self.ctx.store
                route = await store.call(store.route, endpoint_id)
                if route is None or route.replica_id == self.cluster.replica_id:
                    outcome = await super().drain(endpoint_id, left, reason=reason)
                else:
                    try:
                        answer = await self.cluster.call(
                            route.replica_url,
                            "hub.drain",
                            {"endpoint_id": endpoint_id, "seconds": left, "reason": reason},
                            timeout=left + margin + CALL_TIMEOUT_SECONDS,
                        )
                        outcome = str(answer.get("outcome", OUTCOME_DISCONNECTED))
                    except ClusterCallFailed:
                        outcome = OUTCOME_DISCONNECTED
            if outcome != OUTCOME_DISCONNECTED or loop.time() >= deadline:
                return outcome
            # The connection left the replica that asked; ask wherever it is now.
            store = self.ctx.store
            route = await store.call(store.route, endpoint_id)
            if route is None and self.connection(endpoint_id) is None:
                return outcome
            if loop.time() >= deadline + margin:
                return DRAIN_OUTCOME_TIMEOUT

    async def _rpc_drain(self, payload: dict[str, Any]) -> dict[str, Any]:
        outcome = await super().drain(
            str(payload.get("endpoint_id", "")),
            int(payload.get("seconds", 0)),
            reason=str(payload.get("reason", "stop")),
        )
        return {"outcome": outcome}

    # -- restart holds -------------------------------------------------------------------
    def begin_restart_hold(self, endpoint_id: str, seconds: float) -> None:
        if seconds <= 0:
            return
        super().begin_restart_hold(endpoint_id, seconds)
        until = self.ctx.clock() + seconds
        self.cluster.holds[endpoint_id] = until
        # Written before the old connection is closed, so every replica holds.
        self.ctx.store.hold_restart(endpoint_id, until)

    def restarting(self, endpoint_id: str) -> bool:
        if self.is_connected(endpoint_id):
            return False
        if super().restarting(endpoint_id):
            return True
        return self.cluster.holds.get(endpoint_id, 0.0) > self.ctx.clock()

    async def restarting_now(self, endpoint_id: str) -> bool:
        if self.connection(endpoint_id) is not None:
            return False
        if super().restarting(endpoint_id):
            return True
        store = self.ctx.store
        return bool(await store.call(store.restart_hold, endpoint_id))

    async def wait_for_host(
        self, endpoint_id: str
    ) -> tuple[Optional["HostConnection"], Optional[HostRoute]]:
        """Wait for the restarting Crew's new connection on any replica.

        ``(connection, None)`` when it came up here, ``(None, route)`` when on
        another replica; :class:`HoldRefused` when the request is not kept.
        """
        store = self.ctx.store
        until = await store.call(store.restart_hold, endpoint_id)
        loop = asyncio.get_running_loop()
        local_hold = super().restarting(endpoint_id)
        if not until and not local_hold:
            return None, None
        if (
            self._held.get(endpoint_id, 0) >= self.restarts.held_per_crew
            or self._held_total >= self.restarts.held_total
        ):
            raise HoldRefused("too many requests are waiting for this Crew")
        window = (until - self.ctx.clock()) if until else self.restarts.hold_wait_max
        deadline = loop.time() + min(self.restarts.hold_wait_max or HOLD_WAIT_MAX_SECONDS, window)
        self._held[endpoint_id] = self._held.get(endpoint_id, 0) + 1
        self._held_total += 1
        try:
            while loop.time() < deadline:
                conn = self.connection(endpoint_id)
                if conn is not None:
                    return conn, None
                route = await store.call(store.route, endpoint_id)
                if route is not None and route.replica_id != self.cluster.replica_id:
                    return None, route
                await asyncio.sleep(min(self.hold_poll, max(0.0, deadline - loop.time())))
            raise HoldRefused("the Crew did not come back in time")
        finally:
            self._held[endpoint_id] -= 1
            if not self._held[endpoint_id]:
                del self._held[endpoint_id]
            self._held_total -= 1
