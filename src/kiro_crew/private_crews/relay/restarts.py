"""What the relay hub does for a Crew that is draining or restarting.

Two pieces, both per endpoint and in memory:

* **Drains.** :meth:`Restarts.drain` sends the Crew's host connection the
  ``crew-drain`` extension frame (``relay_client.protocol``) and waits for its
  ``crew-drained`` answer, bounded by the drain plus :data:`DRAIN_ANSWER_MARGIN_SECONDS`.
  A connection that ends meanwhile and comes back (a relay blip) is asked again
  with the time left; one that stays away for :data:`RECONNECT_GRACE_SECONDS`
  ends the wait as ``disconnected``. A Crew that did not agree the extension
  (an older Crew) cannot drain: :meth:`Restarts.can_drain` says so and the
  reconciler stops it at once, as before.
* **Holds.** From the moment the reconciler stops a restarting Crew's sandbox
  until its new sandbox's host connection is ready (or the hold window runs out),
  a viewer's HTTP request waits (:meth:`Restarts.wait_for_host`) instead of
  failing, and is relayed to the new Crew once it connects. The wait is bounded
  per request (:data:`HOLD_WAIT_MAX_SECONDS` and the window), per Crew
  (:data:`HELD_PER_CREW`) and in total (:data:`HELD_TOTAL`); past any bound the
  request is answered 503 ``crew_restarting`` with ``Retry-After``. Nothing is
  buffered: a held request's body is still in the viewer's connection, read
  only once it is relayed. A WebSocket is not held: an upgrade in the window is
  accepted and closed with :data:`CLOSE_CREW_RESTARTING`, as is every viewer
  WebSocket the old connection carried, so the dashboard shows the Crew as
  restarting and reconnects.

The clock (``loop.time``) is the event loop's; waits are events with timeouts.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Optional

from kiro_crew.relay_client.protocol import (
    CREW_DRAIN_MAX_SECONDS,
    DRAIN_OUTCOME_TIMEOUT,
    DRAIN_REASON_STOP,
    FEATURE_CREW_DRAIN,
    build_crew_drain,
)

if TYPE_CHECKING:
    from kiro_crew.private_crews.relay.host_leg import HostConnection

logger = logging.getLogger(__name__)

#: The viewer close code (in the relay's own 4400 block) for "this Crew is
#: restarting, reconnect": the dashboard waits calmly and keeps retrying.
CLOSE_CREW_RESTARTING = 4412
CLOSE_CREW_RESTARTING_REASON = "crew restarting"
#: The error code of a request the hold could not keep.
ERR_CREW_RESTARTING = "crew_restarting"
#: What a refused request's ``Retry-After`` says.
RETRY_AFTER_SECONDS = 5
#: Past the drain, how long the relay waits for the Crew's answer.
DRAIN_ANSWER_MARGIN_SECONDS = 30.0
#: How long a draining Crew's connection may stay away before the wait ends.
RECONNECT_GRACE_SECONDS = 30.0
#: A drain whose connection ended for good.
OUTCOME_DISCONNECTED = "disconnected"
#: The longest one held request waits.
HOLD_WAIT_MAX_SECONDS = 120.0
#: Requests held at once, for one Crew and for the whole server.
HELD_PER_CREW = 32
HELD_TOTAL = 1024


class HoldRefused(Exception):
    """The request cannot be held (a bound is full) or its wait ran out."""


@dataclass
class _Drain:
    seconds: int
    reason: str
    deadline: float
    answer: "asyncio.Future[str]"
    lost: Optional[asyncio.TimerHandle] = None


@dataclass
class _Hold:
    until: float
    held: int = 0
    connected: asyncio.Event = field(default_factory=asyncio.Event)


class Restarts:
    """The hub's drains and holds; the hub calls :meth:`attached` and :meth:`detached`."""

    def __init__(
        self,
        connection: Callable[[str], Optional["HostConnection"]],
        *,
        answer_margin: float = DRAIN_ANSWER_MARGIN_SECONDS,
        reconnect_grace: float = RECONNECT_GRACE_SECONDS,
        hold_wait_max: float = HOLD_WAIT_MAX_SECONDS,
        held_per_crew: int = HELD_PER_CREW,
        held_total: int = HELD_TOTAL,
    ) -> None:
        self._connection = connection
        self.answer_margin = answer_margin
        self.reconnect_grace = reconnect_grace
        self.hold_wait_max = hold_wait_max
        self.held_per_crew = held_per_crew
        self.held_total = held_total
        self._drains: dict[str, _Drain] = {}
        self._holds: dict[str, _Hold] = {}
        self._held = 0

    # -- drains --------------------------------------------------------------------------
    def can_drain(self, endpoint_id: str) -> bool:
        conn = self._connection(endpoint_id)
        return conn is not None and FEATURE_CREW_DRAIN in conn.features

    async def drain(
        self, endpoint_id: str, seconds: int, *, reason: str = DRAIN_REASON_STOP
    ) -> str:
        """Ask the Crew to drain within *seconds*; ``drained``, ``timeout`` or ``disconnected``."""
        loop = asyncio.get_running_loop()
        pending = self._drains.get(endpoint_id)
        if pending is None:
            pending = _Drain(seconds, reason, loop.time() + seconds, loop.create_future())
            self._drains[endpoint_id] = pending
            await self._ask(endpoint_id, pending)
        try:
            wait = pending.deadline - loop.time() + self.answer_margin
            return await asyncio.wait_for(asyncio.shield(pending.answer), max(0.0, wait))
        except asyncio.TimeoutError:
            logger.warning("relay: %s did not answer its drain in time", endpoint_id)
            return DRAIN_OUTCOME_TIMEOUT
        finally:
            if self._drains.get(endpoint_id) is pending:
                del self._drains[endpoint_id]
                if pending.lost is not None:
                    pending.lost.cancel()

    async def _ask(self, endpoint_id: str, pending: _Drain) -> None:
        conn = self._connection(endpoint_id)
        if conn is None or FEATURE_CREW_DRAIN not in conn.features:
            self._lose_later(endpoint_id, pending)
            return
        left = max(0, int(pending.deadline - asyncio.get_running_loop().time()))
        frame = build_crew_drain(min(left, CREW_DRAIN_MAX_SECONDS), pending.reason)
        try:
            await conn.send(frame)
        except ConnectionError:
            self._lose_later(endpoint_id, pending)

    def _lose_later(self, endpoint_id: str, pending: _Drain) -> None:
        if pending.lost is None and not pending.answer.done():
            pending.lost = asyncio.get_running_loop().call_later(
                self.reconnect_grace, _resolve, pending.answer, OUTCOME_DISCONNECTED
            )

    def drained(self, endpoint_id: str, outcome: str) -> None:
        """The Crew answered ``crew-drained``."""
        pending = self._drains.get(endpoint_id)
        if pending is not None:
            _resolve(pending.answer, outcome)

    # -- holds ---------------------------------------------------------------------------
    def begin_hold(self, endpoint_id: str, seconds: float) -> None:
        """Hold viewers' requests for *endpoint_id* until a new host connects, at most *seconds*."""
        if seconds <= 0:
            return
        until = asyncio.get_running_loop().time() + seconds
        hold = self._holds.get(endpoint_id)
        if hold is None:
            self._holds[endpoint_id] = _Hold(until)
        else:
            hold.until = max(hold.until, until)
            hold.connected.clear()

    def holding(self, endpoint_id: str) -> bool:
        hold = self._holds.get(endpoint_id)
        if hold is None:
            return False
        if asyncio.get_running_loop().time() >= hold.until:
            if not hold.held:
                del self._holds[endpoint_id]
            return False
        return True

    async def wait_for_host(self, endpoint_id: str) -> Optional["HostConnection"]:
        """Wait for the restarting Crew's new host connection; :class:`HoldRefused` if not kept."""
        if not self.holding(endpoint_id):
            return None
        hold = self._holds[endpoint_id]
        if hold.held >= self.held_per_crew or self._held >= self.held_total:
            raise HoldRefused("too many requests are waiting for this Crew")
        wait = min(self.hold_wait_max, hold.until - asyncio.get_running_loop().time())
        hold.held += 1
        self._held += 1
        try:
            await asyncio.wait_for(hold.connected.wait(), max(0.0, wait))
        except asyncio.TimeoutError:
            raise HoldRefused("the Crew did not come back in time") from None
        finally:
            hold.held -= 1
            self._held -= 1
            if not hold.held and self._holds.get(endpoint_id) is hold and hold.connected.is_set():
                del self._holds[endpoint_id]
        conn = self._connection(endpoint_id)
        if conn is None:
            raise HoldRefused("the Crew's new connection closed")
        return conn

    # -- what the hub reports ------------------------------------------------------------
    async def attached(self, endpoint_id: str) -> None:
        """A host connection for *endpoint_id* is ready: release held requests, re-ask a drain."""
        hold = self._holds.get(endpoint_id)
        if hold is not None:
            hold.connected.set()
            if not hold.held:
                del self._holds[endpoint_id]
        pending = self._drains.get(endpoint_id)
        if pending is not None and not pending.answer.done():
            if pending.lost is not None:
                pending.lost.cancel()
                pending.lost = None
            await self._ask(endpoint_id, pending)

    def detached(self, endpoint_id: str) -> None:
        pending = self._drains.get(endpoint_id)
        if pending is not None:
            self._lose_later(endpoint_id, pending)


def _resolve(answer: "asyncio.Future[str]", outcome: str) -> None:
    if not answer.done():
        answer.set_result(outcome)
