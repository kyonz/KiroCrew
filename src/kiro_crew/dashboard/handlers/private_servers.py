"""The ``/api/private-servers`` routes: connect this gateway to Private Shared Crews servers.

Every route is the owner's, straight from the owner's dashboard (a desktop
window, a browser on this machine, or a phone's browser on a gateway reached
over the network), never through the Kiro relay. A build that locks the
``tunnel`` control (LTS) answers 404 ``PRIVATE_SERVERS_OFF``, as the relay
viewer does. Every answer is ``Cache-Control: no-store`` and none carries a
token, a code or the verifier.

* ``GET /api/private-servers``: the connected servers from config, and whether
  each holds a sign-in. No network.
* ``POST /api/private-servers/probe`` ``{url}``: is it a Private Shared Crews
  server, and what does it call itself (its ``/api/v1/info``).
* ``POST /api/private-servers/connect`` ``{url, origin?}``: start a connect
  (:mod:`kiro_crew.private_servers.flows`). The answer is the server's
  ``/connect`` address to open in the person's browser and the flow's
  ``state``. ``origin`` is the dashboard's own address; when it is loopback the
  server sends the code back to this gateway's callback there, else (a remote
  gateway, a phone) the server shows a code to paste instead.
* ``GET /api/private-servers/callback`` ``?code&state`` (or ``?error&state``):
  where the server sends the browser back. Served without a dashboard token
  (``token_auth_paths.PRIVATE_SERVER_CALLBACK_PATH``): the system browser the
  desktop app opens holds none, and a pending flow's ``state`` is the only
  admission. It finishes the connect and answers a fixed page.
* ``POST /api/private-servers/connect/finish`` ``{state, code}``: the same
  finish for a pasted code. Both exchange the code with the flow's verifier,
  keep the token in the vault and the server in config, and spend the flow
  either way.
* ``GET /api/private-servers/connect/status`` ``?state``: how a connect ended
  (``pending``, ``connected``, ``failed``, ``expired``), which the dialog that
  started it polls while the person signs in elsewhere.
* ``DELETE /api/private-servers/{server_id}``: revoke the token on the server
  (best effort) and forget the server here.
* ``GET /api/private-servers/crews``: per server, its Crews, or why not
  (``SIGNED_OUT``: connect again; ``UNREACHABLE``; ``SERVER_ERROR``).
* ``POST /api/private-servers/{server_id}/open`` ``{crewId}``: a URL that opens
  the Crew in a new tab. In a browser on this machine, for a Crew at an
  ``https://`` address, it is the relay viewer's own origin for this open
  (``relay_viewer.browser_origin``), its access token minted with
  ``CreateCrewAccessToken`` at the server's ``/cps``. Anywhere else (a phone, a
  remote browser, a loopback trial server) it is the server's one-time link
  (``POST /api/v1/crews/{id}/open``), which signs that browser in to that Crew.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from contextvars import copy_context
from typing import Any, Callable, Optional, TypeVar
from urllib.parse import urlencode, urlsplit

from aiohttp import web

from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.edition_locks import local_enable_locked
from kiro_crew.executors import relay_viewer_executor
from kiro_crew.private_servers.flows import Flow, Flows

logger = logging.getLogger(__name__)

OFF_CODE = "PRIVATE_SERVERS_OFF"
OOB_REDIRECT_URI = "urn:ietf:wg:oauth:2.0:oob"
#: What the server's consent page calls this gateway.
CLIENT_NAME_MAX_CHARS = 64
_NO_STORE = {"Cache-Control": "no-store"}
_CREW_ID_RE = re.compile(r"c-[a-z2-7]{20}")
_SERVER_ID_RE = re.compile(r"ps-[0-9a-f]{12}")
_STATUS = {
    "INVALID_URL": 400,
    "INVALID_REQUEST": 400,
    "FLOW_EXPIRED": 409,
    "TOO_MANY_SERVERS": 409,
    "NOT_CONNECTED": 409,
    "SIGNED_OUT": 409,
    "UNREACHABLE": 502,
    "NOT_A_SERVER": 502,
    "SERVER_ERROR": 502,
    "NOT_FOUND": 404,
    "NOT_SAVED": 500,
}
#: The server's own lower-case refusals, in this surface's upper-case codes. Any
#: other server code is upper-cased as it is.
_SERVER_CODES = {
    "invalid_grant": "INVALID_CODE",
    "not_found": "CREW_NOT_FOUND",
}
_T = TypeVar("_T")
#: This dashboard's connects in progress. They live on the app, so no module
#: state outlives the app that served the connect.
FLOWS_KEY = web.AppKey("private_server_flows", Flows)


def _ok(body: dict[str, Any]) -> web.Response:
    return web.json_response(body, headers=_NO_STORE)


def _error(error: str, code: str, status: Optional[int] = None) -> web.Response:
    return web.json_response(
        {"error": error, "code": code},
        status=status or _STATUS.get(code, 400),
        headers=_NO_STORE,
    )


def _code_of(exc: Any) -> str:
    """The code a :class:`~kiro_crew.private_servers.client.ServerRefused` answers with."""
    code = str(exc.code)
    return code if code in _STATUS else _SERVER_CODES.get(code, code.upper())


def _refused(exc: Any) -> web.Response:
    """A :class:`~kiro_crew.private_servers.client.ServerRefused` as an answer."""
    if exc.code in _STATUS:
        return _error(str(exc), exc.code)
    # The server's own refusal (invalid_grant, token_limit, not_found...).
    status = exc.status if isinstance(exc.status, int) and 400 <= exc.status < 500 else 502
    return _error(str(exc), _code_of(exc), status)


async def _off_loop(func: Callable[..., _T], /, *args: Any) -> _T:
    return await asyncio.get_running_loop().run_in_executor(
        relay_viewer_executor(), copy_context().run, func, *args
    )


def install(app: web.Application) -> None:
    """Give *app* the table of connects in progress its routes share."""
    app[FLOWS_KEY] = Flows()


def flows(request: web.Request) -> Flows:
    """The connects in progress of the app serving *request*."""
    return request.app[FLOWS_KEY]


async def _gate(request: web.Request, operation: str) -> Optional[web.Response]:
    """``None`` when the owner's own dashboard asks, in a build that allows it."""
    if local_enable_locked("tunnel"):
        return _error("Private servers are turned off in this build.", OFF_CODE, 404)
    from kiro_crew.dashboard.kiro_relay.caller import published_relay_caller

    if published_relay_caller(request) is not None:
        return _error("Not available through the relay.", "relay_local_credential", 403)
    denied = await require_owner_dashboard_request(request, operation)
    if denied is not None:
        denied.headers.update(_NO_STORE)
    return denied


