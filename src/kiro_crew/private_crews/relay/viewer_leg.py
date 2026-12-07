"""The viewer leg: requests for ``<endpoint_id>.<crew_domain>``, relayed to that Crew.

:func:`crew_host_middleware` claims every request whose ``Host`` names a Crew,
before any other layer of the server sees it, so a Crew's pages never reach the
portal's routes and the portal's cookies never reach a Crew. Two ways in:

* **Browser.** ``GET /_kiro/relay/redeem?ticket=...`` spends the single-use ticket
  the portal's ``open`` minted and answers with the viewer cookie, host-only and
  ``HttpOnly``, naming a 12-hour viewer session bound to one member and one Crew,
  then redirects to the ticket's path. The cookie is ``__Host-pcs_crew``
  (``Secure``); on a loopback ``http`` dev server, where a browser keeps no
  ``Secure`` cookie, it is ``pcs_crew`` without ``Secure``.
* **Machine viewer.** ``Kiro-Relay-Authorization: Bearer <access token>`` from
  ``CreateCrewAccessToken``, for this Crew's endpoint.

Every request then checks the member is active, may open the Crew, and that the
Crew holds a host connection. A request whose ``Origin`` is not the Crew's own is
refused, and a cookie-borne write or WebSocket must carry that ``Origin``. The
request is forwarded as protocol frames naming the person (``user``, and
``userEmail``/``userName`` when they fit the contract's display grammar) with a
fresh access token the Crew verifies against this server's key set. The relay's
own cookie, ``Kiro-Relay-Authorization``, hop-by-hop headers, forwarding headers and
every client-sent ``x-kiro-*`` header are dropped; ``/_kiro/relay/`` is the relay's
and never reaches a Crew. A Crew's ``Set-Cookie`` naming the relay's cookie, or
carrying a ``Domain`` (which would reach sibling Crews), is dropped.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
from dataclasses import dataclass
from typing import Any, Optional, Union
from urllib.parse import urlsplit

from aiohttp import WSMsgType, web

from kiro_crew.private_crews import ids
from kiro_crew.private_crews.config import ServerConfig
from kiro_crew.private_crews.context import CONTEXT_KEY, ServerContext
from kiro_crew.private_crews.relay.host_leg import HostConnection
from kiro_crew.private_crews.relay.streams import (
    HttpRelayStream,
    StreamFailed,
    WsClose,
    WsRelayStream,
    is_header_name,
    is_header_value,
)
from kiro_crew.private_crews.store import Crew, Member, Store
from kiro_crew.private_crews.tokens import TokenRefused
from kiro_crew.relay_client.protocol import (
    ENDPOINT_ID_RE,
    RESERVED_PATH_PREFIX,
    WS_MESSAGE_MAX_BYTES,
    WS_UPGRADE_HEADERS_MAX,
    is_display_email,
    is_display_name,
)

logger = logging.getLogger(__name__)

REDEEM_PATH = RESERVED_PATH_PREFIX + "redeem"
VIEWER_COOKIE = "__Host-pcs_crew"
#: The viewer cookie's name on a loopback ``http`` dev server (no ``Secure``).
DEV_VIEWER_COOKIE = "pcs_crew"
VIEWER_COOKIES = frozenset({VIEWER_COOKIE, DEV_VIEWER_COOKIE})
VIEWER_SESSION_SECONDS = 12 * 3600
MACHINE_AUTH_HEADER = "Kiro-Relay-Authorization"
#: A cached access token is reused until this long before it expires.
ACCESS_TOKEN_REUSE_MARGIN_SECONDS = 60
ACCESS_TOKENS_CACHED = 10_000
#: The forwarded request headers' total size, names and values (fixture limits/sizes).
VIEWER_REQUEST_HEADER_BYTES = 16384
MAX_TICKET_CHARS = 512
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

#: Request headers that describe one hop, or that this relay owns, never forwarded.
_DROPPED_REQUEST_HEADERS = frozenset(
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
        "host",
        "expect",
        "forwarded",
        "x-forwarded-for",
        "x-forwarded-host",
        "x-forwarded-proto",
        "x-forwarded-port",
        "x-real-ip",
        MACHINE_AUTH_HEADER.lower(),
    }
)
_CLIENT_RELAY_PREFIX = "x-kiro-"
#: Response headers that frame the body on one hop; the relay frames it again.
_DROPPED_RESPONSE_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-connection",
        "transfer-encoding",
        "content-length",
        "upgrade",
        "te",
        "trailer",
        "set-cookie",
    }
)
_URL_PART_RE = re.compile(r"\A[\x21-\x7e]*\Z", re.ASCII)
_METHOD_RE = re.compile(r"\A[A-Z]{1,32}\Z", re.ASCII)


# -- hosts, origins, cookies -------------------------------------------------------------
def _public_port(config: ServerConfig) -> Optional[int]:
    parts = urlsplit(config.public_url)
    return parts.port


def crew_endpoint_for_host(config: ServerConfig, host: Optional[str]) -> Optional[str]:
    """The endpoint id a ``Host`` header names, or ``None`` when it names no Crew."""
    if not host:
        return None
    host = host.strip().lower()
    port: Optional[int] = None
    name, sep, tail = host.rpartition(":")
    if sep and tail.isdigit() and "]" not in tail:
        host, port = name, int(tail)
    host = host.rstrip(".")
    suffix = "." + config.crew_domain
    if not host.endswith(suffix):
        return None
    label = host[: -len(suffix)]
    if "." in label or not ENDPOINT_ID_RE.match(label):
        return None
    if port is not None and port not in (_public_port(config), config.listen_port, 443, 80):
        return None
    return label


def crew_origin(config: ServerConfig, endpoint_id: str) -> str:
    return config.crew_url(endpoint_id)


def viewer_cookie_name(config: ServerConfig) -> str:
    """``__Host-pcs_crew``, or the unprefixed name on a loopback ``http`` dev server."""
    if config.is_loopback and urlsplit(config.public_url).scheme == "http":
        return DEV_VIEWER_COOKIE
    return VIEWER_COOKIE


def _without_viewer_cookie(value: str) -> str:
    kept = [
        pair.strip()
        for pair in value.split(";")
        if pair.strip() and pair.split("=", 1)[0].strip() not in VIEWER_COOKIES
    ]
    return "; ".join(kept)


def crew_cookie_allowed(set_cookie: str) -> bool:
    """Whether a Crew's ``Set-Cookie`` may reach the viewer.

    Not one naming the relay's own cookie, and not one with a ``Domain``: each Crew
    is its own host, and a domain cookie would reach its sibling Crews.
    """
    parts = set_cookie.split(";")
    name = parts[0].split("=", 1)[0].strip()
    if not name or name in VIEWER_COOKIES or name.startswith("__Host-pcs"):
        return False
    return not any(p.split("=", 1)[0].strip().lower() == "domain" for p in parts[1:])


def safe_redirect_path(path: str) -> str:
    """A ticket's path when it is a plain local path on the Crew, else ``/``."""
    if (
        not isinstance(path, str)
        or not path.startswith("/")
        or path.startswith("//")
        or "\\" in path
        or not _URL_PART_RE.match(path)
        or _is_reserved(path.split("?", 1)[0])
    ):
        return "/"
    return path


