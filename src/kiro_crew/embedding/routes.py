"""The Embedding HTTP routes.

Owner administration (host owner only, never a teammate, never an embedded
session -- ``embedding.scope`` refuses those first):

* ``GET`` / ``PUT /api/embedding`` -- the ``dashboard.embedding`` section;
* ``GET`` / ``POST /api/embed/hosts``, ``DELETE /api/embed/hosts/{id}`` -- host keys;
* ``POST /api/embed/tokens`` -- mint, also reachable server-to-server with a host
  key in ``Authorization: Bearer kce_...`` (the middleware lets that one form
  through without a cookie or ``Origin``, and this handler verifies the key).

Any authenticated caller:

* ``GET /api/embed/catalog`` -- the component catalogue and what is enabled;
* ``GET /api/embed/context`` -- the embed claims of the caller's own session.

Registered by ``dashboard/routes/embedding.py``, which spells each path. Spec:
``docs/system-specs/modules/embedding.md``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew.config.sections_embedding import (
    EmbeddingConfig,
    EmbeddingConfigError,
    embedding_config_dict,
    validate_embedding_update,
)
from kiro_crew.embedding import policy as _policy
from kiro_crew.embedding.catalog import PROTOCOL, catalog_entries, enabled_components
from kiro_crew.embedding.hosts import (
    HostStoreError,
    HostStoreUnreadable,
    HostValidationError,
    add_host,
    list_hosts,
    remove_host,
    verify_key,
)
from kiro_crew.embedding.mint import MintError, embed_url, mint_token, parse_mint_body

logger = logging.getLogger(__name__)

#: Largest JSON body an embedding route reads.
_MAX_BODY_BYTES = 16 * 1024


def _sel(
    request: web.Request, operation: str, outcome: str, resources: str = "", caller: str = ""
) -> None:
    try:
        from kiro_crew.sel import sel as _sel_fn

        _sel_fn().log_api_access(
            caller=caller or str(request.get("user") or "unknown"),
            operation=operation,
            outcome=outcome,
            source="embedding",
            resources=resources[:200],
        )
    except Exception:  # pragma: no cover - audit must never change the outcome
        logger.debug("embedding SEL audit failed", exc_info=True)


async def _owner_gate(request: web.Request, operation: str) -> web.Response | None:
    """``None`` for the machine owner's own dashboard session; a 403 for anyone else."""
    from kiro_crew.dashboard.handlers._shared_access import require_owner_dashboard_request
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, operation)
    if denied is not None:
        return denied
    if not is_host_owner_dashboard_request(request):
        _sel(request, operation, "denied", "teammate")
        return web.json_response(
            {"error": "Only the owner can manage embedding.", "code": "owner_only"}, status=403
        )
    return None


async def _json_body(request: web.Request) -> Any:
    """The parsed JSON body; raises a 400 response for an unreadable one."""
    if request.content_length is not None and request.content_length > _MAX_BODY_BYTES:
        raise web.HTTPRequestEntityTooLarge(
            max_size=_MAX_BODY_BYTES, actual_size=request.content_length
        )
    try:
        return await request.json()
    except (LookupError, RecursionError, ValueError):
        raise web.HTTPBadRequest(
            text='{"error": "invalid JSON", "code": "invalid_json"}',
            content_type="application/json",
        ) from None


async def _load_embedding() -> EmbeddingConfig:
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    return cfg.dashboard.embedding


def _embedding_payload(cfg: EmbeddingConfig) -> dict[str, Any]:
    return {
        "config": embedding_config_dict(cfg),
        "protocol": PROTOCOL,
        "components": catalog_entries(cfg.enabled, cfg.components),
    }


# ── Any authenticated caller ──


async def api_embed_catalog(request: web.Request) -> web.Response:
    """GET /api/embed/catalog -- the catalogue and which components are enabled."""
    cfg = _policy.live_embedding()
    return web.json_response(
        {
            "enabled": cfg.enabled,
            "protocol": PROTOCOL,
            "components": catalog_entries(cfg.enabled, cfg.components),
        }
    )


