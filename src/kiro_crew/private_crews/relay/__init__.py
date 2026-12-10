"""Private Shared Crews: the relay, server side of Kiro relay protocol v1.

* :mod:`~kiro_crew.private_crews.relay.hub` -- which Crew holds which endpoint.
* :mod:`~kiro_crew.private_crews.relay.host_leg` -- ``GET /_relay/host``, the
  WebSocket each hosted Crew's relay client holds open.
* :mod:`~kiro_crew.private_crews.relay.viewer_leg` -- requests for a Crew's own
  host name, relayed down that Crew's host connection.
* :mod:`~kiro_crew.private_crews.relay.streams` -- one relayed exchange or WebSocket.

:func:`install` wires them, the lease service (``/cps``) and the key set a Crew
checks access tokens against (``/.well-known/jwks.json``) onto the server's app.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import AsyncIterator, Optional

from aiohttp import web

from kiro_crew.private_crews import lease_service
from kiro_crew.private_crews.context import CONTEXT_KEY, ServerContext, context_of
from kiro_crew.private_crews.relay.host_leg import HOST_PATH, HostLegTimings, handle_host
from kiro_crew.private_crews.relay.hub import RelayHubImpl
from kiro_crew.private_crews.relay.viewer_leg import (
    VIEWER_STATE_KEY,
    ViewerState,
    crew_host_middleware,
)
from kiro_crew.relay_client.access_token import KEY_SET_PATH

__all__ = ["HUB_KEY", "crew_host_middleware", "install"]

HUB_KEY: web.AppKey[RelayHubImpl] = web.AppKey("private_crews_relay_hub", RelayHubImpl)
#: How long a client may cache the key set; a rotation keeps the old key published
#: for longer than any token it signed lives.
KEY_SET_MAX_AGE_SECONDS = 300


async def _key_set(request: web.Request) -> web.Response:
    response = web.json_response(context_of(request.app).signer.key_set())
    response.headers["Cache-Control"] = f"public, max-age={KEY_SET_MAX_AGE_SECONDS}"
    return response


def install(
    app: web.Application,
    ctx: ServerContext,
    *,
    timings: Optional[HostLegTimings] = None,
) -> RelayHubImpl:
    """Register the relay's routes, its first middleware and its shutdown on ``app``.

    :func:`crew_host_middleware` is appended to the middlewares registered so far,
    so it runs before every layer added after this call: on a bare app it is the
    first, and the server assembly installs the relay right after its front
    layer (the Host check and trusted-proxy handling), ahead of sign-in.
    """
    if CONTEXT_KEY not in app:
        app[CONTEXT_KEY] = ctx
    hub: RelayHubImpl
    if ctx.cluster is not None:
        from kiro_crew.private_crews.relay.cluster_hub import ClusterRelayHub

        hub = ClusterRelayHub(ctx, ctx.cluster, timings=timings)
    else:
        hub = RelayHubImpl(ctx, timings=timings)
    ctx.hub = hub
    app[HUB_KEY] = hub
    app[VIEWER_STATE_KEY] = ViewerState()
    app.router.add_get(HOST_PATH, handle_host)
    app.router.add_get(KEY_SET_PATH, _key_set)
    lease_service.install(app)
    if crew_host_middleware not in app.middlewares:
        app.middlewares.append(crew_host_middleware)

    async def _close_host_connections(_app: web.Application) -> None:
        await hub.close_all()

    async def _record_activity(_app: web.Application) -> AsyncIterator[None]:
        task = asyncio.create_task(hub.flush_touches_forever(), name="relay-activity")
        yield
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    app.on_shutdown.append(_close_host_connections)
    app.on_cleanup.append(_close_host_connections)
    app.cleanup_ctx.append(_record_activity)
    return hub
