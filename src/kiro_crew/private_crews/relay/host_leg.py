"""The host leg: ``GET /_relay/host``, the WebSocket each hosted Crew holds open.

A Crew's relay client (``kiro_crew.relay_client``) dials here with the host token
its lease answer carried. A token that fails any check (signature, type, audience,
issuer, times, a running Crew whose endpoint is the token's ``ep``, its lease held
by the token's ``inst``) gets a plain 401 and no upgrade, so nobody unauthenticated
ever holds a socket. After ``hello`` the relay answers ``ready`` with the features
both sides speak, and the connection becomes its endpoint's in the hub; a newer one
for the same endpoint replaces it.

From then on the connection multiplexes the viewer leg's streams by id: the relay
sends ``request``/``request-chunk``/``request-end``/``request-cancel`` and
``ws-upgrade``/``ws-frame``/``ws-close``; the Crew answers with ``response``,
``response-chunk``, ``response-end``, ``error``, ``ws-frame`` and ``ws-close``. Both
sides ping every 25 seconds, and a connection silent for 60 is closed. A ``token``
frame must carry a valid host token for the same endpoint and instance, newer than
the current one, or the connection closes with 4401; when the newest token runs
out with no newer one it closes with 4403.

Every stream remembers the member it relays for (:meth:`HostConnection.end_viewer`),
so when that member's access ends (a share removed, the member disabled, a password
reset or changed) the hub ends their open WebSockets and requests at once rather
than when they next reconnect.

Agreed features: ``flow-credit`` (the relay grants response credit as the viewer
reads), ``ws-flow`` (it pauses a Crew's WebSocket for a slow viewer) and
``request-credit`` (it sends a request body only as far as the Crew granted).
``move-done`` is never agreed: this relay never asks a Crew to move.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional, Union

from aiohttp import WSMsgType, web

from kiro_crew.private_crews.context import ServerContext, context_of
from kiro_crew.private_crews.lease_service import host_token_subject
from kiro_crew.private_crews.relay.restarts import (
    CLOSE_CREW_RESTARTING,
    CLOSE_CREW_RESTARTING_REASON,
)
from kiro_crew.private_crews.relay.streams import (
    Budget,
    HttpRelayStream,
    StreamFailed,
    StreamProtocolError,
    WsClose,
    WsRelayStream,
)
from kiro_crew.private_crews.store import DESIRED_RUNNING, Crew, Store
from kiro_crew.private_crews.tokens import HostClaims, TokenRefused
from kiro_crew.relay_client.protocol import (
    CLOSE_DRAIN,
    CLOSE_HANDSHAKE_SECONDS,
    CLOSE_NO_HELLO,
    CLOSE_REMOTE_CONTROL_OFF,
    CLOSE_REPLACED,
    CLOSE_TOKEN_EXPIRED,
    CLOSE_TOKEN_REFUSED,
    CLOSE_TRY_AGAIN_LATER,
    ERR_CREW_UNREACHABLE,
    ERR_INVALID_MESSAGE,
    ERR_MESSAGE_TOO_LARGE,
    ERR_UNSUPPORTED_FRAME,
    FEATURE_CREW_DRAIN,
    FEATURE_FLOW_CREDIT,
    FEATURE_REQUEST_CREDIT,
    FEATURE_WS_FLOW,
    MAX_CREDIT_BYTES,
    MAX_STREAMS_PER_CONNECTION,
    MAX_TEXT_FRAME_BYTES,
    MODE_HTTP,
    NONCE_MAX_CHARS,
    PING_INTERVAL_SECONDS,
    PROTOCOL_VERSION,
    SILENCE_REPLACE_SECONDS,
    FrameError,
    crew_drained_outcome,
    encode,
)

logger = logging.getLogger(__name__)

#: What a viewer's WebSocket closes with when their access to the Crew ends: a
#: policy violation, since the viewer may not hold it now.
WS_CLOSE_ACCESS_REVOKED = 1008
#: The failure a viewer's in-flight request ends with when their access ends.
ERR_ACCESS_REVOKED = "access_revoked"

HOST_PATH = "/_relay/host"
#: The relay's lowest protocol version today.
MIN_PROTOCOL_VERSION = 1
#: Features this relay agrees when the Crew offers them.
#: ``crew-drain`` is this server's extension (``relay.restarts``), not the contract's.
SUPPORTED_FEATURES = frozenset(
    {FEATURE_FLOW_CREDIT, FEATURE_WS_FLOW, FEATURE_REQUEST_CREDIT, FEATURE_CREW_DRAIN}
)
#: The close for a connection its own instance replaced: reconnect at once.
CLOSE_SAME_INSTANCE = CLOSE_DRAIN
#: A hello offers at most this many features, each at most this long.
HELLO_FEATURES_MAX = 16
HELLO_FEATURE_MAX_CHARS = 32
#: Frames read from the socket: one over the contract's limit is still read so
#: the relay can answer it with ``message_too_large`` instead of a library close.
SOCKET_MAX_MESSAGE_BYTES = MAX_TEXT_FRAME_BYTES * 4

__all__ = ["CLOSE_REPLACED", "CLOSE_SAME_INSTANCE", "HOST_PATH", "HostConnection", "handle_host"]


@dataclass(frozen=True)
class HostLegTimings:
    """Every duration of the host leg, defaulting to the contract's numbers."""

    hello: float = 10.0
    ping_interval: float = PING_INTERVAL_SECONDS
    silence: float = SILENCE_REPLACE_SECONDS
    #: How long a viewer waits for a response head once its body has gone.
    response_head: float = 53.0


