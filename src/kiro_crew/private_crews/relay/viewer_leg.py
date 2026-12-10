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
Crew holds a host connection. While a Crew restarts (the hub's restart hold,
:mod:`~kiro_crew.private_crews.relay.restarts`), an HTTP request with no
connection to go to waits for the new one, bounded, and is answered 503
``crew_restarting`` with ``Retry-After`` past the bound; a WebSocket upgrade is
accepted and closed with ``4412 crew restarting``. A request whose ``Origin`` is not the Crew's own is
refused, and a cookie-borne write or WebSocket must carry that ``Origin``. The
request is forwarded as protocol frames naming the person (``user``, and
``userEmail`` when it is verified and ``userName``, each when it fits the
contract's display grammar) with a fresh access token the Crew verifies against this server's key set. The relay's
own cookie, ``Kiro-Relay-Authorization``, hop-by-hop headers, forwarding headers and
every client-sent ``x-kiro-*`` header are dropped; ``/_kiro/relay/`` is the relay's
and never reaches a Crew: besides ``redeem`` it answers the Crew switcher's
``crews`` and ``open`` itself (:mod:`~kiro_crew.private_crews.relay.viewer_crews`). A Crew's ``Set-Cookie`` naming the relay's cookie, or
carrying a ``Domain`` (which would reach sibling Crews), is dropped.

**Embedded.** A ticket ``open`` minted with an embed grant (a console origin the
server allows, and the components it may show) makes an embedded viewer session.
Its cookie is ``SameSite=None; Secure; Partitioned`` so the console's iframe can
send it (on a loopback ``http`` dev server, which can keep no ``Secure`` cookie, it
stays ``Lax``); every access token minted for it carries ``embed_origin`` and
``embed_components``; and the relay's own pages for it may be framed by that
origin. A relayed response keeps the Crew's own headers: the Crew decides whether
it may be framed, from the verified token's claims and its own
``dashboard.embedding``, so the relay never widens a Crew's framing.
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
from kiro_crew.private_crews.cluster import FORWARDED_KEY
from kiro_crew.private_crews.config import ServerConfig
from kiro_crew.private_crews.context import CONTEXT_KEY, ServerContext
from kiro_crew.private_crews.relay.host_leg import HostConnection
from kiro_crew.private_crews.relay.restarts import (
    CLOSE_CREW_RESTARTING,
    CLOSE_CREW_RESTARTING_REASON,
    ERR_CREW_RESTARTING,
    RETRY_AFTER_SECONDS,
    HoldRefused,
)
from kiro_crew.private_crews.relay.streams import (
    HttpRelayStream,
    StreamFailed,
    WsClose,
    WsRelayStream,
    is_header_name,
    is_header_value,
)
from kiro_crew.private_crews.store import Crew, EmbedGrant, Member, Store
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


def _page(
    ctx: ServerContext,
    status: int,
    title: str,
    text: str,
    *,
    embed: Optional[EmbedGrant] = None,
    **extra: str,
) -> web.Response:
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
    if embed is not None:
        _allow_framing(response, embed)
    return response


def _allow_framing(response: web.StreamResponse, embed: EmbedGrant) -> None:
    """Let the embedding console, and only it, frame one of the relay's own answers."""
    response.headers["Content-Security-Policy"] = f"frame-ancestors 'self' {embed.origin}"


def _json_error(status: int, code: str, message: str) -> web.Response:
    response = web.json_response(
        {"error": {"code": code, "message": message}, "code": code}, status=status
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def _refusal(
    request: web.Request, ctx: ServerContext, status: int, code: str, title: str, text: str
) -> web.Response:
    if _wants_page(request):
        return _page(ctx, status, title, text)
    return _json_error(status, code, text)


def _not_connected(
    request: web.Request, ctx: ServerContext, embed: Optional[EmbedGrant] = None
) -> web.Response:
    text = "This Crew is not connected right now. It may still be starting."
    if _wants_page(request):
        return _page(ctx, 503, "Crew is starting", text, refresh="5", embed=embed)
    return _json_error(502, "crew_not_connected", text)


def _restarting(
    request: web.Request, ctx: ServerContext, embed: Optional[EmbedGrant] = None
) -> web.Response:
    text = "This Crew is restarting and will be back in a moment."
    if _wants_page(request):
        return _page(
            ctx, 503, "Crew is restarting", text, refresh=str(RETRY_AFTER_SECONDS), embed=embed
        )
    response = _json_error(503, ERR_CREW_RESTARTING, text)
    response.headers["Retry-After"] = str(RETRY_AFTER_SECONDS)
    return response


async def _restarting_websocket(request: web.Request) -> web.StreamResponse:
    """Accept the upgrade and close it at once, saying the Crew is restarting.

    A refused upgrade reads to a browser as a dropped connection; a close with a
    code is the only answer its WebSocket can read.
    """
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    await ws.close(code=CLOSE_CREW_RESTARTING, message=CLOSE_CREW_RESTARTING_REASON.encode())
    return ws


# -- who is asking -----------------------------------------------------------------------
@dataclass(frozen=True)
class Viewer:
    member: Member
    crew: Crew
    by_bearer: bool
    #: The console an embedded viewer session belongs to; ``None`` otherwise.
    embed: Optional[EmbedGrant] = None


def _resolve(
    store: Store, endpoint_id: str, session_id: str, member_id: str
) -> tuple[Optional[Crew], Optional[Member], str, Optional[EmbedGrant]]:
    """The Crew, the member and the embed grant a request names, or why it may not proceed."""
    crew = store.crew_by_endpoint(endpoint_id)
    if crew is None:
        return None, None, "crew_not_found", None
    embed: Optional[EmbedGrant] = None
    if not member_id:
        session = store.viewer_session(session_id, crew.id) if session_id else None
        if session is None:
            return crew, None, "not_signed_in", None
        member_id, embed = session.member_id, session.embed
    member = store.member(member_id)
    if member is None or not member.is_active or not store.can_open(member, crew):
        return crew, None, "crew_access_not_granted", None
    return crew, member, "", embed


async def authenticate(
    request: web.Request, ctx: ServerContext, endpoint_id: str
) -> Union[Viewer, web.Response]:
    member_id = ""
    session_id = ""
    auth = request.headers.get(MACHINE_AUTH_HEADER)
    if auth is not None:
        token = auth[len("Bearer ") :].strip() if auth.startswith("Bearer ") else ""
        try:
            claims = ctx.signer.verify_access_token(token)
        except TokenRefused:
            return _json_error(401, "access_token_refused", "The access token was refused.")
        if claims.endpoint_id != endpoint_id or not ids.MEMBER_ID_RE.fullmatch(claims.user):
            return _json_error(401, "access_token_refused", "The access token was refused.")
        member_id = claims.user
    else:
        session_id = request.cookies.get(viewer_cookie_name(ctx.config), "")
    crew, member, reason, embed = await ctx.store.call(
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
    if member is None:
        return _refusal(
            request,
            ctx,
            403,
            "crew_access_not_granted",
            "No access",
            "You do not have access to this Crew.",
        )
    if embed is not None and embed.origin not in ctx.config.embedding.allowed_origins:
        # The server stopped allowing that console: its sessions end with it.
        return _refusal(
            request,
            ctx,
            403,
            "embed_revoked",
            "No longer embedded",
            "This console may no longer show this Crew. Open it again.",
        )
    return Viewer(member=member, crew=crew, by_bearer=auth is not None, embed=embed)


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
        self._tokens: dict[tuple[str, str, Optional[EmbedGrant]], tuple[str, float]] = {}

    def access_token(
        self,
        ctx: ServerContext,
        member: Member,
        crew: Crew,
        embed: Optional[EmbedGrant] = None,
    ) -> Optional[str]:
        """A fresh access token naming *member* for *crew*, or ``None`` when no Crew can check one.

        A Crew checks it against ``<iss>/.well-known/jwks.json`` and accepts only an
        ``https`` issuer, so a loopback ``http`` dev server sends none and the Crew
        hands the request over as the relay named it. An embedded viewer session's
        token also carries its *embed* grant; tokens are cached per grant, so an
        ordinary session never reuses an embedded one or the other way round.
        """
        if not ctx.signer.issuer.startswith("https://"):
            return None
        key = (member.id, crew.id, embed)
        held = self._tokens.pop(key, None)
        now = ctx.clock()
        if held is None or held[1] - now <= ACCESS_TOKEN_REUSE_MARGIN_SECONDS:
            held = ctx.signer.mint_access_token(
                user=ids.relay_user_id(member.id),
                endpoint_id=crew.endpoint_id,
                embed_origin=embed.origin if embed else "",
                embed_components=embed.components if embed else (),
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
    if is_display_email(member.verified_email):
        fields["userEmail"] = member.verified_email
    if is_display_name(member.name):
        fields["userName"] = member.name
    token = request.app[VIEWER_STATE_KEY].access_token(ctx, member, viewer.crew, viewer.embed)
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
        from kiro_crew.private_crews.relay import viewer_crews

        if request.path in viewer_crews.PATHS:
            return await viewer_crews.serve(request, ctx, endpoint_id)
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
    # A request another replica handed over is never handed on again.
    handed_over = request.get(FORWARDED_KEY) is not None
    if conn is None and not handed_over:
        route = await hub.remote_route(endpoint_id)
        if route is not None and ctx.cluster is not None:
            # Another replica holds the Crew's connection: it serves the request.
            return await ctx.cluster.forward(request, route.replica_url)
    if conn is None and await hub.restarting_now(endpoint_id):
        if websocket:
            return await _restarting_websocket(request)
        try:
            conn, moved = await hub.wait_for_host(endpoint_id)
        except HoldRefused:
            return _restarting(request, ctx, viewer.embed)
        if request.transport is None or request.transport.is_closing():
            # The viewer gave up while it waited: nothing reaches the new Crew.
            return _restarting(request, ctx, viewer.embed)
        if moved is not None and ctx.cluster is not None and not handed_over:
            # The new Crew connected to another replica, which checks access again.
            return await ctx.cluster.forward(request, moved.replica_url)
        # Access is decided when the request is relayed, not when it began to wait.
        viewer = await authenticate(request, ctx, endpoint_id)
        if isinstance(viewer, web.Response):
            return viewer
    if conn is None:
        return _not_connected(request, ctx, viewer.embed)
    try:
        headers = forwarded_headers(request, ctx, websocket=websocket)
    except _HeadersTooLarge:
        return _json_error(431, "headers_too_large", "The request's headers are too large.")
    hub.touch(viewer.crew.id)
    head = {"path": split[0], "query": split[1], **_person(ctx, request, viewer)}
    if websocket:
        return await _relay_websocket(request, conn, head, headers, viewer.member.id)
    head["method"] = request.method
    head["headers"] = dict(headers)
    return await _relay_http(request, conn, head, viewer.member.id)


async def redeem(request: web.Request, ctx: ServerContext, endpoint_id: str) -> web.Response:
    """Spend a ticket: set the viewer cookie and send the browser to the ticket's path."""
    if request.method not in ("GET", "HEAD"):
        return _json_error(405, "method_not_allowed", "The method is not allowed.")
    ticket = request.query.get("ticket", "")
    if not ticket or len(ticket) > MAX_TICKET_CHARS:
        return _page(ctx, 400, "Link not valid", "This link is not valid. Open the Crew again.")
    crew, member, session_id, target, embed = await ctx.store.call(
        _spend_ticket, ctx.store, ticket, endpoint_id
    )
    if crew is None or member is None or not session_id:
        return _page(
            ctx,
            403,
            "Link expired",
            "This link has expired or was already used. Open the Crew again from the portal.",
        )
    if embed is None:
        ctx.audit(member, "crew.viewer.open", crew.id)
    else:
        ctx.audit(member, "crew.viewer.open", crew.id, embed_origin=embed.origin)
    response = web.Response(status=303, headers={"Location": safe_redirect_path(target)})
    set_viewer_cookie(response, ctx.config, session_id, embed)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    if embed is not None:
        _allow_framing(response, embed)
    return response


def set_viewer_cookie(
    response: web.StreamResponse,
    config: ServerConfig,
    session_id: str,
    embed: Optional[EmbedGrant] = None,
) -> None:
    """Set the viewer cookie: ``Lax``, or for an embedded session ``None; Partitioned``.

    A console's iframe is a third-party context, which a ``Lax`` cookie never
    reaches; ``Partitioned`` (CHIPS) keys the cookie to the console's site, so it
    never joins the member's own top-level viewer session. ``SameSite=None``
    needs ``Secure``, so the loopback ``http`` dev cookie stays ``Lax``.
    """
    from kiro_crew.embedding.policy import mark_partitioned

    name = viewer_cookie_name(config)
    secure = name == VIEWER_COOKIE
    cross_site = embed is not None and secure
    response.set_cookie(
        name,
        session_id,
        path="/",
        secure=secure,
        httponly=True,
        samesite="None" if cross_site else "Lax",
        max_age=VIEWER_SESSION_SECONDS,
    )
    if cross_site:
        mark_partitioned(response, name)


def _spend_ticket(
    store: Store, ticket: str, endpoint_id: str
) -> tuple[Optional[Crew], Optional[Member], str, str, Optional[EmbedGrant]]:
    crew = store.crew_by_endpoint(endpoint_id)
    if crew is None:
        return None, None, "", "", None
    spent = store.redeem_ticket(ticket, crew.id)
    if spent is None:
        return crew, None, "", "", None
    member = store.member(spent.member_id)
    if member is None or not member.is_active or not store.can_open(member, crew):
        return crew, None, "", "", None
    session_id = store.create_viewer_session(
        member.id, crew.id, VIEWER_SESSION_SECONDS, spent.embed
    )
    return crew, member, session_id, spent.path, spent.embed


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
    request: web.Request, conn: HostConnection, head: dict[str, Any], member_id: str
) -> web.StreamResponse:
    try:
        stream = await conn.open_http(head, member_id)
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
    member_id: str,
) -> web.StreamResponse:
    asked = request.headers.get("Sec-WebSocket-Protocol", "")
    protocols = tuple(p.strip() for p in asked.split(",") if p.strip())
    frame = {**head, "headers": [[k, v] for k, v in headers]}
    if asked:
        frame["protocols"] = asked
    try:
        stream = await conn.open_ws(frame, member_id)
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
