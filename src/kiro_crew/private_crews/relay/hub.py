"""The relay hub: which Crew holds which endpoint's host connection right now.

One :class:`RelayHubImpl` per server, at ``ctx.hub``. The host leg attaches each
connection once it is ready and detaches it when it ends; the viewer leg asks the
hub for the endpoint's live connection and opens its streams there. The hub keeps
each Crew's ``state`` in step: ``running`` (with ``connected_at``) while it holds a
connection, ``starting`` when it loses one while still wanted, ``stopped`` when it
was asked to stop. A Crew draining before a stop or restart keeps ``draining``
when its connection comes and goes: only the reconciler moves it on. The drains
and the restart holds are :mod:`~kiro_crew.private_crews.relay.restarts`'.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Callable, Optional

from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_crews.relay.restarts import Restarts
from kiro_crew.private_crews.store import DESIRED_RUNNING, Store

if TYPE_CHECKING:
    from kiro_crew.private_crews.relay.host_leg import HostConnection, HostLegTimings
    from kiro_crew.private_crews.store_cluster import HostRoute

logger = logging.getLogger(__name__)

#: A Crew's last relayed request is recorded at most this often.
TOUCH_INTERVAL_SECONDS = 30.0
#: Recorded requests are written together, one transaction this often, so a
#: server relaying for thousands of Crews makes one write where it made one per Crew.
TOUCH_FLUSH_SECONDS = 5.0
#: Crews whose last touch the hub remembers; the oldest is forgotten past it.
TOUCH_TRACKED_CREWS = 100_000


class RelayHubImpl:
    """The registry of live host connections, keyed by endpoint id."""

    def __init__(
        self,
        ctx: ServerContext,
        *,
        timings: Optional["HostLegTimings"] = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        from kiro_crew.private_crews.relay.host_leg import HostLegTimings

        self.ctx = ctx
        self.timings = timings or HostLegTimings()
        self._monotonic = monotonic
        self._connections: dict[str, "HostConnection"] = {}
        self._touched: dict[str, float] = {}
        #: Touches not written yet: each Crew's latest request time, by the clock.
        self._pending_touches: dict[str, float] = {}
        self.restarts = Restarts(self.connection)

    # -- RelayHub ---------------------------------------------------------------------
    def is_connected(self, endpoint_id: str) -> bool:
        return self.connection(endpoint_id) is not None

    def connected_people(self, endpoint_id: str) -> int:
        conn = self.connection(endpoint_id)
        return conn.people() if conn is not None else 0

    async def disconnect(self, endpoint_id: str, *, code: int, reason: str) -> None:
        conn = self._connections.get(endpoint_id)
        if conn is not None:
            await conn.close(code, reason)

    async def end_viewer(self, member_id: str, *, crew_id: Optional[str] = None) -> int:
        """End ``member_id``'s open streams on ``crew_id``'s connection, or on every one."""
        ended = 0
        for conn in list(self._connections.values()):
            if crew_id is None or conn.crew_id == crew_id:
                ended += await conn.end_viewer(member_id)
        return ended

    async def recheck_viewers(self, crew_id: str) -> int:
        """End the streams on ``crew_id`` of every viewer who may not open it now."""
        conns = [c for c in self._connections.values() if c.crew_id == crew_id]
        if not conns:
            return 0
        store = self.ctx.store
        crew = await store.call(store.crew, crew_id)
        ended = 0
        for conn in conns:
            for member_id in conn.viewers():
                member = await store.call(store.member, member_id)
                allowed = (
                    crew is not None
                    and member is not None
                    and member.is_active
                    and (
                        crew.owner_id == member.id or await store.call(store.can_open, member, crew)
                    )
                )
                if not allowed:
                    ended += await conn.end_viewer(member_id)
        return ended

    # -- drains and restart holds (DrainingHub) ----------------------------------------
    def can_drain(self, endpoint_id: str) -> bool:
        return self.restarts.can_drain(endpoint_id)

    async def drain(self, endpoint_id: str, seconds: int, *, reason: str = "stop") -> str:
        return await self.restarts.drain(endpoint_id, seconds, reason=reason)

    def begin_restart_hold(self, endpoint_id: str, seconds: float) -> None:
        self.restarts.begin_hold(endpoint_id, seconds)

    def restarting(self, endpoint_id: str) -> bool:
        return self.restarts.holding(endpoint_id)

    async def restarting_now(self, endpoint_id: str) -> bool:
        """:meth:`restarting`, read where it is decided (a cluster's records)."""
        return self.restarting(endpoint_id)

    async def remote_route(self, endpoint_id: str) -> Optional["HostRoute"]:
        """The endpoint's route on another replica; a single node has none."""
        return None

    async def wait_for_host(
        self, endpoint_id: str
    ) -> tuple[Optional["HostConnection"], Optional["HostRoute"]]:
        """Wait out a restart hold: the new connection here, or its route elsewhere.

        :class:`~kiro_crew.private_crews.relay.restarts.HoldRefused` when the
        request is not kept.
        """
        return await self.restarts.wait_for_host(endpoint_id), None

    # -- the host leg -----------------------------------------------------------------
    def connection(self, endpoint_id: str) -> Optional["HostConnection"]:
        conn = self._connections.get(endpoint_id)
        return conn if conn is not None and not conn.closing else None

    async def attach(self, conn: "HostConnection") -> None:
        """Make *conn* its endpoint's connection; a connection it replaces is closed."""
        from kiro_crew.private_crews.relay.host_leg import CLOSE_REPLACED, CLOSE_SAME_INSTANCE

        # Recorded first, so a Crew the hub calls connected always reads as running.
        await self.ctx.store.call(_mark_connected, self.ctx.store, conn.crew_id, self.ctx.clock())
        previous = self._connections.get(conn.endpoint_id)
        self._connections[conn.endpoint_id] = conn
        if previous is not None and previous is not conn:
            # Another instance took the lease over; the same instance redialed.
            same = previous.instance_id == conn.instance_id
            await previous.close(
                CLOSE_SAME_INSTANCE if same else CLOSE_REPLACED,
                "replaced by a newer connection",
            )
        await self.restarts.attached(conn.endpoint_id)
        logger.info("relay: crew %s connected (instance %s)", conn.crew_id, conn.instance_id)

    async def detach(self, conn: "HostConnection") -> None:
        """*conn* ended; when it was still its endpoint's, the Crew reads as not connected."""
        if self._connections.get(conn.endpoint_id) is not conn:
            return
        del self._connections[conn.endpoint_id]
        self.restarts.detached(conn.endpoint_id)
        await self.ctx.store.call(_mark_disconnected, self.ctx.store, conn.crew_id)
        logger.info(
            "relay: crew %s disconnected (close %s)", conn.crew_id, conn.close_code or "none"
        )

    # -- the viewer leg ---------------------------------------------------------------
    def touch(self, crew_id: str) -> None:
        """Note a relayed request for *crew_id*, at most once per touch interval.

        The note is written by :meth:`flush_touches`, which the relay runs every
        :data:`TOUCH_FLUSH_SECONDS`; the idle stop it feeds counts in minutes.
        """
        now = self._monotonic()
        last = self._touched.pop(crew_id, None)
        if last is not None and now - last < TOUCH_INTERVAL_SECONDS:
            self._touched[crew_id] = last
            return
        self._touched[crew_id] = now
        while len(self._touched) > TOUCH_TRACKED_CREWS:
            self._touched.pop(next(iter(self._touched)))
        self._pending_touches[crew_id] = self.ctx.clock()

    async def flush_touches(self) -> None:
        """Write every noted request in one transaction.

        A write that fails (a busy database) puts its touches back, keeping a
        newer one noted meanwhile, so the next flush records them.
        """
        pending, self._pending_touches = self._pending_touches, {}
        if not pending:
            return
        try:
            await self.ctx.store.call(self.ctx.store.touch_crews, pending)
        except BaseException:
            for crew_id, at in pending.items():
                self._pending_touches[crew_id] = max(at, self._pending_touches.get(crew_id, at))
            raise

    async def flush_touches_forever(self, interval: float = TOUCH_FLUSH_SECONDS) -> None:
        while True:
            await asyncio.sleep(interval)
            try:
                await self.flush_touches()
            except Exception:  # noqa: BLE001 - the next flush tries again
                logger.exception("relay: recording Crew activity failed")

    # -- lifecycle --------------------------------------------------------------------
    async def close_all(self, code: int = 1001, reason: str = "the server is stopping") -> None:
        conns = list(self._connections.values())
        await asyncio.gather(*(c.close(code, reason) for c in conns), return_exceptions=True)
        await self.flush_touches()


def _mark_connected(store: Store, crew_id: str, now: float) -> None:
    crew = store.crew(crew_id)
    if crew is None or crew.desired != DESIRED_RUNNING:
        return
    if crew.state == "draining":
        # A draining Crew that redialed: the reconciler still owns its stop.
        store.update_crew(crew_id, connected_at=now)
    else:
        store.update_crew(crew_id, state="running", state_detail="", connected_at=now)


def _mark_disconnected(store: Store, crew_id: str) -> None:
    crew = store.crew(crew_id)
    if crew is None:
        return
    state = "starting" if crew.desired == DESIRED_RUNNING else "stopped"
    if crew.state != state and crew.state != "draining":
        store.update_crew(crew_id, state=state)