def _is_reserved(path: str) -> bool:
    return path.startswith(RESERVED_PATH_PREFIX) or path == RESERVED_PATH_PREFIX.rstrip("/")


# -- answers -----------------------------------------------------------------------------
def _wants_page(request: web.Request) -> bool:
    return request.method == "GET" and "text/html" in request.headers.get("Accept", "")


def _page(ctx: ServerContext, status: int, title: str, text: str, **extra: str) -> web.Response:
    product = html.escape(ctx.config.branding.product_name)
    refresh = extra.get("refresh", "")
    head = f'<meta http-equiv="refresh" content="{int(refresh)}">' if refresh else ""
    portal = html.escape(ctx.config.public_url + "/")
    body = (
        "<!DOCTYPE html><html lang=en><head><meta charset=utf-8>"
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"{head}<title>{html.escape(title)} - {product}</title>"
        "<style>body{font:16px/1.5 system-ui,sans-serif;max-width:32rem;margin:15vh auto;"
        "padding:0 1rem;color:#222}a{color:inherit}</style></head><body>"
        f"<h1>{html.escape(title)}</h1><p>{html.escape(text)}</p>"
        f'<p><a href="{portal}">Back to {product}</a></p></body></html>'
    )
    response = web.Response(status=status, text=body, content_type="text/html")
    response.headers["Cache-Control"] = "no-store"
    if refresh:
        response.headers["Retry-After"] = refresh
    return response


