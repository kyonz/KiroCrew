"""The one object every part of the server shares, and the seams between the parts.

:class:`ServerContext` is built once by :mod:`~kiro_crew.private_crews.server` and
stored on the aiohttp app under :data:`CONTEXT_KEY`. The parts meet only through
the protocols below, so the relay, the API, sign-in and the sandboxes can each be
built and tested alone:

* :class:`RelayHub` -- which Crews hold a host connection, and the way a viewer
  request reaches one (:mod:`~kiro_crew.private_crews.relay.hub`); a hub that
  can also drain a Crew and hold its viewers across a restart is a
  :class:`DrainingHub`.
* :class:`Orchestrator` -- asks a Crew's sandbox to start, stop or go away
  (:mod:`~kiro_crew.private_crews.sandboxes.orchestrator`).

``ctx.config`` is the live config: a settings save replaces it through
:meth:`ServerContext.apply_config`, so a part reads it per request rather than
keeping its own copy. A part that must keep something built from it (sign-in
clients, sandbox backends) registers a listener in ``config_listeners``.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Protocol, runtime_checkable

from aiohttp import web

from kiro_crew.private_crews.config import ServerConfig
from kiro_crew.private_crews.store import Crew, Member, Store
from kiro_crew.private_crews.tokens import Signer

logger = logging.getLogger(__name__)

CONTEXT_KEY: web.AppKey["ServerContext"] = web.AppKey("private_crews_context")
#: Request key under which sign-in publishes the authenticated member.
MEMBER_KEY = "private_crews_member"
#: Request key: how the member authenticated (``session``, ``api_token``).
AUTH_KIND_KEY = "private_crews_auth_kind"


class RelayHub(Protocol):
    def is_connected(self, endpoint_id: str) -> bool:
        """Whether a Crew instance holds the endpoint's host connection now."""
        ...

    def connected_people(self, endpoint_id: str) -> int:
        """How many viewers have a stream open on the endpoint now."""
        ...

    async def disconnect(self, endpoint_id: str, *, code: int, reason: str) -> None:
        """Close the endpoint's host connection, if any."""
        ...

    async def end_viewer(self, member_id: str, *, crew_id: Optional[str] = None) -> int:
        """End the member's open streams on one Crew, or on every Crew; how many."""
        ...

    async def recheck_viewers(self, crew_id: str) -> int:
        """End the Crew's streams of every viewer who may not open it now; how many."""
        ...


@runtime_checkable
class DrainingHub(Protocol):
    """A hub that asks a Crew to finish its work and holds its viewers across a restart."""

    def can_drain(self, endpoint_id: str) -> bool:
        """Whether the endpoint's connection agreed the ``crew-drain`` extension."""
        ...

    async def drain(self, endpoint_id: str, seconds: int, *, reason: str = "stop") -> str:
        """Ask the Crew to drain; ``drained``, ``timeout`` or ``disconnected``."""
        ...

    def begin_restart_hold(self, endpoint_id: str, seconds: float) -> None:
        """Hold viewers' requests until a new host connects, at most *seconds*."""
        ...

    def restarting(self, endpoint_id: str) -> bool:
        """Whether a restart hold is open for the endpoint."""
        ...


class Orchestrator(Protocol):
    async def start(self, crew: Crew, *, actor: str) -> Crew:
        """Set ``desired`` running and wake the reconciler; the updated Crew."""
        ...

    async def restart(self, crew: Crew, *, actor: str) -> Crew:
        """Stop the Crew's sandbox and start it again with what the Crew is set to now."""
        ...

    async def stop(self, crew: Crew, *, actor: str) -> Crew:
        """Set ``desired`` stopped and wake the reconciler; the updated Crew."""
        ...

    async def destroy(self, crew: Crew, *, actor: str) -> None:
        """Remove the Crew's sandbox and its storage, then its record."""
        ...

    def wake(self, crew_id: Optional[str] = None) -> None:
        """Reconcile *crew_id* soon; with none, every Crew (a full pass)."""
        ...


@dataclass
class ServerContext:
    config: ServerConfig
    store: Store
    signer: Signer
    hub: Optional[RelayHub] = None
    orchestrator: Optional[Orchestrator] = None
    #: This replica's :class:`~kiro_crew.private_crews.cluster.Cluster` on a clustered
    #: server; ``None`` on a single node.
    cluster: Optional[Any] = None
    clock: Callable[[], float] = time.time
    #: Free slots a part may hang its own state on, keyed by module name.
    extras: dict[str, Any] = field(default_factory=dict)
    #: Called as ``listener(old, new)`` after :meth:`apply_config` swaps the config.
    config_listeners: list[Callable[[ServerConfig, ServerConfig], None]] = field(
        default_factory=list
    )

    def apply_config(self, config: ServerConfig) -> None:
        """Make ``config`` the live config, then tell every listener."""
        old, self.config = self.config, config
        for listener in list(self.config_listeners):
            listener(old, config)

    def audit(self, actor: Member | str, action: str, target: str = "", **detail: Any) -> None:
        """One audit row; ``actor`` a member or a system component name."""
        name = actor.id if isinstance(actor, Member) else actor
        self.store.audit(name, action, target, **detail)


def context_of(app: web.Application) -> ServerContext:
    return app[CONTEXT_KEY]


async def end_viewer_access(
    ctx: ServerContext, member_id: str = "", *, crew_id: Optional[str] = None
) -> None:
    """End open streams whose viewer just lost access; never fails the caller.

    With ``member_id``, that member's streams (on ``crew_id``, or every Crew); with
    ``crew_id`` alone, the Crew's viewers who may not open it now.
    """
    hub = ctx.hub
    if hub is None:
        return
    try:
        if member_id:
            ended = await hub.end_viewer(member_id, crew_id=crew_id)
        elif crew_id:
            ended = await hub.recheck_viewers(crew_id)
        else:
            return
    except Exception:  # noqa: BLE001 - the access change is made; the relay must not undo it
        logger.exception("relay: ending a revoked viewer's streams failed")
        return
    if ended:
        logger.info("relay: ended %d stream(s) of a viewer whose access ended", ended)
