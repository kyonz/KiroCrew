"""The Private Shared Crews web app: assembly, the front middlewares and the lifecycle.

:func:`build_context` opens the records and the signing key for a config;
:func:`build_app` assembles the parts; :func:`serve` runs it.

How the parts are assembled (the seam each part codes against):

1. The app starts with one middleware, :func:`front_middleware`. It answers
   ``/healthz``, applies the trusted proxy rules (``X-Forwarded-For`` and
   ``X-Forwarded-Proto`` are read only from a peer in ``trusted_proxies``),
   refuses a ``Host`` that is neither the public host nor
   ``<endpoint id>.<crew_domain>`` (421), and marks the request with
   :data:`HOST_KIND_KEY` (``public`` or ``crew``) and, on a Crew host,
   :data:`CREW_ENDPOINT_KEY`.
2. ``relay.install(app, ctx)`` runs next. A middleware it appends to
   ``app.middlewares`` runs after the front checks and BEFORE sign-in, so the
   relay answers every Crew-host request itself and those requests never meet
   the portal's cookies, CSRF rules or headers.
3. This module then appends :func:`public_host_only` (a Crew-host request the
   relay left unanswered is a 404, so nothing below is ever served on a Crew's
   host), :func:`~api_common.api_errors`, :func:`~setup.setup_middleware` (a
   server with no admin answers only its setup) and
   :func:`~web_auth.auth_middleware`, and the sign-in routes, the API and the
   client connect pages (:mod:`.connect_page`) register.
4. ``sandboxes.install`` and ``portal.install`` run last; a middleware either
   appends runs inside sign-in, with the member already on the request.

Every ``install`` is ``install(app, ctx) -> None`` and may append middlewares,
add routes, set ``ctx.hub`` or ``ctx.orchestrator``, and hang startup or cleanup
work on the app. The middleware list is frozen when the app starts.

Response headers for the public host come from one place,
:func:`content_security_policy` (and :func:`frame_ancestors` for which pages may
frame the portal), set on every response unless a handler already chose its own.
Crew-host responses are the relay's and carry the Crew's own headers.

The access log names the method, the path without its query, the status and the
time: a query can hold an authorization code or a one-time ticket.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import ipaddress
import logging
import os
import ssl
import time
from typing import AsyncIterator, Callable, Optional

from aiohttp import web
from aiohttp.abc import AbstractAccessLogger

from kiro_crew.private_crews import api, settings, setup, web_auth
from kiro_crew.private_crews.api_common import Handler
from kiro_crew.private_crews.cluster import FORWARDED_KEY, Cluster, internal_request
from kiro_crew.private_crews.config import ServerConfig
from kiro_crew.private_crews.context import CONTEXT_KEY, ServerContext, context_of
from kiro_crew.private_crews.oidc import HttpFetcher
from kiro_crew.private_crews.store import SERVING_BUSY_SECONDS, Store
from kiro_crew.private_crews.tokens import Signer
from kiro_crew.relay_client.access_token import KEY_SET_PATH
from kiro_crew.relay_client.protocol import ENDPOINT_ID_RE

logger = logging.getLogger(__name__)

#: Request key: ``public`` for the portal's own host, ``crew`` for a Crew's.
HOST_KIND_KEY = "private_crews_host_kind"
#: Request key: the endpoint id of a Crew-host request.
CREW_ENDPOINT_KEY = "private_crews_crew_endpoint"
HOST_PUBLIC = "public"
HOST_CREW = "crew"
HEALTH_PATH = "/healthz"
#: The largest body any part reads whole; the relay streams what it forwards.
MAX_REQUEST_BYTES = 1024 * 1024
PRUNE_INTERVAL_SECONDS = 300
#: The leader lease one replica of a cluster holds while it prunes.
PRUNE_LEADER = "store-prune"
SHUTDOWN_TIMEOUT_SECONDS = 10
HSTS_MAX_AGE_SECONDS = 365 * 86400
#: Connections the kernel queues before the server accepts them. aiohttp's 128
#: overflows when every Crew redials at once after a restart, and a Crew whose
#: dial is dropped waits out its backoff before it tries again.
LISTEN_BACKLOG = 4096
#: The collector's generation thresholds while serving (see ``tune_gc``).
GC_THRESHOLDS = (10_000, 10, 100)


# -- hosts and proxies ----------------------------------------------------------------


def _hostname(host: str) -> str:
    """The name in a ``Host`` header, lower-cased, without its port or a final dot."""
    host = host.strip().lower()
    if host.startswith("["):
        return host[: host.find("]") + 1] if "]" in host else ""
    return host.rpartition(":")[0].rstrip(".") if ":" in host else host.rstrip(".")


def classify_host(config: ServerConfig, host: str) -> tuple[Optional[str], str]:
    """``(HOST_PUBLIC, "")``, ``(HOST_CREW, endpoint_id)`` or ``(None, "")`` for ``host``."""
    name = _hostname(host)
    if name and name == config.public_host.lower():
        return HOST_PUBLIC, ""
    suffix = "." + config.crew_domain
    if name.endswith(suffix):
        label = name[: -len(suffix)]
        if ENDPOINT_ID_RE.match(label):
            return HOST_CREW, label
    return None, ""


def _networks(config: ServerConfig) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    return [ipaddress.ip_network(entry, strict=False) for entry in config.trusted_proxies]


def _is_trusted(
    address: str, networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network]
) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in net for net in networks)


def forwarded_client(
    peer: str,
    forwarded_for: list[str],
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network],
) -> str:
    """The client address behind a trusted proxy chain; ``peer`` when not trusted.

    ``X-Forwarded-For`` is read right to left: each trusted proxy appends the
    address it saw, so the first address from the right that is not a trusted
    proxy is the client. Anything left of it was written by the client itself.
    """
    if not _is_trusted(peer, networks):
        return peer
    hops = [h.strip() for value in forwarded_for for h in value.split(",") if h.strip()]
    client = peer
    for hop in reversed(hops):
        try:
            ipaddress.ip_address(hop)
        except ValueError:
            break
        client = hop
        if not _is_trusted(hop, networks):
            break
    return client


# -- headers ---------------------------------------------------------------------------


def frame_ancestors(config: ServerConfig) -> str:
    """Which pages may frame the portal: the CSP ``frame-ancestors`` source list.

    ``'self'`` plus each exact console origin in ``embedding.allowed_origins``;
    never a wildcard.
    """
    return " ".join(("'self'", *config.embedding.allowed_origins))


def content_security_policy(config: ServerConfig) -> str:
    images = "'self' data:"
    if config.branding.logo_origin:
        images += f" {config.branding.logo_origin}"
    return (
        f"default-src 'self'; img-src {images}; object-src 'none'; base-uri 'self'; "
        f"frame-ancestors {frame_ancestors(config)}"
    )


async def _security_headers(request: web.Request, response: web.StreamResponse) -> None:
    if request.get(HOST_KIND_KEY) == HOST_CREW:
        return
    config = context_of(request.app).config
    headers = response.headers
    headers.setdefault("Content-Security-Policy", content_security_policy(config))
    headers.setdefault("X-Content-Type-Options", "nosniff")
    headers.setdefault("Referrer-Policy", "same-origin")
    headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    if config.public_url.startswith("https://"):
        headers.setdefault("Strict-Transport-Security", f"max-age={HSTS_MAX_AGE_SECONDS}")


# -- middlewares -----------------------------------------------------------------------


@web.middleware
async def front_middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
    if request.path == HEALTH_PATH and request.method in ("GET", "HEAD"):
        return web.Response(text="ok", headers={"Cache-Control": "no-store"})
    ctx = context_of(request.app)
    # Another replica's call, or a viewer's request it handed over (cluster.py).
    answered, request = await internal_request(request, ctx)
    if answered is not None:
        return answered
    config = ctx.config
    kind, endpoint = classify_host(config, request.host)
    if kind is None:
        return web.Response(status=421, text="Unknown host.")
    request[HOST_KIND_KEY] = kind
    if endpoint:
        request[CREW_ENDPOINT_KEY] = endpoint
    networks = _networks(config)
    peer = request.remote or ""
    if request.get(FORWARDED_KEY):
        pass  # the replica that handed it over already resolved the person's address
    elif networks and _is_trusted(peer, networks):
        client = forwarded_client(peer, request.headers.getall("X-Forwarded-For", []), networks)
        proto = request.headers.get("X-Forwarded-Proto", "").rpartition(",")[2].strip().lower()
        if proto in ("http", "https"):
            request = request.clone(remote=client, scheme=proto)
        else:
            request = request.clone(remote=client)
    return await handler(request)


@web.middleware
async def public_host_only(request: web.Request, handler: Handler) -> web.StreamResponse:
    """A Crew-host request the relay did not answer goes no further: 404."""
    if request.get(HOST_KIND_KEY) != HOST_PUBLIC:
        return web.Response(status=404, text="Not found.")
    return await handler(request)


# -- the app ---------------------------------------------------------------------------


def build_context(config: ServerConfig, *, clock: Callable[[], float] = time.time) -> ServerContext:
    """Open the records and the signing key the config names.

    ``config`` is what ``server.json`` says; the context runs with it merged with
    the settings saved in the portal (:mod:`.settings`), which raises
    :class:`~kiro_crew.private_crews.config.ConfigError` when the two do not
    agree.
    """
    store = Store.for_config(config, clock=clock, busy_timeout=SERVING_BUSY_SECONDS)
    try:
        if config.cluster.enabled:
            ctx = _cluster_context(config, store, clock)
        else:
            signer = Signer.load_or_create(
                config.home, config.public_url, config.region, clock=clock
            )
            ctx = ServerContext(config=config, store=store, signer=signer, clock=clock)
        ctx.config = settings.build(ctx, config)
    except BaseException:
        store.close()
        raise
    return ctx


def _cluster_context(
    config: ServerConfig, store: Store, clock: Callable[[], float]
) -> ServerContext:
    """A replica's context: the shared signing key, and this replica's :class:`Cluster`.

    Every replica must seal and open secrets with the same key, so a cluster
    refuses to start unless the key comes from the environment rather than a
    file each replica would create for itself.
    """
    from kiro_crew.private_crews.config import ConfigError
    from kiro_crew.private_crews.config_cluster import resolved
    from kiro_crew.private_crews.secret_box import KEY_ENV, SecretBox

    if not os.environ.get(KEY_ENV, "").strip():
        raise ConfigError(f"a cluster needs {KEY_ENV}: every replica must share one secret key")
    _database_url, secret, replica_url = resolved(config.cluster)
    box = SecretBox.for_home(config.home)
    signer = Signer.load_or_create_shared(store, box, config.public_url, config.region, clock=clock)
    ctx = ServerContext(config=config, store=store, signer=signer, clock=clock)
    ctx.cluster = Cluster(ctx, replica_url=replica_url, secret=secret)
    return ctx


async def _key_set(request: web.Request) -> web.Response:
    return web.json_response(
        context_of(request.app).signer.key_set(),
        headers={"Cache-Control": "public, max-age=300"},
    )


def _has_route(app: web.Application, path: str) -> bool:
    return any(r.canonical == path for r in app.router.resources())


async def _prune_forever(ctx: ServerContext, interval: float) -> None:
    while True:
        try:
            # One batch per call, so a large backlog never holds the event loop.
            while await _may_prune(ctx) and await ctx.store.call(ctx.store.prune):
                await asyncio.sleep(0)
        except Exception:  # noqa: BLE001 - upkeep must outlive one failed pass
            logger.exception("private crews: pruning expired records failed")
        await asyncio.sleep(interval)


async def _may_prune(ctx: ServerContext) -> bool:
    """On a cluster, one replica prunes at a time: the holder of :data:`PRUNE_LEADER`."""
    if ctx.cluster is None:
        return True
    store = ctx.store
    return bool(
        await store.call(
            store.hold_leader, PRUNE_LEADER, ctx.cluster.replica_id, PRUNE_INTERVAL_SECONDS * 2
        )
    )


def _cluster_lifecycle(ctx: ServerContext) -> Callable[[web.Application], AsyncIterator[None]]:
    async def lifecycle(_app: web.Application) -> AsyncIterator[None]:
        cluster = ctx.cluster
        assert cluster is not None
        await cluster.start()
        yield
        await cluster.stop()

    return lifecycle


def _upkeep(
    ctx: ServerContext, interval: float
) -> Callable[[web.Application], AsyncIterator[None]]:
    async def upkeep(_app: web.Application) -> AsyncIterator[None]:
        ctx.store.start_checkpointer()
        task = asyncio.create_task(_prune_forever(ctx, interval), name="private-crews-prune")
        yield
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        ctx.store.stop_checkpointer()

    return upkeep


def build_app(
    ctx: ServerContext,
    *,
    fetcher: Optional[HttpFetcher] = None,
    prune_interval: float = PRUNE_INTERVAL_SECONDS,
) -> web.Application:
    """The whole server for ``ctx``; see the module docstring for the order of parts."""
    from kiro_crew.private_crews import connect_page, portal, relay, sandboxes

    app = web.Application(client_max_size=MAX_REQUEST_BYTES, middlewares=[front_middleware])
    app[CONTEXT_KEY] = ctx
    if ctx.cluster is not None:
        # First, so this replica is a member before any part starts, and leaves last.
        app.cleanup_ctx.append(_cluster_lifecycle(ctx))
    relay.install(app, ctx)
    app.middlewares.append(public_host_only)
    app.middlewares.append(api.api_errors)
    app.middlewares.append(setup.setup_middleware)
    app.middlewares.append(web_auth.auth_middleware)
    setup.install(app, ctx)
    web_auth.install(app, ctx, fetcher)
    api.install(app, ctx)
    connect_page.install(app, ctx)
    if not _has_route(app, KEY_SET_PATH):
        app.router.add_get(KEY_SET_PATH, _key_set)
    sandboxes.install(app, ctx)
    settings.install(app, ctx)
    portal.install(app, ctx)
    app.on_response_prepare.append(_security_headers)
    app.cleanup_ctx.append(_upkeep(ctx, prune_interval))
    return app


class AccessLogger(AbstractAccessLogger):
    """One line per request with the path only: a query may carry a code or a ticket."""

    def log(self, request: web.BaseRequest, response: web.StreamResponse, time: float) -> None:
        self.logger.info(
            '%s "%s %s" %s %.3fs',
            request.remote or "-",
            request.method,
            request.path,
            response.status,
            time,
        )


def tls_context(config: ServerConfig) -> Optional[ssl.SSLContext]:
    if not config.tls_cert:
        return None
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(config.tls_cert, config.tls_key)
    return context


def tune_gc() -> None:
    """Keep the collector's pauses off the relay: fewer, cheaper full collections.

    With thousands of connections held, a full collection walks every object they
    own and holds the event loop for as long (most of a second at 3000 Crews),
    stalling every relayed stream at once. Freezing what exists at start takes the
    imported modules out of every later walk, and a larger first-generation
    threshold lets a request's short-lived objects die young instead of being
    promoted into the generation a full collection walks.
    """
    gc.collect()
    gc.freeze()
    gc.set_threshold(*GC_THRESHOLDS)


def serve(config: ServerConfig) -> None:
    """Run the server until interrupted; a signal stops it gracefully."""
    ctx = build_context(config)
    app = build_app(ctx)
    tune_gc()
    setup.announce(ctx)
    tls = tls_context(config)
    scheme = "https" if tls else "http"
    logger.info(
        "private crews: listening on %s://%s:%s for %s",
        scheme,
        config.listen_host,
        config.listen_port,
        config.public_url,
    )
    try:
        web.run_app(
            app,
            host=config.listen_host,
            port=config.listen_port,
            ssl_context=tls,
            shutdown_timeout=SHUTDOWN_TIMEOUT_SECONDS,
            backlog=LISTEN_BACKLOG,
            access_log_class=AccessLogger,
            print=None,
        )
    finally:
        ctx.store.close()