def _json_error(status: int, code: str, message: str) -> web.Response:
    response = web.json_response({"error": {"code": code, "message": message}}, status=status)
    response.headers["Cache-Control"] = "no-store"
    return response


def _refusal(
    request: web.Request, ctx: ServerContext, status: int, code: str, title: str, text: str
) -> web.Response:
    if _wants_page(request):
        return _page(ctx, status, title, text)
    return _json_error(status, code, text)


def _not_connected(request: web.Request, ctx: ServerContext) -> web.Response:
    text = "This Crew is not connected right now. It may still be starting."
    if _wants_page(request):
        return _page(ctx, 503, "Crew is starting", text, refresh="5")
    return _json_error(502, "crew_not_connected", text)


# -- who is asking -----------------------------------------------------------------------
@dataclass(frozen=True)
class Viewer:
    member: Member
    crew: Crew
    by_bearer: bool


def _resolve(
    store: Store, endpoint_id: str, session_id: str, member_id: str
) -> tuple[Optional[Crew], Optional[Member], str]:
    """The Crew and the member a request names, or the reason it may not proceed."""
    crew = store.crew_by_endpoint(endpoint_id)
    if crew is None:
        return None, None, "crew_not_found"
    if not member_id:
        session = store.viewer_session(session_id, crew.id) if session_id else None
        if session is None:
            return crew, None, "not_signed_in"
        member_id = session.member_id
    member = store.member(member_id)
    if member is None or not member.is_active or not store.can_open(member, crew):
        return crew, None, "crew_access_not_granted"
    return crew, member, ""


async def authenticate(
    request: web.Request, ctx: ServerContext, endpoint_id: str
) -> Union[Viewer, web.Response]:
    member_id = ""
    session_id = ""
    token_kind = ""
    auth = request.headers.get(MACHINE_AUTH_HEADER)
    if auth is not None:
        token = auth[len("Bearer ") :].strip() if auth.startswith("Bearer ") else ""
        try:
            claims = ctx.signer.verify_access_token(token)
        except TokenRefused:
            return _json_error(401, "access_token_refused", "The access token was refused.")
        if claims.endpoint_id != endpoint_id or not ids.MEMBER_ID_RE.fullmatch(claims.user):
            return _json_error(401, "access_token_refused", "The access token was refused.")
        member_id, token_kind = claims.user, claims.kind
    else:
        session_id = request.cookies.get(viewer_cookie_name(ctx.config), "")
    crew, member, reason = await ctx.store.call(
        _resolve, ctx.store, endpoint_id, session_id, member_id
    )
    if reason == "crew_not_found" or crew is None:
        return _refusal(request, ctx, 404, reason, "Crew not found", "There is no such Crew.")
    if reason == "not_signed_in":
        return _refusal(
            request,
            ctx,
            401,
            reason,
            "Open this Crew from the portal",
            "Sign in and open this Crew from the portal to reach it.",
        )
    if member is None or (token_kind and token_kind != crew.kind):
        return _refusal(
            request,
            ctx,
            403,
            "crew_access_not_granted",
            "No access",
            "You do not have access to this Crew.",
        )
    return Viewer(member=member, crew=crew, by_bearer=auth is not None)


def _origin_refused(request: web.Request, ctx: ServerContext, viewer: Viewer, ws: bool) -> bool:
    origin = request.headers.get("Origin")
    if origin is None:
        # A browser sends Origin on every write and every WebSocket; only a
        # machine viewer, whose credential is never ambient, may leave it out.
        return not viewer.by_bearer and (ws or request.method not in SAFE_METHODS)
    return origin.lower() != crew_origin(ctx.config, viewer.crew.endpoint_id).lower()


