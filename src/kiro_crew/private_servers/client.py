"""The calls this gateway makes to a Private Shared Crews server.

Each call is made the way the relay viewer's control plane calls are
(:mod:`kiro_crew.relay_viewer.cps`): no credential from the environment
(``trust_env=False``), a proxy only when the environment names one, no
redirect followed, at most :data:`CALL_TIMEOUT_SECONDS`, an answer read to
:data:`ANSWER_MAX_BYTES`, host names resolved on the relay viewer's executor.
Nothing logged carries the token, a code or a body.

Every failure is a :class:`ServerRefused` with a typed code, so the dashboard
says a plain reason without reading the server's own words:

* ``UNREACHABLE``: no answer (DNS, connection, timeout, a redirect).
* ``NOT_A_SERVER``: an answer that is not a Private Shared Crews ``/info``.
* ``SIGNED_OUT``: the server refused the token (revoked, expired, the person
  disabled): connect again.
* ``SERVER_ERROR``: a 5xx, or an answer that is not the JSON it should be.
* any other code is the server's own error code (``invalid_grant``,
  ``not_found``, ``token_limit``...), with its HTTP status.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import quote, urlsplit

import aiohttp

from kiro_crew.executor_resolver import executor_connector
from kiro_crew.executors import relay_viewer_executor
from kiro_crew.relay_client.connection import env_proxy_for
from kiro_crew.stream_capped_read import read_capped
from kiro_crew.white_label.assets import CONTENT_TYPE_BY_EXT, sniff_format

logger = logging.getLogger(__name__)

CALL_TIMEOUT_SECONDS = 15.0
ANSWER_MAX_BYTES = 512 * 1024
#: The largest logo the connect dialog is handed inline.
LOGO_MAX_BYTES = 256 * 1024
API_PREFIX = "/api/v1"
USER_AGENT = "kiro-crew-private-servers/1"

UNREACHABLE = "UNREACHABLE"
NOT_A_SERVER = "NOT_A_SERVER"
SIGNED_OUT = "SIGNED_OUT"
SERVER_ERROR = "SERVER_ERROR"


class ServerRefused(Exception):
    """A call that did not give a usable answer. The message never holds a credential."""

    def __init__(self, code: str, why: str, *, status: Optional[int] = None) -> None:
        super().__init__(why)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class ServerInfo:
    """What ``/api/v1/info`` says about a server, cosmetic fields only."""

    url: str
    product_name: str
    accent_color: Optional[str]
    logo_url: Optional[str]
    providers: tuple[str, ...]

    def to_public(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "productName": self.product_name,
            "accentColor": self.accent_color,
            "logoUrl": self.logo_url,
            "providers": list(self.providers),
        }


async def _request(
    method: str,
    url: str,
    *,
    token: str = "",
    body: Optional[dict[str, Any]] = None,
) -> tuple[int, Any]:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    status, raw = await _fetch(method, url, headers, data, ANSWER_MAX_BYTES)
    try:
        payload = json.loads(raw) if raw else None
    except (ValueError, RecursionError):
        payload = None
    return status, payload


async def _fetch(
    method: str, url: str, headers: dict[str, str], data: Optional[bytes], cap: int
) -> tuple[int, bytes]:
    try:
        connector = executor_connector(relay_viewer_executor())
        async with aiohttp.ClientSession(trust_env=False, connector=connector) as session:
            async with session.request(
                method,
                url,
                data=data,
                headers=headers,
                allow_redirects=False,
                proxy=env_proxy_for(url),
                timeout=aiohttp.ClientTimeout(total=CALL_TIMEOUT_SECONDS),
            ) as response:
                status = response.status
                raw = await _read_capped(response.content, cap)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
        raise ServerRefused(
            UNREACHABLE, f"the server could not be reached ({type(exc).__name__})"
        ) from None
    if 300 <= status < 400:
        raise ServerRefused(UNREACHABLE, "the server answered with a redirect", status=status)
    return status, raw


async def _read_capped(stream: aiohttp.StreamReader, cap: int) -> bytes:
    raw = await read_capped(stream, cap)
    if len(raw) > cap:
        raise ServerRefused(SERVER_ERROR, "the server's answer is too large")
    return raw


def _refused(status: int, payload: Any, operation: str) -> ServerRefused:
    code = payload.get("code") if isinstance(payload, dict) else None
    if status == 401:
        return ServerRefused(SIGNED_OUT, f"{operation}: the server refused the sign-in", status=401)
    if status == 403 and code == "member_disabled":
        return ServerRefused(SIGNED_OUT, f"{operation}: the account is disabled", status=403)
    if status >= 500 or not isinstance(code, str) or not code.isascii() or len(code) > 64:
        return ServerRefused(SERVER_ERROR, f"{operation} failed (HTTP {status})", status=status)
    return ServerRefused(code, f"{operation} refused ({code})", status=status)


def _image_type(data: bytes) -> Optional[str]:
    """The Content-Type of a logo by its bytes, or ``None`` for anything else."""
    fmt = sniff_format(data)
    if fmt is not None:
        return CONTENT_TYPE_BY_EXT["jpg" if fmt == "jpeg" else fmt]
    head = data[:1024].lstrip().lower()
    if head.startswith((b"<?xml", b"<svg")) and b"<svg" in head:
        # Only ever drawn by an <img>, where an SVG runs no script and loads
        # nothing, unlike the white-label store's files, which are served.
        return "image/svg+xml"
    return None


async def _logo(base: str, value: Any) -> Optional[str]:
    """A logo address the dashboard can show, or ``None`` for the initial tile.

    An ``https://`` address is the browser's to load (the dashboard's CSP admits
    any https image). A path on the server is read here and handed over as a
    ``data:`` URL: the dashboard's CSP refuses an ``http`` image, a loopback
    trial server is ``http``, and this way the person's browser never needs to
    reach the server at all.
    """
    if not isinstance(value, str) or not value or len(value) > 2048:
        return None
    if value.startswith("https://"):
        return value
    if not value.startswith("/") or value.startswith("//"):
        return None
    try:
        status, raw = await _fetch(
            "GET",
            base + value,
            {"Accept": "image/*", "User-Agent": USER_AGENT},
            None,
            LOGO_MAX_BYTES,
        )
    except ServerRefused as exc:
        logger.info("private servers: logo -> %s", exc.code)
        return None
    content_type = _image_type(raw) if status == 200 else None
    if content_type is None:
        return None
    return f"data:{content_type};base64,{base64.b64encode(raw).decode('ascii')}"


async def fetch_info(url: str) -> ServerInfo:
    """``GET <url>/api/v1/info``: is this a Private Shared Crews server, and what is it called."""
    status, payload = await _request("GET", url + API_PREFIX + "/info")
    if status != 200 or not isinstance(payload, dict) or payload.get("api_version") != 1:
        raise ServerRefused(NOT_A_SERVER, "not a Private Shared Crews server", status=status)
    name = payload.get("product_name")
    if not isinstance(name, str) or not name.strip():
        name = urlsplit(url).hostname or url
    accent = payload.get("accent_color")
    providers = payload.get("providers")
    return ServerInfo(
        url=url,
        product_name=name.strip()[:64],
        accent_color=accent if isinstance(accent, str) and len(accent) == 7 else None,
        logo_url=await _logo(url, payload.get("logo_url")),
        providers=tuple(
            str(p.get("name"))[:64]
            for p in (providers if isinstance(providers, list) else [])[:20]
            if isinstance(p, dict) and isinstance(p.get("name"), str)
        ),
    )


@dataclass(frozen=True)
class ConnectedToken:
    secret: str
    token_id: str
    member_name: str
    member_email: str

    def __repr__(self) -> str:
        return f"ConnectedToken(token_id={self.token_id!r})"


async def exchange_code(url: str, code: str, verifier: str, redirect_uri: str) -> ConnectedToken:
    """``POST /api/v1/connect/token``: the approved code and its verifier for a member token."""
    status, payload = await _request(
        "POST",
        url + API_PREFIX + "/connect/token",
        body={"code": code, "code_verifier": verifier, "redirect_uri": redirect_uri},
    )
    if status != 200:
        raise _refused(status, payload, "connect")
    token = payload.get("token") if isinstance(payload, dict) else None
    member = payload.get("member") if isinstance(payload, dict) else None
    secret = payload.get("secret") if isinstance(payload, dict) else None
    if (
        not isinstance(secret, str)
        or not secret.startswith("pcs_pat_")
        or not isinstance(token, dict)
        or not isinstance(token.get("id"), str)
    ):
        raise ServerRefused(SERVER_ERROR, "the connect answer is missing a field", status=status)
    member = member if isinstance(member, dict) else {}
    return ConnectedToken(
        secret=secret,
        token_id=token["id"],
        member_name=str(member.get("name") or "")[:128],
        member_email=str(member.get("email") or "")[:254],
    )


async def list_crews(url: str, token: str) -> list[dict[str, Any]]:
    """``GET /api/v1/crews``: the Crews the person owns and those shared with them."""
    status, payload = await _request("GET", url + API_PREFIX + "/crews", token=token)
    if status != 200:
        raise _refused(status, payload, "list")
    crews = payload.get("crews") if isinstance(payload, dict) else None
    if not isinstance(crews, list):
        raise ServerRefused(SERVER_ERROR, "the Crew list is not a list", status=status)
    return [c for c in crews if isinstance(c, dict)]


async def open_crew(url: str, token: str, crew_id: str) -> str:
    """``POST /api/v1/crews/{id}/open``: a one-time link that opens the Crew in a browser."""
    status, payload = await _request(
        "POST", url + API_PREFIX + f"/crews/{quote(crew_id, safe='')}/open", token=token, body={}
    )
    if status != 200:
        raise _refused(status, payload, "open")
    link = payload.get("url") if isinstance(payload, dict) else None
    if not isinstance(link, str) or not link.startswith(("https://", "http://")):
        raise ServerRefused(SERVER_ERROR, "the open answer has no link", status=status)
    return link


async def revoke_token(url: str, token: str, token_id: str) -> None:
    """``DELETE /api/v1/tokens/{id}``: the token revokes itself. Raises on failure."""
    status, payload = await _request(
        "DELETE", url + API_PREFIX + f"/tokens/{quote(token_id, safe='')}", token=token
    )
    if status not in (204, 404):
        raise _refused(status, payload, "revoke")
