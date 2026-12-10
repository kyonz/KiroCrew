"""Replicas of one server, sharing a database, behind one load balancer.

A single-node server keeps its Crews' host connections, its reconciler and its
short-lived sign-in state in one process. A cluster runs any number of identical,
stateless replicas instead (``cluster`` in ``server.json``,
:mod:`~kiro_crew.private_crews.config_cluster`), so a deployment scales out by
adding replicas and survives losing one. What a replica cannot keep to itself
goes through the shared database (:mod:`~kiro_crew.private_crews.store_cluster`)
or one replica asks another directly:

* **Membership.** Every replica records itself in ``replicas`` with the URL the
  others reach it at, every :data:`HEARTBEAT_SECONDS`; one silent for
  :data:`~kiro_crew.private_crews.store_cluster.REPLICA_TTL_SECONDS` is gone, and
  so are the host routes it held.
* **Host routes.** A Crew's host connection lands on whichever replica the load
  balancer picked. That replica records the route; a viewer's request that lands
  elsewhere is handed to it whole (:meth:`Cluster.forward`, HTTP and WebSocket),
  and the replica holding the connection checks it exactly as if it had arrived
  there first. Each replica keeps every live route in memory, refreshed each
  heartbeat (:attr:`Cluster.routes`), for the answers that are read per Crew
  (``connected`` in a list); a request reads the route from the database.
* **Calls between replicas.** ``POST /_cluster/v1/<operation>`` with a JSON body,
  signed with the shared ``cluster.secret`` (:meth:`Cluster.sign`); a call that
  is not signed by a replica, or is older than :data:`SIGNATURE_MAX_AGE_SECONDS`,
  is refused. Parts register their operations (:meth:`Cluster.register`): the
  relay hub closes, drains and re-checks the connections it holds; the
  reconciler's leader runs a Crew's start, stop, restart and delete; every
  replica reloads its settings and wakes a runner's long poll.
* **One reconciler.** Every replica runs the reconcile loop, and only the holder
  of the ``sandbox-reconciler`` leader lease passes; its holder name is its
  replica id, so a lifecycle call finds the leader's URL
  (:meth:`Cluster.leader_url`).
* **Settings.** A save on one replica bumps the ``settings`` signal and tells
  every other replica to reload; one that missed the call sees the signal at its
  next heartbeat.

A forwarded viewer request carries the original client address and scheme in
signed headers, so the replica that serves it applies its usual rules (rate
limits, the cookie's ``Secure`` name) to the person, not to the replica that
handed it over.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import secrets
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Optional

import aiohttp
from aiohttp import WSMsgType, web

from kiro_crew.private_crews.store_cluster import HostRoute

if TYPE_CHECKING:
    from kiro_crew.private_crews.context import ServerContext

logger = logging.getLogger(__name__)

#: Every internal path starts here; the front middleware hands them to :meth:`Cluster.handle`.
INTERNAL_PREFIX = "/_cluster/v1/"
AUTH_HEADER = "X-PCS-Cluster-Auth"
CLIENT_HEADER = "X-PCS-Cluster-Client"
SCHEME_HEADER = "X-PCS-Cluster-Scheme"
#: Request key set on a viewer request another replica handed over.
FORWARDED_KEY = "private_crews_cluster_forwarded"
#: How often a replica says it is alive and re-reads the routes and signals.
HEARTBEAT_SECONDS = 5.0
#: A signed call older (or further in the future) than this is refused.
SIGNATURE_MAX_AGE_SECONDS = 60.0
#: How long one call between replicas may take, unless the operation says more.
CALL_TIMEOUT_SECONDS = 15.0
#: Connecting to a peer replica.
CONNECT_TIMEOUT_SECONDS = 5.0
#: The largest JSON body one internal call carries.
MAX_CALL_BYTES = 256 * 1024
SETTINGS_SIGNAL = "settings"

#: Request headers that describe one hop, never handed to the replica.
_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        AUTH_HEADER.lower(),
        CLIENT_HEADER.lower(),
        SCHEME_HEADER.lower(),
    }
)
_WS_HANDSHAKE_HEADERS = frozenset(
    {
        "sec-websocket-key",
        "sec-websocket-version",
        "sec-websocket-extensions",
        "sec-websocket-protocol",
        "sec-websocket-accept",
    }
)
_RESPONSE_DROPPED = frozenset(
    {"connection", "keep-alive", "transfer-encoding", "content-length", "upgrade"}
)

Handler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


class ClusterCallFailed(Exception):
    """A call to another replica did not reach it or was not answered."""


@dataclass(frozen=True)
class Verified:
    """A request another replica signed."""

    replica_id: str
    client: str
    scheme: str


def new_replica_id() -> str:
    return "r-" + secrets.token_hex(8)


def _body_digest(body: Optional[bytes]) -> str:
    return "-" if body is None else hashlib.sha256(body).hexdigest()


class Cluster:
    """This replica's place in the cluster; ``ctx.cluster`` on a clustered server."""

    def __init__(
        self,
        ctx: "ServerContext",
        *,
        replica_url: str,
        secret: str,
        replica_id: Optional[str] = None,
        heartbeat_seconds: float = HEARTBEAT_SECONDS,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self.ctx = ctx
        self.replica_id = replica_id or new_replica_id()
        self.url = replica_url.rstrip("/")
        self._key = secret.encode("utf-8")
        self.heartbeat_seconds = heartbeat_seconds
        self._wall = wall
        self.started_at = ctx.clock()
        #: Every live route held by ANOTHER replica, by endpoint id, as of the last heartbeat.
        self.routes: dict[str, HostRoute] = {}
        #: Restart holds open anywhere, by endpoint id, as of the last heartbeat.
        self.holds: dict[str, float] = {}
        self._handlers: dict[str, Handler] = {}
        self._session: Optional[aiohttp.ClientSession] = None
        self._task: Optional[asyncio.Task[None]] = None
        self._background: set[asyncio.Task[Any]] = set()
        self._settings_version = -1
        #: Called each heartbeat after the routes are read (the hub's upkeep).
        self.heartbeat_listeners: list[Callable[[], Awaitable[None]]] = []
        #: Called when another replica saved settings: reload them.
        self.reload_settings: Optional[Callable[[], Awaitable[None]]] = None

    def __repr__(self) -> str:
        return f"Cluster(replica={self.replica_id!r}, url={self.url!r})"

    # -- signing -------------------------------------------------------------------------
    def sign(
        self,
        method: str,
        host: str,
        path_qs: str,
        *,
        body: Optional[bytes] = None,
        client: str = "",
        scheme: str = "",
    ) -> str:
        stamp = str(int(self._wall()))
        return f"v1.{self.replica_id}.{stamp}." + self._mac(
            self.replica_id, stamp, method, host, path_qs, _body_digest(body), client, scheme
        )

    def _mac(self, *parts: str) -> str:
        message = "\n".join(("v1", *parts)).encode("utf-8")
        return hmac.new(self._key, message, hashlib.sha256).hexdigest()

    def verify(self, request: web.BaseRequest, body: Optional[bytes] = None) -> Optional[Verified]:
        """The replica that signed ``request``; ``None`` when no replica did."""
        value = request.headers.get(AUTH_HEADER, "")
        parts = value.split(".")
        if len(parts) != 4 or parts[0] != "v1" or not parts[2].isdigit():
            return None
        _, replica_id, stamp, mac = parts
        if abs(self._wall() - int(stamp)) > SIGNATURE_MAX_AGE_SECONDS:
            return None
        client = request.headers.get(CLIENT_HEADER, "")
        scheme = request.headers.get(SCHEME_HEADER, "")
        expected = self._mac(
            replica_id,
            stamp,
            request.method,
            request.host,
            request.raw_path,
            _body_digest(body),
            client,
            scheme,
        )
        if not hmac.compare_digest(expected, mac):
            return None
        return Verified(replica_id, client, scheme if scheme in ("http", "https") else "")

    # -- lifecycle -----------------------------------------------------------------------
    async def start(self) -> None:
        self._session = aiohttp.ClientSession(
            auto_decompress=False,
            timeout=aiohttp.ClientTimeout(total=None, sock_connect=CONNECT_TIMEOUT_SECONDS),
        )
        await self.beat()
        self._task = asyncio.get_running_loop().create_task(self._run(), name="cluster-heartbeat")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for pending in list(self._background):
            pending.cancel()
        await asyncio.gather(*self._background, return_exceptions=True)
        store = self.ctx.store
        with contextlib.suppress(Exception):
            await store.call(store.replica_gone, self.replica_id)
        session, self._session = self._session, None
        if session is not None:
            await session.close()

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(self.heartbeat_seconds)
            try:
                await self.beat()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the next beat tries again
                logger.exception("cluster: a heartbeat failed")

    async def beat(self) -> None:
        """Say this replica is alive; re-read the routes, the holds and the signals."""
        store = self.ctx.store
        await store.call(store.replica_alive, self.replica_id, self.url, self.started_at)
        routes = await store.call(store.live_routes)
        self.routes = {r.endpoint_id: r for r in routes if r.replica_id != self.replica_id}
        self.holds = await store.call(store.open_restart_holds)
        version = await store.call(store.signal, SETTINGS_SIGNAL)
        if self._settings_version < 0:
            self._settings_version = version
        elif version != self._settings_version:
            self._settings_version = version
            await self._reload()
        for listener in list(self.heartbeat_listeners):
            try:
                await listener()
            except Exception:  # noqa: BLE001 - one part's upkeep never stops the beat
                logger.exception("cluster: heartbeat upkeep failed")

    # -- leadership ----------------------------------------------------------------------
    async def leader_url(self, lease: str) -> Optional[str]:
        """The URL of the replica holding ``lease``; ``None`` when it is this one or nobody."""
        store = self.ctx.store
        holder = await store.call(store.leader_holder, lease)
        if not holder or holder == self.replica_id:
            return None
        replica = await store.call(store.replica, holder)
        return replica.url if replica is not None else None

    # -- settings ------------------------------------------------------------------------
    async def settings_saved(self) -> None:
        """This replica saved settings: every other replica reloads them."""
        store = self.ctx.store
        self._settings_version = await store.call(store.bump_signal, SETTINGS_SIGNAL)
        self.spawn(self.broadcast("settings.reload", {}))

    async def _reload(self) -> None:
        if self.reload_settings is not None:
            await self.reload_settings()

    # -- calls between replicas ----------------------------------------------------------
    def register(self, operation: str, handler: Handler) -> None:
        self._handlers[operation] = handler

    async def call(
        self,
        url: str,
        operation: str,
        payload: dict[str, Any],
        *,
        timeout: float = CALL_TIMEOUT_SECONDS,
    ) -> dict[str, Any]:
        """Run ``operation`` on the replica at ``url``; its answer, or :class:`ClusterCallFailed`."""
        session = self._session
        if session is None:
            raise ClusterCallFailed("the cluster is not started")
        body = json.dumps(payload, sort_keys=True).encode("utf-8")
        path = INTERNAL_PREFIX + operation
        host = self.ctx.config.public_host
        headers = {
            "Host": host,
            "Content-Type": "application/json",
            AUTH_HEADER: self.sign("POST", host, path, body=body),
        }
        try:
            async with session.post(
                url + path,
                data=body,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=timeout, sock_connect=CONNECT_TIMEOUT_SECONDS),
                allow_redirects=False,
            ) as response:
                text = await response.content.read(MAX_CALL_BYTES + 1)
                if response.status != 200 or len(text) > MAX_CALL_BYTES:
                    raise ClusterCallFailed(f"{operation} answered {response.status}")
                answer = json.loads(text)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            raise ClusterCallFailed(f"{operation}: {type(exc).__name__}") from None
        if not isinstance(answer, dict):
            raise ClusterCallFailed(f"{operation} answered no object")
        return answer

    async def broadcast(self, operation: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
        """Run ``operation`` on every other live replica; the answers that came back."""
        store = self.ctx.store
        peers = [r for r in await store.call(store.live_replicas) if r.id != self.replica_id]
        results = await asyncio.gather(
            *(self.call(r.url, operation, payload) for r in peers), return_exceptions=True
        )
        answers: list[dict[str, Any]] = []
        for peer, result in zip(peers, results):
            if isinstance(result, BaseException):
                logger.warning("cluster: %s on %s failed: %s", operation, peer.id, result)
            else:
                answers.append(result)
        return answers

    def spawn(self, work: Awaitable[Any]) -> None:
        """Run ``work`` in the background, kept until it ends; a failure is logged."""

        async def run() -> None:
            try:
                await work
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - background calls are best effort
                logger.exception("cluster: background call failed")

        task = asyncio.get_running_loop().create_task(run())
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        """``POST /_cluster/v1/<operation>``: a signed call from another replica."""
        if request.method != "POST":
            return web.json_response({"error": "method"}, status=405)
        body = await request.content.read(MAX_CALL_BYTES + 1)
        if len(body) > MAX_CALL_BYTES:
            return web.json_response({"error": "too_large"}, status=413)
        if self.verify(request, body) is None:
            return web.json_response({"error": "unsigned"}, status=403)
        handler = self._handlers.get(request.path[len(INTERNAL_PREFIX) :])
        if handler is None:
            return web.json_response({"error": "unknown_operation"}, status=404)
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            return web.json_response({"error": "invalid_json"}, status=400)
        if not isinstance(payload, dict):
            return web.json_response({"error": "invalid_json"}, status=400)
        return web.json_response(await handler(payload))

    # -- forwarding a viewer's request ---------------------------------------------------
    async def forward(self, request: web.Request, url: str) -> web.StreamResponse:
        """Hand ``request`` to the replica at ``url`` and relay its answer back."""
        session = self._session
        if session is None:
            return web.json_response(
                {"error": "crew_not_connected", "code": "crew_not_connected"}, status=502
            )
        headers = [
            (k, v)
            for k, v in request.headers.items()
            if k.lower() not in _HOP_HEADERS and k.lower() != "host"
        ]
        client = request.remote or ""
        auth = self.sign(
            request.method, request.host, request.raw_path, client=client, scheme=request.scheme
        )
        headers += [
            ("Host", request.host),
            (AUTH_HEADER, auth),
            (CLIENT_HEADER, client),
            (SCHEME_HEADER, request.scheme),
        ]
        if web.WebSocketResponse().can_prepare(request).ok:
            return await self._forward_ws(request, url, headers)
        target = url + request.raw_path
        body = request.content if request.body_exists else None
        try:
            async with session.request(
                request.method,
                target,
                headers=[(k, v) for k, v in headers if k.lower() != "content-length"]
                + (
                    [("Content-Length", request.headers["Content-Length"])]
                    if "Content-Length" in request.headers
                    else []
                ),
                data=body,
                allow_redirects=False,
                skip_auto_headers=("User-Agent", "Accept-Encoding", "Content-Type"),
            ) as answer:
                response = web.StreamResponse(status=answer.status, reason=answer.reason)
                for name, value in answer.headers.items():
                    if name.lower() not in _RESPONSE_DROPPED:
                        response.headers.add(name, value)
                await response.prepare(request)
                async for piece in answer.content.iter_any():
                    await response.write(piece)
                await response.write_eof()
                return response
        except (aiohttp.ClientError, asyncio.TimeoutError):
            logger.warning("cluster: handing a viewer request to %s failed", url)
            return web.json_response(
                {
                    "error": "The Crew could not answer this request.",
                    "code": "crew_error",
                },
                status=502,
            )

    async def _forward_ws(
        self, request: web.Request, url: str, headers: list[tuple[str, str]]
    ) -> web.StreamResponse:
        session = self._session
        assert session is not None
        asked = request.headers.get("Sec-WebSocket-Protocol", "")
        protocols = tuple(p.strip() for p in asked.split(",") if p.strip())
        upstream_headers = [(k, v) for k, v in headers if k.lower() not in _WS_HANDSHAKE_HEADERS]
        try:
            upstream = await session.ws_connect(
                "ws" + url[len("http") :] + request.raw_path,
                headers=upstream_headers,
                protocols=protocols,
                autoping=True,
                max_msg_size=0,
            )
        except aiohttp.WSServerHandshakeError as exc:
            return web.json_response(
                {"error": "The Crew refused the connection.", "code": "crew_error"},
                status=exc.status if 400 <= exc.status < 600 else 502,
            )
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return web.json_response(
                {"error": "The Crew could not answer this request.", "code": "crew_error"},
                status=502,
            )
        ws = web.WebSocketResponse(
            protocols=(upstream.protocol,) if upstream.protocol else (), max_msg_size=0
        )
        try:
            await ws.prepare(request)
            up = asyncio.create_task(_pump(ws, upstream))
            down = asyncio.create_task(_pump(upstream, ws))
            try:
                await asyncio.wait({up, down}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in (up, down):
                    task.cancel()
                await asyncio.gather(up, down, return_exceptions=True)
        finally:
            if not upstream.closed:
                await upstream.close(code=ws.close_code or 1000)
            if not ws.closed:
                await ws.close(
                    code=upstream.close_code or 1001,
                )
        return ws


async def _pump(source: Any, sink: Any) -> None:
    async for msg in source:
        if msg.type == WSMsgType.TEXT:
            await sink.send_str(msg.data)
        elif msg.type == WSMsgType.BINARY:
            await sink.send_bytes(msg.data)
        else:
            break
    code = source.close_code or 1000
    if not sink.closed:
        await sink.close(code=code, message=b"")


# -- the front door ----------------------------------------------------------------------


def cluster_of(ctx: "ServerContext") -> Optional[Cluster]:
    found = getattr(ctx, "cluster", None)
    return found if isinstance(found, Cluster) else None


async def internal_request(
    request: web.Request, ctx: "ServerContext"
) -> tuple[Optional[web.StreamResponse], web.Request]:
    """What the front middleware does with a request another replica may have sent.

    ``(response, request)``: an internal call is answered here; a forwarded
    viewer request comes back marked :data:`FORWARDED_KEY` with the person's
    address and scheme; anything else comes back unchanged. A request that
    claims to come from a replica and is not signed by one is refused.
    """
    cluster = cluster_of(ctx)
    is_internal = request.path.startswith(INTERNAL_PREFIX)
    if cluster is None:
        if is_internal:
            return web.Response(status=404, text="Not found."), request
        return None, request
    if is_internal:
        return await cluster.handle(request), request
    if AUTH_HEADER not in request.headers:
        return None, request
    verified = cluster.verify(request)
    if verified is None:
        return web.json_response({"error": "unsigned"}, status=403), request
    changes: dict[str, Any] = {}
    if verified.client:
        changes["remote"] = verified.client
    if verified.scheme:
        changes["scheme"] = verified.scheme
    forwarded = request.clone(**changes) if changes else request
    forwarded[FORWARDED_KEY] = verified.replica_id
    return None, forwarded