# -- what the Crew is sent ---------------------------------------------------------------
class ViewerState:
    """The viewer leg's per-process state: access tokens it may reuse."""

    def __init__(self) -> None:
        self._tokens: dict[tuple[str, str], tuple[str, float]] = {}

    def access_token(self, ctx: ServerContext, member: Member, crew: Crew) -> Optional[str]:
        """A fresh access token naming *member* for *crew*, or ``None`` when no Crew can check one.

        A Crew checks it against ``<iss>/.well-known/jwks.json`` and accepts only an
        ``https`` issuer, so a loopback ``http`` dev server sends none and the Crew
        hands the request over as the relay named it.
        """
        if not ctx.signer.issuer.startswith("https://"):
            return None
        key = (member.id, crew.id)
        held = self._tokens.pop(key, None)
        now = ctx.clock()
        if held is None or held[1] - now <= ACCESS_TOKEN_REUSE_MARGIN_SECONDS:
            held = ctx.signer.mint_access_token(
                user=ids.relay_user_id(member.id), endpoint_id=crew.endpoint_id, kind=crew.kind
            )
        self._tokens[key] = held
        while len(self._tokens) > ACCESS_TOKENS_CACHED:
            self._tokens.pop(next(iter(self._tokens)))
        return held[0]


VIEWER_STATE_KEY: web.AppKey[ViewerState] = web.AppKey("private_crews_viewer_state", ViewerState)


class _HeadersTooLarge(Exception):
    pass


def forwarded_headers(
    request: web.Request, ctx: ServerContext, *, websocket: bool
) -> list[tuple[str, str]]:
    """The viewer's headers as the Crew gets them; raises :class:`_HeadersTooLarge`."""
    named_by_connection = {
        token.strip().lower() for token in request.headers.get("Connection", "").split(",")
    }
    merged: dict[str, str] = {}
    for name, value in request.headers.items():
        lower = name.lower()
        if (
            lower in _DROPPED_REQUEST_HEADERS
            or lower in named_by_connection
            or lower.startswith(_CLIENT_RELAY_PREFIX)
            or (websocket and lower.startswith("sec-websocket-"))
        ):
            continue
        if lower == "cookie":
            value = _without_viewer_cookie(value)
            if not value:
                continue
        if not is_header_name(lower) or not is_header_value(value):
            raise _HeadersTooLarge()
        if lower in merged:
            merged[lower] += ("; " if lower == "cookie" else ", ") + value
        else:
            merged[lower] = value
    merged["x-forwarded-host"] = request.host.lower()
    merged["x-forwarded-proto"] = urlsplit(ctx.config.public_url).scheme
    pairs = list(merged.items())
    if sum(len(k) + len(v) for k, v in pairs) > VIEWER_REQUEST_HEADER_BYTES:
        raise _HeadersTooLarge()
    if websocket and len(pairs) > WS_UPGRADE_HEADERS_MAX:
        raise _HeadersTooLarge()
    if any(len(v) > 8192 for _, v in pairs):
        raise _HeadersTooLarge()
    return pairs


def _person(ctx: ServerContext, request: web.Request, viewer: Viewer) -> dict[str, Any]:
    member = viewer.member
    fields: dict[str, Any] = {"user": ids.relay_user_id(member.id)}
    if is_display_email(member.email):
        fields["userEmail"] = member.email
    if is_display_name(member.name):
        fields["userName"] = member.name
    token = request.app[VIEWER_STATE_KEY].access_token(ctx, member, viewer.crew)
    if token is not None:
        fields["accessToken"] = token
    return fields


def _path_and_query(request: web.Request) -> Optional[tuple[str, str]]:
    path, _, query = request.raw_path.partition("?")
    if not path.startswith("/") or not _URL_PART_RE.match(path) or not _URL_PART_RE.match(query):
        return None
    return path, query