async def api_embed_context(request: web.Request) -> web.Response:
    """GET /api/embed/context -- what the caller's own session is embedded as."""
    cfg = _policy.live_embedding()
    claims = _policy.request_claims(request)
    if claims is None:
        return web.json_response(
            {
                "embedded": False,
                "origin": None,
                "components": enabled_components(cfg.components) if cfg.enabled else [],
                "expires_at": None,
                "allow_theme_overrides": cfg.allow_theme_overrides,
                "principal": None,
                "protocol": PROTOCOL,
            }
        )
    components = request.get(_policy.LIVE_COMPONENTS_KEY) or list(claims.components)
    return web.json_response(
        {
            "embedded": True,
            "origin": claims.origin,
            "components": list(components),
            "expires_at": int(claims.session_exp) if claims.session_exp else None,
            "allow_theme_overrides": cfg.allow_theme_overrides,
            "principal": claims.principal,
            "protocol": PROTOCOL,
        }
    )


# ── Mint ──


def _public_base(request: web.Request) -> str:
    """The browser-facing base URL an ``embed_url`` starts with.

    ``dashboard.url`` when set (its origin and sub-path), else the scheme and
    ``Host`` this request arrived with. A host backend calling over an internal
    address should have ``dashboard.url`` set, or its URLs name that address.
    """
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.origin import is_https_request
    from kiro_crew.dashboard.urls import dashboard_origin, dashboard_path_prefix

    url = live.current(KiroCrewConfig(), log_prefix="embedding").dashboard.url or ""
    origin = dashboard_origin(url)
    if origin:
        return origin + dashboard_path_prefix(url)
    scheme = "https" if is_https_request(request) else "http"
    return f"{scheme}://{request.host}"


def _owner_subject(request: web.Request) -> str:
    """The subject a host-key mint signs for: the owner, as ``/api/token/local`` does."""
    state = request.app.get("state")
    return str(getattr(state, "owner_id", "") or "") or "local-app"


async def api_embed_tokens(request: web.Request) -> web.Response:
    """POST /api/embed/tokens -- mint an embed token.

    With ``Authorization: Bearer kce_...`` the caller is that host's backend;
    otherwise it is the owner's dashboard session (``embed.tokens.mint``).
    """
    host = None
    bearer = _policy.host_key_bearer(request)
    if bearer:
        host = await asyncio.to_thread(verify_key, bearer)
        if host is None:
            _sel(request, "embed.tokens.mint", "denied", "invalid host key", caller="embed-host")
            return web.json_response(
                {"error": "invalid_host_key", "code": "invalid_host_key"},
                status=401,
                headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
            )
        subject = _owner_subject(request)
        caller = f"embed-host:{host.id}"
    else:
        denied = await _owner_gate(request, "embed.tokens.mint")
        if denied is not None:
            return denied
        subject = str(request.get("user") or "")
        caller = subject
    body = await _json_body(request)
    try:
        mint = parse_mint_body(body, _policy.live_embedding(), host)
    except MintError as exc:
        _sel(request, "embed.tokens.mint", "denied", exc.code, caller=caller)
        return web.json_response(
            {"error": exc.code, "code": exc.code, "message": str(exc), "field": exc.field or None},
            status=exc.status,
        )
    token, expires_at = await asyncio.to_thread(
        mint_token, subject, mint, host.id if host is not None else ""
    )
    _sel(
        request,
        "embed.tokens.mint",
        "ok",
        f"origin={mint.origin} components={','.join(mint.components)}",
        caller=caller,
    )
    return web.json_response(
        {
            "token": token,
            "expires_at": expires_at,
            "embed_url": embed_url(_public_base(request), mint, token),
        }
    )


# ── Hosts ──


def _store_error(exc: HostStoreError) -> web.Response:
    if isinstance(exc, HostValidationError):
        return web.json_response(
            {"error": str(exc), "code": "invalid_host", "field": exc.field}, status=400
        )
    status = 503 if isinstance(exc, HostStoreUnreadable) else 500
    return web.json_response({"error": str(exc), "code": "host_store_unavailable"}, status=status)