async def _body(request: web.Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - any unreadable body is the same bad request
        return {}
    return body if isinstance(body, dict) else {}


def _server_url(raw: Any) -> Optional[str]:
    from kiro_crew.config.sections_private_servers import normalize_server_url

    if isinstance(raw, str) and "://" not in raw.strip() and raw.strip():
        # A typed host name: https is the only scheme a real server speaks.
        raw = "https://" + raw.strip()
    return normalize_server_url(raw)


def _client_name() -> str:
    import socket

    host = (socket.gethostname() or "").split(".")[0].strip()
    name = f"Kiro Crew on {host}" if host else "Kiro Crew"
    return name[:CLIENT_NAME_MAX_CHARS]


def _loopback_redirect(raw: Any) -> str:
    """This gateway's callback at *raw* when *raw* is a loopback dashboard origin,
    else the paste-a-code value. Only the origin is taken: the path is always the
    callback's, so no other page of the dashboard ever receives a code."""
    from kiro_crew.dashboard.token_auth_paths import PRIVATE_SERVER_CALLBACK_PATH
    from kiro_crew.relay_client.protocol import is_loopback_host

    if not isinstance(raw, str) or len(raw) > 512:
        return OOB_REDIRECT_URI
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        return OOB_REDIRECT_URI
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not is_loopback_host(host) or parts.username:
        return OOB_REDIRECT_URI
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc += f":{port}"
    return f"{parts.scheme}://{netloc}{PRIVATE_SERVER_CALLBACK_PATH}"


# -- the routes ------------------------------------------------------------------------


async def api_private_servers(request: web.Request) -> web.Response:
    """GET /api/private-servers: the connected servers; no network."""
    denied = await _gate(request, "private_servers.read")
    if denied is not None:
        return denied
    from kiro_crew.private_servers import store

    def read() -> list[dict[str, Any]]:
        rows = []
        for row in store.servers():
            conn = store.connection(row["id"])
            rows.append(
                {
                    **row,
                    "signedIn": conn is not None,
                    "member": (
                        {"name": conn.member_name, "email": conn.member_email} if conn else None
                    ),
                }
            )
        return rows

    return _ok({"servers": await _off_loop(read)})


async def api_private_servers_probe(request: web.Request) -> web.Response:
    """POST /api/private-servers/probe: what the server at ``url`` is."""
    denied = await _gate(request, "private_servers.probe")
    if denied is not None:
        return denied
    from kiro_crew.config.sections_private_servers import server_id_for
    from kiro_crew.private_servers import client

    url = _server_url((await _body(request)).get("url"))
    if url is None:
        return _error("Enter the server's address, like https://shared.example.com.", "INVALID_URL")
    try:
        info = await client.fetch_info(url)
    except client.ServerRefused as exc:
        logger.info("private servers: probe -> %s", exc.code)
        return _refused(exc)
    return _ok({"id": server_id_for(url), "server": info.to_public()})


async def api_private_servers_connect(request: web.Request) -> web.Response:
    """POST /api/private-servers/connect: start a connect; where to send the person."""
    denied = await _gate(request, "private_servers.connect")
    if denied is not None:
        return denied
    from kiro_crew.private_servers import client

    body = await _body(request)
    url = _server_url(body.get("url"))
    if url is None:
        return _error("Enter the server's address, like https://shared.example.com.", "INVALID_URL")
    try:
        info = await client.fetch_info(url)
    except client.ServerRefused as exc:
        return _refused(exc)
    redirect_uri = _loopback_redirect(body.get("origin"))
    flow = flows(request).start(url, info.product_name, redirect_uri)
    query = urlencode(
        {
            "client": _client_name(),
            "redirect_uri": redirect_uri,
            "state": flow.state,
            "code_challenge": flow.challenge,
            "code_challenge_method": "S256",
        }
    )
    logger.info(
        "private servers: connect started (%s)",
        "paste" if redirect_uri == OOB_REDIRECT_URI else "redirect",
    )
    return _ok(
        {
            "state": flow.state,
            "authorizeUrl": f"{url}/connect?{query}",
            "pasteCode": redirect_uri == OOB_REDIRECT_URI,
            "server": info.to_public(),
        }
    )


async def _finish(
    table: Flows, flow: Flow, code: str
) -> tuple[Optional[dict[str, Any]], Optional[web.Response]]:
    """Exchange *code* for *flow* and keep the sign-in: ``(server row, None)``, or
    ``(None, refusal)``. Either way the outcome is settled for the status poll.

    A token that is not kept is revoked on the server at once, and a reconnect
    revokes the token it replaces, so a server never holds a live token this
    gateway has forgotten.
    """
    from kiro_crew.config.sections_private_servers import server_id_for
    from kiro_crew.private_servers import client, store

    try:
        token = await client.exchange_code(flow.url, code, flow.verifier, flow.redirect_uri)
    except client.ServerRefused as exc:
        logger.info("private servers: connect -> %s", exc.code)
        table.settle(flow.state, {"status": "failed", "error": str(exc), "code": _code_of(exc)})
        return None, _refused(exc)
    conn = store.Connection(
        token=token.secret,
        token_id=token.token_id,
        member_name=token.member_name,
        member_email=token.member_email,
    )
    previous = await _off_loop(store.connection, server_id_for(flow.url))
    try:
        saved = await _off_loop(store.save, flow.url, flow.name, conn)
    except Exception as exc:  # noqa: BLE001 - any failure to keep it ends the connect
        await _revoke_quietly(flow.url, token.secret, token.token_id)
        if isinstance(exc, store.TooManyServers):
            why, code = "Disconnect a server before adding another.", "TOO_MANY_SERVERS"
        else:
            logger.warning("private servers: could not keep the sign-in (%s)", type(exc).__name__)
            why, code = "The sign-in could not be kept on this machine. Try again.", "NOT_SAVED"
        table.settle(flow.state, {"status": "failed", "error": why, "code": code})
        return None, _error(why, code)
    if previous is not None and previous.token_id != token.token_id:
        await _revoke_quietly(flow.url, previous.token, previous.token_id)
    logger.info("private servers: connected %s", saved["id"])
    row: dict[str, Any] = {
        **saved,
        "signedIn": True,
        "member": {"name": token.member_name, "email": token.member_email},
    }
    table.settle(flow.state, {"status": "connected", "server": row})
    return row, None


async def api_private_servers_connect_finish(request: web.Request) -> web.Response:
    """POST /api/private-servers/connect/finish: a pasted code, exchanged and kept."""
    denied = await _gate(request, "private_servers.connect")
    if denied is not None:
        return denied
    body = await _body(request)
    code = body.get("code")
    if not isinstance(code, str) or not code.strip() or len(code) > 128:
        return _error("Enter the code the server showed.", "INVALID_REQUEST")
    flow = flows(request).spend(body.get("state"))
    if flow is None:
        return _error("This connect expired. Start again.", "FLOW_EXPIRED")
    row, refusal = await _finish(flows(request), flow, code.strip())
    if refusal is not None:
        return refusal
    return _ok({"server": row})


async def api_private_servers_connect_status(request: web.Request) -> web.Response:
    """GET /api/private-servers/connect/status?state=: how that connect ended."""
    denied = await _gate(request, "private_servers.connect.read")
    if denied is not None:
        return denied
    return _ok(flows(request).outcome(request.query.get("state")))


_CALLBACK_PAGE = (
    "<!DOCTYPE html><html><head><meta charset='utf-8'>"
    "<meta name='viewport' content='width=device-width,initial-scale=1'>"
    "<title>Kiro Crew</title></head><body><p>{}</p></body></html>"
)
_CALLBACK_TEXT = {
    "connected": "Connected. You can close this tab and go back to Kiro Crew.",
    "denied": "Not connected: the request was declined. You can close this tab.",
    "failed": "Not connected. Go back to Kiro Crew to see why and try again.",
    "stale": "This sign-in link expired or was already used. Start again in Kiro Crew.",
}


def _callback_page(kind: str, status: int = 200) -> web.Response:
    import html

    return web.Response(
        status=status,
        text=_CALLBACK_PAGE.format(html.escape(_CALLBACK_TEXT[kind])),
        content_type="text/html",
        headers={**_NO_STORE, "Referrer-Policy": "no-referrer"},
    )


async def api_private_servers_callback(request: web.Request) -> web.Response:
    """GET /api/private-servers/callback: the server sends the browser back here.

    No dashboard token reaches it (``token_auth_paths.PRIVATE_SERVER_CALLBACK_PATH``):
    a pending flow's ``state``, compared in constant time and spent on first use,
    is the only admission, and the code is worth nothing without that flow's
    verifier, which never leaves this process. The page is fixed text, never input.
    """
    if local_enable_locked("tunnel"):
        return _error("Private servers are turned off in this build.", OFF_CODE, 404)
    flow = flows(request).spend(request.query.get("state"))
    if flow is None:
        return _callback_page("stale", 400)
    if request.query.get("error"):
        why = "The request was declined on the server."
        flows(request).settle(
            flow.state, {"status": "failed", "error": why, "code": "ACCESS_DENIED"}
        )
        logger.info("private servers: connect declined")
        return _callback_page("denied")
    code = request.query.get("code", "").strip()
    if not code or len(code) > 128:
        why = "The server sent no code."
        flows(request).settle(
            flow.state, {"status": "failed", "error": why, "code": "INVALID_REQUEST"}
        )
        return _callback_page("failed", 400)
    row, _refusal = await _finish(flows(request), flow, code)
    return _callback_page("connected" if row is not None else "failed")


async def _revoke_quietly(url: str, token: str, token_id: str) -> bool:
    from kiro_crew.private_servers import client

    if not token_id:
        return False
    try:
        await client.revoke_token(url, token, token_id)
    except client.ServerRefused as exc:
        logger.info("private servers: revoke -> %s", exc.code)
        return False
    return True


async def api_private_server_delete(request: web.Request) -> web.Response:
    """DELETE /api/private-servers/{server_id}: revoke on the server, forget here."""
    denied = await _gate(request, "private_servers.disconnect")
    if denied is not None:
        return denied
    from kiro_crew.private_servers import store

    server_id = request.match_info.get("server_id", "")
    row = await _off_loop(store.server, server_id) if _SERVER_ID_RE.fullmatch(server_id) else None
    if row is None:
        return _error("No such server.", "NOT_FOUND")
    conn = await _off_loop(store.connection, server_id)
    revoked = conn is not None and await _revoke_quietly(row["url"], conn.token, conn.token_id)
    await _off_loop(store.remove, server_id)
    logger.info("private servers: disconnected %s (revoked: %s)", server_id, revoked)
    return _ok({"ok": True, "revoked": revoked})


def _crew_entry(raw: dict[str, Any]) -> Optional[dict[str, Any]]:
    from kiro_crew.relay_client.protocol import ENDPOINT_ID_RE, is_display_name

    crew_id, endpoint, name = raw.get("id"), raw.get("endpoint_id"), raw.get("name")
    if not (
        isinstance(crew_id, str)
        and _CREW_ID_RE.fullmatch(crew_id)
        and isinstance(endpoint, str)
        and ENDPOINT_ID_RE.match(endpoint)
        and is_display_name(name)
    ):
        return None
    owner_raw = raw.get("owner")
    owner: dict[str, Any] = owner_raw if isinstance(owner_raw, dict) else {}
    kind = raw.get("kind") if raw.get("kind") in ("personal", "team") else "team"
    access = raw.get("access") if raw.get("access") in ("owner", "teammate", "admin") else ""
    state_raw = raw.get("state")
    state = state_raw if isinstance(state_raw, str) else ""
    activity = raw.get("last_activity_at")
    return {
        "id": crew_id,
        "endpointId": endpoint,
        "name": name,
        "kind": kind,
        "access": access,
        "ownerName": str(owner.get("name") or owner.get("email") or "")[:128],
        "state": state[:32],
        "connected": raw.get("connected") is True,
        "lastActivityAt": (
            int(activity) if isinstance(activity, (int, float)) and activity > 0 else None
        ),
    }


async def _server_crews(row: dict[str, str]) -> dict[str, Any]:
    from kiro_crew.private_servers import client, store

    entry: dict[str, Any] = {"id": row["id"], "name": row["name"], "url": row["url"]}
    conn = await _off_loop(store.connection, row["id"])
    if conn is None:
        return {**entry, "status": "SIGNED_OUT", "crews": []}
    try:
        raw = await client.list_crews(row["url"], conn.token)
    except client.ServerRefused as exc:
        code = exc.code if exc.code in ("SIGNED_OUT", "UNREACHABLE") else "SERVER_ERROR"
        logger.info("private servers: crews %s -> %s", row["id"], code)
        return {**entry, "status": code, "crews": []}
    crews = [c for c in (_crew_entry(r) for r in raw) if c is not None]
    return {**entry, "status": "OK", "crews": crews}


async def api_private_servers_crews(request: web.Request) -> web.Response:
    """GET /api/private-servers/crews: every connected server's Crews, or why not."""
    denied = await _gate(request, "private_servers.crews.read")
    if denied is not None:
        return denied
    from kiro_crew.private_servers import store

    rows = await _off_loop(store.servers)
    listed = await asyncio.gather(*(_server_crews(row) for row in rows))
    return _ok({"servers": list(listed)})


def _marker(server_id: str, token_id: str) -> str:
    """Names one stored connection, so a relayed open ends when it is replaced or removed."""
    seed = f"private-server\n{server_id}\n{token_id}".encode()
    return hashlib.sha256(seed).hexdigest()[:16]


def _relay_port(request: web.Request) -> Optional[str]:
    """The dashboard port this browser on this machine came in on, or ``None``.

    ``None`` means the relay viewer's own origin cannot serve this browser
    (``relay_viewer.browser_origin``): it is not on this machine, or not on a
    dashboard port.
    """
    from kiro_crew.apps.app_web_origin import dashboard_loopback_origins, served_ports
    from kiro_crew.dashboard.origin import is_direct_local_request, split_authority

    if not is_direct_local_request(request):
        return None
    parts = split_authority(request.headers.get("Host", ""))
    port = parts[1] if parts is not None else ""
    served = served_ports(dashboard_loopback_origins(request.app.get("allowed_origins") or ()))
    return port if (port[1:] or "80") in served else None


async def _relay_open(
    request: web.Request, row: dict[str, str], crew: dict[str, Any], crew_url: str, port: str
) -> Optional[str]:
    """Open *crew* on the relay viewer's own origin; its URL, or ``None`` to use a link."""
    from kiro_crew.private_servers import store
    from kiro_crew.relay_viewer import browser_origin, cps

    endpoint = crew["endpoint_id"]
    cps_url = row["url"] + "/cps"
    at = browser_origin.epoch()

    async def current() -> tuple[str, str]:
        conn = await _off_loop(store.connection, row["id"])
        if conn is None:
            raise cps.CpsRefused(cps.SIGNED_OUT, "the private server was disconnected")
        return conn.token, _marker(row["id"], conn.token_id)

    async def mint(expected: Optional[str]) -> tuple[str, float, float, Optional[str]]:
        token, marker = await current()
        if expected and marker != expected:
            raise cps.CpsRefused(cps.SIGNED_OUT, "the private server was connected again")
        grant = await cps.create_crew_access_token(cps_url, token, endpoint)
        now = grant.server_date if grant.server_date is not None else time.time()
        renew = grant.renew_in_seconds or max(0.0, grant.expires_at - now - 60.0)
        return grant.access_token, renew, max(0.0, grant.expires_at - now), marker

    async def marker_now() -> Optional[str]:
        try:
            return (await current())[1]
        except cps.CpsRefused:
            return None

    try:
        token, renew_in, expires_in, marker = await mint(None)
    except cps.CpsRefused as exc:
        logger.info("private servers: relay mint %s -> %s; using a link", endpoint, exc.code)
        return None
    sid = browser_origin.register(
        at, endpoint, crew_url, token, renew_in, expires_in, marker, mint, marker_now
    )
    if sid is None:
        return None
    return f"http://{browser_origin.relay_host(sid)}{port}/"


async def api_private_server_open(request: web.Request) -> web.Response:
    """POST /api/private-servers/{server_id}/open: a URL that opens one Crew in a new tab."""
    denied = await _gate(request, "private_servers.crews.open")
    if denied is not None:
        return denied
    from kiro_crew.private_servers import client, store
    from kiro_crew.relay_client.protocol import crew_url_problem

    server_id = request.match_info.get("server_id", "")
    row = await _off_loop(store.server, server_id) if _SERVER_ID_RE.fullmatch(server_id) else None
    if row is None:
        return _error("No such server.", "NOT_FOUND")
    crew_id = (await _body(request)).get("crewId")
    if not isinstance(crew_id, str) or not _CREW_ID_RE.fullmatch(crew_id):
        return _error("Not a Crew id.", "INVALID_REQUEST")
    conn = await _off_loop(store.connection, server_id)
    if conn is None:
        return _error("Connect to this server again.", "SIGNED_OUT")
    port = _relay_port(request)
    try:
        if port is not None:
            listed = await client.list_crews(row["url"], conn.token)
            crew = next((c for c in listed if c.get("id") == crew_id), None)
            crew_url = crew.get("url") if crew else None
            if (
                crew is not None
                and crew.get("connected") is True
                and isinstance(crew_url, str)
                and crew_url_problem(crew_url) is None
                and urlsplit(crew_url).port is None
            ):
                url = await _relay_open(request, row, crew, crew_url, port)
                if url is not None:
                    logger.info("private servers: open %s -> relay", crew_id)
                    return _ok({"url": url, "via": "relay"})
        url = await client.open_crew(row["url"], conn.token, crew_id)
    except client.ServerRefused as exc:
        logger.info("private servers: open %s -> %s", crew_id, exc.code)
        return _refused(exc)
    logger.info("private servers: open %s -> link", crew_id)
    return _ok({"url": url, "via": "link"})