# -- the middleware ----------------------------------------------------------------------
@web.middleware
async def crew_host_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    """Serve a Crew host's request here; hand anything else on unchanged."""
    ctx = request.app.get(CONTEXT_KEY)
    if ctx is None:
        return await handler(request)
    endpoint_id = crew_endpoint_for_host(ctx.config, request.host)
    if endpoint_id is None:
        return await handler(request)
    return await serve_crew_host(request, ctx, endpoint_id)


async def serve_crew_host(
    request: web.Request, ctx: ServerContext, endpoint_id: str
) -> web.StreamResponse:
    split = _path_and_query(request)
    if split is None:
        return _json_error(400, "invalid_path", "The path is not one a Crew can be sent.")
    path, _ = split
    if _is_reserved(path) or _is_reserved(request.path):
        if request.path == REDEEM_PATH:
            return await redeem(request, ctx, endpoint_id)
        return _json_error(404, "not_found", "Not found.")
    if request.method != request.method.upper() or not _METHOD_RE.match(request.method):
        return _json_error(405, "method_not_allowed", "The method is not allowed.")
    viewer = await authenticate(request, ctx, endpoint_id)
    if isinstance(viewer, web.Response):
        return viewer
    websocket = web.WebSocketResponse().can_prepare(request).ok
    if _origin_refused(request, ctx, viewer, websocket):
        return _json_error(403, "origin_refused", "The request's origin is not this Crew.")
    from kiro_crew.private_crews.relay.hub import RelayHubImpl

    hub = ctx.hub
    assert isinstance(hub, RelayHubImpl), "relay.install sets the hub"
    conn = hub.connection(endpoint_id)
    if conn is None:
        return _not_connected(request, ctx)
    try:
        headers = forwarded_headers(request, ctx, websocket=websocket)
    except _HeadersTooLarge:
        return _json_error(431, "headers_too_large", "The request's headers are too large.")
    await hub.touch(viewer.crew.id)
    head = {"path": split[0], "query": split[1], **_person(ctx, request, viewer)}
    if websocket:
        return await _relay_websocket(request, conn, head, headers)
    head["method"] = request.method
    head["headers"] = dict(headers)
    return await _relay_http(request, conn, head)


async def redeem(request: web.Request, ctx: ServerContext, endpoint_id: str) -> web.Response:
    """Spend a ticket: set the viewer cookie and send the browser to the ticket's path."""
    if request.method not in ("GET", "HEAD"):
        return _json_error(405, "method_not_allowed", "The method is not allowed.")
    ticket = request.query.get("ticket", "")
    if not ticket or len(ticket) > MAX_TICKET_CHARS:
        return _page(ctx, 400, "Link not valid", "This link is not valid. Open the Crew again.")
    crew, member, session_id, target = await ctx.store.call(
        _spend_ticket, ctx.store, ticket, endpoint_id
    )
    if crew is None or member is None or not session_id:
        return _page(
            ctx,
            403,
            "Link expired",
            "This link has expired or was already used. Open the Crew again from the portal.",
        )
    ctx.audit(member, "crew.viewer.open", crew.id)
    response = web.Response(status=303, headers={"Location": safe_redirect_path(target)})
    response.set_cookie(
        viewer_cookie_name(ctx.config),
        session_id,
        path="/",
        secure=viewer_cookie_name(ctx.config) == VIEWER_COOKIE,
        httponly=True,
        samesite="Lax",
        max_age=VIEWER_SESSION_SECONDS,
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _spend_ticket(
    store: Store, ticket: str, endpoint_id: str
) -> tuple[Optional[Crew], Optional[Member], str, str]:
    crew = store.crew_by_endpoint(endpoint_id)
    if crew is None:
        return None, None, "", ""
    spent = store.redeem_ticket(ticket, crew.id)
    if spent is None:
        return crew, None, "", ""
    member = store.member(spent.member_id)
    if member is None or not member.is_active or not store.can_open(member, crew):
        return crew, None, "", ""
    session_id = store.create_viewer_session(member.id, crew.id, VIEWER_SESSION_SECONDS)
    return crew, member, session_id, spent.path


# -- relaying ----------------------------------------------------------------------------
async def _pump_body(request: web.Request, stream: HttpRelayStream) -> None:
    async for piece in request.content.iter_any():
        await stream.send_body(piece)
    await stream.end_body()


def _failure_response(failure: StreamFailed) -> web.Response:
    if failure.code == "crew_busy":
        return _json_error(503, "crew_busy", "The Crew has too many open requests.")
    if failure.status == 504:
        return _json_error(504, "crew_not_answering", "The Crew did not answer in time.")
    return _json_error(502, "crew_error", "The Crew could not answer this request.")


async def _relay_http(
    request: web.Request, conn: HostConnection, head: dict[str, Any]
) -> web.StreamResponse:
    try:
        stream = await conn.open_http(head)
    except StreamFailed as failure:
        return _failure_response(failure)
    pump: Optional[asyncio.Task[None]] = None
    response: Optional[web.StreamResponse] = None
    try:
        if request.body_exists:
            pump = asyncio.create_task(_pump_body(request, stream))
            waiting: set[asyncio.Future[Any]] = {pump, stream.head_ready}
            await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
            if pump.done() and not stream.head_ready.done():
                pump.result()
        else:
            await stream.end_body()
        answer = await stream.response_head(conn.timings.response_head)
        response = web.StreamResponse(status=answer.status)
        for name, value in answer.headers:
            if name not in _DROPPED_RESPONSE_HEADERS:
                response.headers.add(name, value)
        for cookie in answer.set_cookies:
            if crew_cookie_allowed(cookie):
                response.headers.add("Set-Cookie", cookie)
        await response.prepare(request)
        while True:
            piece = await stream.read()
            if piece is None:
                break
            if request.method != "HEAD":
                await response.write(piece)
            await stream.consumed(len(piece))
        await response.write_eof()
        return response
    except StreamFailed as failure:
        if response is None:
            return _failure_response(failure)
        # The head is out: cut the viewer's body rather than end it cleanly.
        if request.transport is not None:
            request.transport.close()
        return response
    except (ConnectionError, asyncio.CancelledError):
        raise
    finally:
        if pump is not None and not pump.done():
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)
        await stream.cancel()