async def api_embed_hosts(request: web.Request) -> web.Response:
    """GET /api/embed/hosts lists hosts; POST adds one and returns its key once."""
    if request.method == "GET":
        denied = await _owner_gate(request, "embed.hosts.read")
        if denied is not None:
            return denied
        try:
            hosts = await asyncio.to_thread(list_hosts)
        except HostStoreError as exc:
            return _store_error(exc)
        return web.json_response({"hosts": [h.public() for h in hosts]})
    denied = await _owner_gate(request, "embed.hosts.write")
    if denied is not None:
        return denied
    body = await _json_body(request)
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "The body must be a JSON object.", "code": "invalid_body"}, status=400
        )
    try:
        record, key = await asyncio.to_thread(add_host, body.get("name"), body.get("origins"))
    except HostStoreError as exc:
        return _store_error(exc)
    _sel(request, "embed.hosts.write", "ok", f"add {record.id}")
    return web.json_response({"host": record.public(), "key": key}, status=201)


async def api_embed_host_delete(request: web.Request) -> web.Response:
    """DELETE /api/embed/hosts/{id} -- remove a host; its key and sessions end."""
    denied = await _owner_gate(request, "embed.hosts.write")
    if denied is not None:
        return denied
    host_id = request.match_info.get("id", "")
    try:
        removed = await asyncio.to_thread(remove_host, host_id)
    except HostStoreError as exc:
        return _store_error(exc)
    if not removed:
        return web.json_response({"error": "No such host.", "code": "not_found"}, status=404)
    _sel(request, "embed.hosts.write", "ok", f"remove {host_id}")
    return web.json_response({"removed": True, "id": host_id})


# ── Configuration ──


async def api_embedding(request: web.Request) -> web.Response:
    """GET /api/embedding reads ``dashboard.embedding``; PUT changes part of it."""
    if request.method == "GET":
        denied = await _owner_gate(request, "embedding.read")
        if denied is not None:
            return denied
        return web.json_response(_embedding_payload(await _load_embedding()))
    denied = await _owner_gate(request, "embedding.write")
    if denied is not None:
        return denied
    body = await _json_body(request)
    try:
        updates = validate_embedding_update(body)
    except EmbeddingConfigError as exc:
        return web.json_response(
            {"error": str(exc), "code": "invalid_embedding", "field": exc.field}, status=400
        )
    if updates:
        refused = await _write_embedding(updates)
        if refused is not None:
            return refused
        _sel(request, "embedding.write", "ok", ",".join(sorted(updates)))
    return web.json_response(_embedding_payload(await _load_embedding()))


async def _write_embedding(updates: dict[str, Any]) -> web.Response | None:
    """Write *updates* into ``dashboard.embedding`` through the locked config writer."""
    from kiro_crew.config.loader import (
        ConfigReadError,
        ConfigWriteRefused,
        coerce_dict_section,
        config_path,
        update_config_locked,
    )
    from kiro_crew.dashboard.chat_utils import run_config_write

    def _apply(doc: dict) -> dict | None:
        dashboard = coerce_dict_section(doc, "dashboard")
        section = coerce_dict_section(dashboard, "embedding")
        changed = False
        for key, value in updates.items():
            if section.get(key) != value or key not in section:
                section[key] = value
                changed = True
        return doc if changed else None

    try:
        await run_config_write(update_config_locked, config_path(), mutate=_apply)
    except ConfigReadError:
        logger.warning("embedding PUT: config.json is unreadable", exc_info=True)
        return web.json_response(
            {"error": "failed to read config file", "code": "config_unreadable"}, status=500
        )
    except ConfigWriteRefused as exc:
        return web.json_response({"error": str(exc), "code": exc.code}, status=400)
    except OSError:
        logger.warning("embedding PUT: config.json write failed", exc_info=True)
        return web.json_response(
            {"error": "failed to write config file", "code": "config_write_failed"}, status=500
        )
    return None
