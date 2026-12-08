"""A hosted Crew owner's limited sign-in of an agent harness, from Settings > Agent Harness.

For a harness that declares a ``limited_token`` sign-in (Claude Code) on a hosted
Crew that offers it (``hosted_limited_token.offered``):

* ``GET /api/harness-limited-login/{backend}``: ``available``, whether a token is
  ``stored``, whether the Crew is a ``team`` one, whether this caller
  ``may_sign_in``, whether the Crew can run the mint command
  (``setup_supported``), and the owner's open ``flow`` (its state, the address to
  open, a refusal). Never the token.
* ``POST .../start`` ``{"confirm_team"}``: runs the harness's mint command
  (``hosted_limited_token_flow``) and answers the authorization address.
* ``POST .../code`` ``{"code"}``: pastes the code the page showed, and keeps the
  token the command prints in the vault.
* ``POST .../token`` ``{"token", "confirm_team"}``: keeps a token the owner minted
  on their own machine. Only one that reads as the command's own is taken.
* ``POST .../cancel``: stops an open flow.
* ``DELETE ...``: removes the token from the vault (sign-out). The token itself
  stays valid until it expires or its owner revokes it with the vendor; the card
  says so.

Only the Crew's owner (``hosted_sign_in.sign_in_refusal`` through the relay, the
machine owner otherwise); a teammate reads the status and is refused the rest
with 403 ``sign_in_owner_only``. On a team Crew the owner confirms the warning
that teammates' agents can read the token (``confirm_team``) before a token is
minted or kept. Every write is an audit row without the value.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional

from aiohttp import web

from kiro_crew import hosted_limited_token, hosted_limited_token_flow
from kiro_crew.agent_sdk.host_auth import LimitedTokenSignIn
from kiro_crew.dashboard.handlers.harness_keys import audit_request
from kiro_crew.hosted_limited_token_flow import FlowError, SetupTokenFlow
from kiro_crew.hosted_sign_in import (
    CODE_OWNER_ONLY,
    Hosting,
    hosting,
    may_manage_sign_in,
    sign_in_refusal,
)

logger = logging.getLogger(__name__)

Flows = Dict[str, SetupTokenFlow]
FLOWS_KEY = web.AppKey("harness_limited_login_flows", dict)

CODE_UNAVAILABLE = "limited_login_unavailable"
CODE_TEAM_UNCONFIRMED = "team_warning_unconfirmed"
CODE_INVALID_TOKEN = "limited_login_invalid_token"
CODE_VAULT = "vault_write_failed"


def _error(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


def _flows(request: web.Request) -> Flows:
    flows: Optional[Flows] = request.app.get(FLOWS_KEY)
    if flows is None:
        raise web.HTTPInternalServerError(text="limited login flows are not set up")
    return flows


def _offer(request: web.Request) -> tuple[Optional[Hosting], Optional[LimitedTokenSignIn]]:
    host = hosting()
    return host, hosted_limited_token.offered(request.match_info.get("backend", ""), host)


def _owner_refusal(request: web.Request) -> Optional[web.Response]:
    refusal = sign_in_refusal(request)
    if refusal is not None:
        return _error(refusal.status, refusal.code, refusal.message)
    if not may_manage_sign_in(request):
        return _error(403, CODE_OWNER_ONLY, "Only this Crew's owner can sign its agent in.")
    return None


async def _body(request: web.Request) -> Dict[str, Any]:
    try:
        body = await request.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _unconfirmed(host: Hosting, body: Dict[str, Any]) -> Optional[web.Response]:
    """On a team Crew, the owner has to have confirmed the teammate warning."""
    if host.personal or body.get("confirm_team") is True:
        return None
    return _error(
        400,
        CODE_TEAM_UNCONFIRMED,
        "Confirm that teammates' agents on this Crew can use the token before signing in.",
    )


async def _close_flow(flows: Flows, backend: str) -> None:
    flow = flows.pop(backend, None)
    if flow is not None:
        await flow.close()


async def _live_flow(flows: Flows, backend: str) -> Optional[SetupTokenFlow]:
    """The open flow for *backend*, closed and dropped once it has expired."""
    flow = flows.get(backend)
    if flow is not None and flow.expired():
        await _close_flow(flows, backend)
        return None
    return flow


async def _keep(
    request: web.Request, sign_in: LimitedTokenSignIn, token: str, op: str
) -> web.Response:
    try:
        await asyncio.to_thread(hosted_limited_token.store, sign_in, token)
    except OSError as exc:
        logger.warning("limited login not stored: %s", type(exc).__name__)
        await audit_request(request, op, "failed", CODE_VAULT)
        return _error(500, CODE_VAULT, "Could not save to the vault.")
    await audit_request(request, op, "success")
    return web.json_response({"ok": True, "stored": True})


async def api_limited_login_status(request: web.Request) -> web.Response:
    """GET /api/harness-limited-login/{backend}."""
    host, sign_in = _offer(request)
    if host is None or sign_in is None:
        return web.json_response({"available": False})
    try:
        stored = await asyncio.to_thread(hosted_limited_token.is_stored, sign_in)
    except (OSError, ValueError):
        return _error(500, "vault_unreadable", "The vault could not be read.")
    may = _owner_refusal(request) is None
    out: Dict[str, Any] = {
        "available": True,
        "stored": stored,
        "team": not host.personal,
        "may_sign_in": may,
        "setup_supported": hosted_limited_token_flow.supported(),
    }
    if may:
        flow = await _live_flow(_flows(request), request.match_info["backend"])
        if flow is not None:
            out["flow"] = flow.view()
    return web.json_response(out)


async def _guarded(request: web.Request, op: str) -> tuple[Any, Any, Any]:
    """(host, sign_in, refusal response): the offer and the owner check every write runs."""
    host, sign_in = _offer(request)
    if host is None or sign_in is None:
        return None, None, _error(404, CODE_UNAVAILABLE, "This Crew doesn't offer that sign-in.")
    denied = _owner_refusal(request)
    if denied is not None:
        await audit_request(request, op, "denied", CODE_OWNER_ONLY)
        return None, None, denied
    return host, sign_in, None


async def api_limited_login_start(request: web.Request) -> web.Response:
    """POST /api/harness-limited-login/{backend}/start."""
    host, sign_in, denied = await _guarded(request, "harness_limited_login.start")
    if denied is not None:
        return denied
    unconfirmed = _unconfirmed(host, await _body(request))
    if unconfirmed is not None:
        return unconfirmed
    backend = request.match_info["backend"]
    flows = _flows(request)
    await _close_flow(flows, backend)
    flow = SetupTokenFlow(backend, sign_in)
    flows[backend] = flow
    try:
        url = await flow.start()
    except FlowError as exc:
        flows.pop(backend, None)
        await audit_request(request, "harness_limited_login.start", "failed", exc.code)
        return _error(502, exc.code, exc.message)
    await audit_request(request, "harness_limited_login.start", "success")
    return web.json_response({"flow": flow.view(), "url": url})


async def api_limited_login_code(request: web.Request) -> web.Response:
    """POST /api/harness-limited-login/{backend}/code."""
    op = "harness_limited_login.code"
    host, sign_in, denied = await _guarded(request, op)
    if denied is not None:
        return denied
    backend = request.match_info["backend"]
    flows = _flows(request)
    flow = await _live_flow(flows, backend)
    if flow is None:
        return _error(409, "limited_login_not_started", "Start the sign-in again.")
    code = (await _body(request)).get("code")
    try:
        token = await flow.submit_code(code.strip() if isinstance(code, str) else "")
    except FlowError as exc:
        if exc.code != "limited_login_invalid_code":
            flows.pop(backend, None)
        await audit_request(request, op, "failed", exc.code)
        return _error(
            400 if exc.code == "limited_login_invalid_code" else 502, exc.code, exc.message
        )
    flows.pop(backend, None)
    if not hosted_limited_token.well_formed(sign_in, token):
        await audit_request(request, op, "failed", CODE_INVALID_TOKEN)
        return _error(502, CODE_INVALID_TOKEN, "The sign-in printed something that isn't a token.")
    return await _keep(request, sign_in, token, op)


async def api_limited_login_token(request: web.Request) -> web.Response:
    """POST /api/harness-limited-login/{backend}/token: keep a token pasted in."""
    op = "harness_limited_login.token"
    host, sign_in, denied = await _guarded(request, op)
    if denied is not None:
        return denied
    body = await _body(request)
    unconfirmed = _unconfirmed(host, body)
    if unconfirmed is not None:
        return unconfirmed
    token = body.get("token")
    token = token.strip() if isinstance(token, str) else ""
    if not hosted_limited_token.well_formed(sign_in, token):
        await audit_request(request, op, "denied", CODE_INVALID_TOKEN)
        return _error(
            400,
            CODE_INVALID_TOKEN,
            f"That isn't a token from {' '.join(sign_in.command)}: it starts with "
            f"{sign_in.token_prefix}.",
        )
    await _close_flow(_flows(request), request.match_info["backend"])
    return await _keep(request, sign_in, token, op)


async def api_limited_login_cancel(request: web.Request) -> web.Response:
    """POST /api/harness-limited-login/{backend}/cancel."""
    _host, _sign_in, denied = await _guarded(request, "harness_limited_login.cancel")
    if denied is not None:
        return denied
    await _close_flow(_flows(request), request.match_info["backend"])
    return web.json_response({"ok": True})


async def api_limited_login_sign_out(request: web.Request) -> web.Response:
    """DELETE /api/harness-limited-login/{backend}: forget the token here."""
    op = "harness_limited_login.sign_out"
    _host, sign_in, denied = await _guarded(request, op)
    if denied is not None:
        return denied
    await _close_flow(_flows(request), request.match_info["backend"])
    try:
        await asyncio.to_thread(hosted_limited_token.forget, sign_in)
    except OSError as exc:
        logger.warning("limited login not removed: %s", type(exc).__name__)
        await audit_request(request, op, "failed", CODE_VAULT)
        return _error(500, CODE_VAULT, "Could not remove it from the vault.")
    await audit_request(request, op, "success")
    return web.json_response({"ok": True, "stored": False})


async def _close_all(app: web.Application) -> None:
    flows: Flows = app.get(FLOWS_KEY) or {}
    for backend in list(flows):
        await _close_flow(flows, backend)


def setup_harness_limited_login_routes(app: web.Application) -> None:
    app[FLOWS_KEY] = {}
    app.on_cleanup.append(_close_all)
    base = "/api/harness-limited-login/{backend}"
    app.router.add_get(base, api_limited_login_status)
    app.router.add_delete(base, api_limited_login_sign_out)
    app.router.add_post(base + "/start", api_limited_login_start)
    app.router.add_post(base + "/code", api_limited_login_code)
    app.router.add_post(base + "/token", api_limited_login_token)
    app.router.add_post(base + "/cancel", api_limited_login_cancel)