def _bearer(request: web.Request) -> str:
    value = request.headers.get("Authorization", "")
    return value[len("Bearer ") :].strip() if value.startswith("Bearer ") else ""


def _admits(store: Store, claims: HostClaims, now: float) -> Optional[Crew]:
    """The Crew *claims* may hold the host connection for now, or ``None``."""
    crew = store.crew_by_endpoint(claims.endpoint_id)
    if crew is None or crew.desired != DESIRED_RUNNING or crew.kind != claims.kind:
        return None
    if claims.subject != host_token_subject(crew):
        return None
    owner = store.member(crew.owner_id)
    if owner is None or not owner.is_active:
        return None
    lease = store.lease(crew.id)
    if lease is None or lease.instance_id != claims.instance_id or lease.expires_at <= now:
        return None
    return crew


async def admitted_claims(ctx: ServerContext, token: str) -> Optional[tuple[HostClaims, Crew]]:
    """A host token's claims and Crew when it may hold its endpoint now, else ``None``."""
    if not token:
        return None
    try:
        claims = ctx.signer.verify_host_token(token)
    except TokenRefused as exc:
        logger.info("relay: host token refused (%s)", exc.code)
        return None
    crew = await ctx.store.call(_admits, ctx.store, claims, ctx.clock())
    if crew is None:
        logger.info("relay: host token for %s names no Crew it may host", claims.endpoint_id)
        return None
    return claims, crew