async def _relay_websocket(
    request: web.Request,
    conn: HostConnection,
    head: dict[str, Any],
    headers: list[tuple[str, str]],
) -> web.StreamResponse:
    asked = request.headers.get("Sec-WebSocket-Protocol", "")
    protocols = tuple(p.strip() for p in asked.split(",") if p.strip())
    frame = {**head, "headers": [[k, v] for k, v in headers]}
    if asked:
        frame["protocols"] = asked
    try:
        stream = await conn.open_ws(frame)
    except StreamFailed as failure:
        return _failure_response(failure)
    # The viewer's handshake completes before the Crew's: the relay picks the
    # first subprotocol the viewer offered, the one a Crew serving it answers with.
    ws = web.WebSocketResponse(
        protocols=protocols[:1], max_msg_size=WS_MESSAGE_MAX_BYTES, autoping=True
    )
    try:
        await ws.prepare(request)
        to_crew = asyncio.create_task(_viewer_to_crew(ws, stream))
        to_viewer = asyncio.create_task(_crew_to_viewer(ws, stream))
        try:
            await asyncio.wait({to_crew, to_viewer}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (to_crew, to_viewer):
                if not task.done():
                    task.cancel()
            await asyncio.gather(to_crew, to_viewer, return_exceptions=True)
    finally:
        await stream.close(ws.close_code, "")
        if not ws.closed:
            await ws.close(code=1001)
    return ws


async def _viewer_to_crew(ws: web.WebSocketResponse, stream: WsRelayStream) -> None:
    async for msg in ws:
        if msg.type == WSMsgType.TEXT:
            await stream.send_message(msg.data)
        elif msg.type == WSMsgType.BINARY:
            await stream.send_message(msg.data)
        if stream.done:
            return
    await stream.close(ws.close_code, "")


async def _crew_to_viewer(ws: web.WebSocketResponse, stream: WsRelayStream) -> None:
    while True:
        event = await stream.next()
        if isinstance(event, WsClose):
            await ws.close(code=event.code, message=event.reason.encode("utf-8"))
            return
        if isinstance(event, bytes):
            await ws.send_bytes(event)
        else:
            await ws.send_str(event)