class _HelloRefused(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def check_hello(text: str) -> set[str]:
    """The features a ``hello`` offers that this relay agrees; raises :class:`_HelloRefused`."""
    try:
        frame = json.loads(text) if len(text) <= MAX_TEXT_FRAME_BYTES else None
    except (ValueError, RecursionError):
        frame = None
    if not isinstance(frame, dict) or frame.get("type") != "hello":
        raise _HelloRefused(ERR_INVALID_MESSAGE, "the first frame must be hello")
    version = frame.get("protocolVersion")
    if not isinstance(version, int) or isinstance(version, bool):
        raise _HelloRefused(ERR_INVALID_MESSAGE, "hello.protocolVersion must be an integer")
    if version < MIN_PROTOCOL_VERSION:
        raise _HelloRefused(
            "version_unsupported", f"the minimum protocol version is {MIN_PROTOCOL_VERSION}"
        )
    if frame.get("mode") != MODE_HTTP:
        raise _HelloRefused("mode_unsupported", "this relay serves the http mode only")
    features = frame.get("features")
    if (
        not isinstance(features, list)
        or len(features) > HELLO_FEATURES_MAX
        or not all(isinstance(f, str) and len(f) <= HELLO_FEATURE_MAX_CHARS for f in features)
    ):
        raise _HelloRefused(ERR_INVALID_MESSAGE, "hello.features must be a list of strings")
    return set(features) & SUPPORTED_FEATURES


def _error(code: str, message: str, sid: Optional[int] = None) -> dict[str, Any]:
    frame: dict[str, Any] = {"type": "error", "code": code, "message": message[:256]}
    if sid is not None:
        frame["id"] = sid
    return frame


def _stream_id(frame: dict[str, Any]) -> Optional[int]:
    sid = frame.get("id")
    return sid if isinstance(sid, int) and not isinstance(sid, bool) and sid >= 0 else None


Stream = Union[HttpRelayStream, WsRelayStream]


class HostConnection:
    """One Crew's host connection, once it is ready."""

    def __init__(
        self,
        ws: web.WebSocketResponse,
        *,
        ctx: ServerContext,
        crew: Crew,
        claims: HostClaims,
        features: set[str],
        timings: HostLegTimings,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ws = ws
        self.ctx = ctx
        self.crew_id = crew.id
        self.kind = crew.kind
        self.endpoint_id = claims.endpoint_id
        self.instance_id = claims.instance_id
        self.features = frozenset(features)
        self.timings = timings
        self._claims = claims
        self._monotonic = monotonic
        self._streams: dict[int, Stream] = {}
        #: The member each open stream relays for, so access that ends can end them.
        self._viewers: dict[int, str] = {}
        self._next_id = 0
        self._send_lock = asyncio.Lock()
        self._budget = Budget()
        self._last_heard = monotonic()
        #: Set once either side starts to close; no new stream is opened then.
        self.closing = False
        #: The close code that ended the connection, once it has ended.
        self.close_code: Optional[int] = None
        self.ended = asyncio.Event()

    def __repr__(self) -> str:
        return f"HostConnection(endpoint={self.endpoint_id!r}, instance={self.instance_id!r})"

    # -- what the viewer leg uses -----------------------------------------------------
    @property
    def stream_count(self) -> int:
        return len(self._streams)

    def people(self) -> int:
        return len({s.user for s in self._streams.values()})

    def can_open(self) -> bool:
        return not self.closing and len(self._streams) < MAX_STREAMS_PER_CONNECTION

    async def send(self, frame: dict[str, Any]) -> None:
        if self.ws.closed:
            raise ConnectionResetError("the host connection is closed")
        text = encode(frame)
        async with self._send_lock:
            if self.ws.closed:
                raise ConnectionResetError("the host connection is closed")
            await self.ws.send_str(text)

    def _take_id(self) -> int:
        if not self.can_open():
            raise StreamFailed("crew_busy", "the Crew has too many open streams")
        sid = self._next_id
        self._next_id += 1
        return sid

    def viewers(self) -> set[str]:
        """The members with a stream open on this connection now."""
        return set(self._viewers.values())

    async def end_viewer(self, member_id: str) -> int:
        """End every stream ``member_id`` has open here; how many ended.

        A WebSocket closes with 1008 and the Crew is told the viewer left; a request
        still being answered fails and is cancelled on the Crew.
        """
        ended = 0
        for sid, owner in list(self._viewers.items()):
            stream = self._streams.get(sid)
            if owner != member_id or stream is None:
                continue
            ended += 1
            if isinstance(stream, HttpRelayStream):
                stream.fail(StreamFailed(ERR_ACCESS_REVOKED, "the viewer's access ended"))
            else:
                await stream.revoke(WsClose(WS_CLOSE_ACCESS_REVOKED, "access revoked"))
        return ended

    async def open_http(self, head: dict[str, Any], member_id: str = "") -> HttpRelayStream:
        """Register a stream and send its ``request`` head (``id`` is filled in here)."""
        sid = self._take_id()
        stream = HttpRelayStream(
            sid,
            head["user"],
            send=self.send,
            on_done=self._stream_done,
            budget=self._budget,
            response_credit=FEATURE_FLOW_CREDIT in self.features,
            request_credit=FEATURE_REQUEST_CREDIT in self.features,
        )
        frame = {"type": "request", "id": sid, **head, "streaming": True}
        if stream.initial_credit is not None:
            frame["initialCredit"] = stream.initial_credit
        self._streams[sid] = stream
        self._viewers[sid] = member_id
        await self._open(sid, frame)
        return stream

    async def open_ws(self, head: dict[str, Any], member_id: str = "") -> WsRelayStream:
        sid = self._take_id()
        stream = WsRelayStream(
            sid,
            head["user"],
            send=self.send,
            on_done=self._stream_done,
            budget=self._budget,
            ws_flow=FEATURE_WS_FLOW in self.features,
        )
        self._streams[sid] = stream
        self._viewers[sid] = member_id
        await self._open(sid, {"type": "ws-upgrade", "id": sid, **head})
        return stream

    async def _open(self, sid: int, frame: dict[str, Any]) -> None:
        try:
            await self.send(frame)
        except ConnectionError:
            self._streams.pop(sid, None)
            self._viewers.pop(sid, None)
            raise StreamFailed(ERR_CREW_UNREACHABLE, "the Crew's host connection closed") from None

    def _stream_done(self, sid: int) -> None:
        self._streams.pop(sid, None)
        self._viewers.pop(sid, None)

    async def close(self, code: int, reason: str = "") -> None:
        self.closing = True
        if not self.ws.closed:
            await self.ws.close(code=code, message=reason.encode("utf-8")[:123])

    # -- serving ----------------------------------------------------------------------
    async def serve(self) -> None:
        """Read the Crew's frames until the connection ends; every stream ends with it."""
        pinger = asyncio.create_task(self._ping(), name=f"relay-ping-{self.endpoint_id}")
        try:
            await self._read_loop()
        finally:
            pinger.cancel()
            self.closing = True
            self.close_code = self.ws.close_code
            self._end_streams()
            self.ended.set()

    async def _read_loop(self) -> None:
        while True:
            silent_for = self._monotonic() - self._last_heard
            wait = self.timings.silence - silent_for
            if wait <= 0:
                logger.info("relay: crew %s silent; closing its connection", self.crew_id)
                await self.close(CLOSE_TRY_AGAIN_LATER, "silent")
                return
            if self._token_expired():
                await self.close(CLOSE_TOKEN_EXPIRED)
                return
            try:
                msg = await self.ws.receive(timeout=wait)
            except asyncio.TimeoutError:
                continue
            if msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR):
                return
            self._last_heard = self._monotonic()
            if self._token_expired():
                await self.close(CLOSE_TOKEN_EXPIRED)
                return
            if msg.type == WSMsgType.BINARY:
                await self._answer(_error(ERR_UNSUPPORTED_FRAME, "binary frames are not in v1"))
                continue
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                ended = await self._dispatch(msg.data)
            except ConnectionError:
                return
            if ended:
                return

    def _token_expired(self) -> bool:
        return self.ctx.clock() >= self._claims.expires_at

    async def _ping(self) -> None:
        count = 0
        while True:
            await asyncio.sleep(self.timings.ping_interval)
            count += 1
            try:
                await self.send({"type": "ping", "nonce": f"r-{count:06d}"})
            except ConnectionError:
                return

    async def _answer(self, frame: dict[str, Any]) -> None:
        try:
            await self.send(frame)
        except ConnectionError:
            pass

    async def _dispatch(self, text: str) -> bool:
        """Handle one frame; ``True`` when it ended the connection."""
        if len(text.encode("utf-8")) > MAX_TEXT_FRAME_BYTES:
            await self._answer(_error(ERR_MESSAGE_TOO_LARGE, "frame is over 64 KiB"))
            return False
        try:
            frame = json.loads(text)
        except (ValueError, RecursionError):
            frame = None
        if not isinstance(frame, dict) or not isinstance(frame.get("type"), str):
            await self._answer(_error(ERR_INVALID_MESSAGE, "frame is not a typed JSON object"))
            return False
        kind = frame["type"]
        if kind == "ping":
            pong: dict[str, Any] = {"type": "pong"}
            nonce = frame.get("nonce")
            if isinstance(nonce, str) and len(nonce) <= NONCE_MAX_CHARS:
                pong["nonce"] = nonce
            await self.send(pong)
            return False
        if kind == "pong":
            return False
        if kind == "hello":
            await self._answer(_error(ERR_INVALID_MESSAGE, "hello after ready"))
            return False
        if kind == "token":
            return await self._on_token(frame)
        if kind == "crew-drained" and FEATURE_CREW_DRAIN in self.features:
            await self._on_crew_drained(frame)
            return False
        if kind == "error" and _stream_id(frame) is None:
            code = frame.get("code")
            logger.info("relay: crew %s reported %s", self.crew_id, str(code)[:64])
            return False
        handler = _STREAM_HANDLERS.get(kind)
        if handler is None or (
            kind == "flow-credit" and FEATURE_REQUEST_CREDIT not in self.features
        ):
            await self._answer(
                _error(
                    ERR_UNSUPPORTED_FRAME,
                    f"frame type {kind[:32]!r} is not agreed",
                    _stream_id(frame),
                )
            )
            return False
        sid = _stream_id(frame)
        if sid is None:
            await self._answer(_error(ERR_INVALID_MESSAGE, f"{kind} needs a stream id"))
            return False
        stream = self._streams.get(sid)
        if stream is None:
            # A stream this side already ended: whatever is still in flight is dropped.
            return False
        try:
            await handler(stream, frame)
        except StreamProtocolError as exc:
            await self._refuse_stream(stream, exc)
        return False

    async def _refuse_stream(self, stream: Stream, exc: StreamProtocolError) -> None:
        if isinstance(stream, HttpRelayStream):
            stream.fail(StreamFailed("crew_error", exc.message))
        else:
            code = 1009 if exc.code == ERR_MESSAGE_TOO_LARGE else 1011
            stream.end(WsClose(code, "relay refused the Crew's message"))
        self._stream_done(stream.id)
        await self._answer(_error(exc.code, exc.message, stream.id))

    async def _on_crew_drained(self, frame: dict[str, Any]) -> None:
        try:
            outcome = crew_drained_outcome(frame)
        except FrameError as exc:
            await self._answer(_error(exc.code, exc.message))
            return
        logger.info("relay: crew %s drained (%s)", self.crew_id, outcome)
        hub = self.ctx.hub
        restarts = getattr(hub, "restarts", None)
        if restarts is not None:
            restarts.drained(self.endpoint_id, outcome)

    async def _on_token(self, frame: dict[str, Any]) -> bool:
        token = frame.get("token")
        admitted = await admitted_claims(self.ctx, token) if isinstance(token, str) else None
        if admitted is not None:
            claims = admitted[0]
            current = self._claims
            if (
                claims.endpoint_id == self.endpoint_id
                and claims.instance_id == self.instance_id
                and (claims.issued_at, claims.expires_at) > (current.issued_at, current.expires_at)
            ):
                self._claims = claims
                return False
        await self.close(CLOSE_TOKEN_REFUSED)
        return True

    def _end_streams(self) -> None:
        hub = self.ctx.hub
        restarting = getattr(hub, "restarting", None)
        if self.close_code == CLOSE_REMOTE_CONTROL_OFF:
            close = WsClose(CLOSE_REMOTE_CONTROL_OFF, "remote control turned off")
        elif callable(restarting) and restarting(self.endpoint_id):
            close = WsClose(CLOSE_CREW_RESTARTING, CLOSE_CREW_RESTARTING_REASON)
        else:
            close = WsClose(CLOSE_DRAIN, "relay connection closed")
        for stream in list(self._streams.values()):
            if isinstance(stream, HttpRelayStream):
                stream.fail(StreamFailed(ERR_CREW_UNREACHABLE, "the Crew's host connection closed"))
            else:
                stream.end(close)
        self._streams.clear()
        self._viewers.clear()


async def _on_response(stream: Stream, frame: dict[str, Any]) -> None:
    _http(stream).on_response(frame)


async def _on_response_chunk(stream: Stream, frame: dict[str, Any]) -> None:
    _http(stream).on_chunk(frame)


async def _on_response_end(stream: Stream, frame: dict[str, Any]) -> None:
    _http(stream).on_end()


async def _on_error(stream: Stream, frame: dict[str, Any]) -> None:
    code = frame.get("code")
    code = code if isinstance(code, str) and code else ERR_CREW_UNREACHABLE
    if isinstance(stream, HttpRelayStream):
        stream.fail(StreamFailed(code[:64], "the Crew ended the stream"))
    else:
        stream.end(WsClose(1011, "Crew error"))


async def _on_flow_credit(stream: Stream, frame: dict[str, Any]) -> None:
    credit = frame.get("credit")
    if (
        not isinstance(credit, int)
        or isinstance(credit, bool)
        or not 1 <= credit <= MAX_CREDIT_BYTES
    ):
        raise StreamProtocolError(ERR_INVALID_MESSAGE, "credit must be 1 byte to 16 MiB")
    _http(stream).on_flow_credit(credit)


async def _on_ws_frame(stream: Stream, frame: dict[str, Any]) -> None:
    await _ws(stream).on_ws_frame(frame)


async def _on_ws_close(stream: Stream, frame: dict[str, Any]) -> None:
    _ws(stream).on_ws_close(frame)


def _http(stream: Stream) -> HttpRelayStream:
    if not isinstance(stream, HttpRelayStream):
        raise StreamProtocolError(ERR_INVALID_MESSAGE, "an HTTP frame for a WebSocket stream")
    return stream


def _ws(stream: Stream) -> WsRelayStream:
    if not isinstance(stream, WsRelayStream):
        raise StreamProtocolError(ERR_INVALID_MESSAGE, "a WebSocket frame for an HTTP stream")
    return stream


_STREAM_HANDLERS = {
    "response": _on_response,
    "response-chunk": _on_response_chunk,
    "response-end": _on_response_end,
    "error": _on_error,
    "flow-credit": _on_flow_credit,
    "ws-frame": _on_ws_frame,
    "ws-close": _on_ws_close,
}


async def handle_host(request: web.Request) -> web.StreamResponse:
    """``GET /_relay/host``: admit a Crew's host connection and serve it."""
    from kiro_crew.private_crews.relay.hub import RelayHubImpl

    ctx = context_of(request.app)
    hub = ctx.hub
    assert isinstance(hub, RelayHubImpl), "relay.install sets the hub"
    admitted = await admitted_claims(ctx, _bearer(request))
    if admitted is None:
        # The plain 401: no upgrade, no reason, no WWW-Authenticate.
        return web.Response(status=401, text="Unauthorized")
    claims, crew = admitted
    ws = web.WebSocketResponse(
        autoping=True,
        max_msg_size=SOCKET_MAX_MESSAGE_BYTES,
        timeout=CLOSE_HANDSHAKE_SECONDS,
    )
    if not ws.can_prepare(request).ok:
        return web.Response(status=426, text="Upgrade Required")
    await ws.prepare(request)
    try:
        msg = await ws.receive(timeout=hub.timings.hello)
    except asyncio.TimeoutError:
        await ws.close(code=CLOSE_NO_HELLO)
        return ws
    if msg.type != WSMsgType.TEXT:
        if not ws.closed:
            await ws.close(code=CLOSE_TOKEN_REFUSED, message=ERR_INVALID_MESSAGE.encode())
        return ws
    try:
        features = check_hello(msg.data)
    except _HelloRefused as exc:
        await ws.send_str(encode(_error(exc.code, str(exc))))
        await ws.close(code=CLOSE_TOKEN_REFUSED, message=exc.code.encode())
        return ws
    conn = HostConnection(
        ws, ctx=ctx, crew=crew, claims=claims, features=features, timings=hub.timings
    )
    await ws.send_str(
        encode(
            {
                "type": "ready",
                "protocolVersion": PROTOCOL_VERSION,
                "mode": MODE_HTTP,
                "features": sorted(features),
                "endpointId": claims.endpoint_id,
                "minProtocolVersion": MIN_PROTOCOL_VERSION,
            }
        )
    )
    await hub.attach(conn)
    try:
        await conn.serve()
    finally:
        await hub.detach(conn)
    return ws
