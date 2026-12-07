"""The caller and the server: ``/info``, ``/me``, ``/profiles``, ``/directory``, ``/tokens``.

``GET /api/v1/info`` is the public call a sign-in page or an embedding console
needs before anyone signs in: the product's name and look, the sign-in
providers, whether password, developer sign-in and the hosted portal are on,
and whether the server still needs its first administrator. Every branding
field in it is cosmetic; ``kirocrew private-crews join`` seeds each hosted
Crew's ``dashboard.white_label`` from the same answer. Nothing that decides
access (the embedding origins among them) is ever part of it.

A member API token (``pcs_pat_...``) is shown once, when it is made, and stored
as a digest only. Making one needs a browser session: a token that could mint
tokens would turn one leak into a permanent one.
"""

from __future__ import annotations

from typing import Any

from aiohttp import web

from kiro_crew.private_crews import ids
from kiro_crew.private_crews.api_common import (
    ApiError,
    auth_kind_of,
    call,
    ctx_of,
    json_ok,
    member_of,
    not_found,
    query_int,
    query_text,
    read_body,
)
from kiro_crew.private_crews.api_crews import NAME_SCHEMA, person
from kiro_crew.private_crews.config import ServerConfig
from kiro_crew.private_crews.store import WebSession
from kiro_crew.private_crews.web_auth import SESSION_KEY

API_VERSION = 1
MAX_TOKENS_PER_MEMBER = 50
MAX_TOKEN_DAYS = 365
DIRECTORY_LIMIT = 20

CREATE_TOKEN_BODY: dict[str, Any] = {
    "type": "object",
    "required": ["name"],
    "additionalProperties": False,
    "properties": {
        "name": NAME_SCHEMA,
        "expires_in_days": {
            "type": "integer",
            "minimum": 1,
            "maximum": MAX_TOKEN_DAYS,
            "description": "Days until the token stops working; it never expires when left out.",
        },
    },
}


def info_fields(config: ServerConfig) -> dict[str, Any]:
    """``/info`` without the setup state: what a client shows for this server."""
    branding = config.branding
    return {
        "api_version": API_VERSION,
        "product_name": branding.product_name,
        "accent_color": branding.accent_color or None,
        "logo_url": branding.logo_url or None,
        "short_name": branding.short_name or None,
        "brand_accent": branding.brand_accent,
        "lock_theme": branding.lock_theme,
        "hidden_surfaces": list(branding.hidden_surfaces),
        "support_url": branding.support_url or None,
        "show_powered_by": branding.show_powered_by,
        "mascot": branding.mascot,
        "public_url": config.public_url,
        "providers": [{"id": p.id, "name": p.name} for p in config.auth.providers],
        "dev_login": config.auth.dev_login,
        "local_login": config.auth.local_login,
        "hosted_ui": config.hosted_ui,
    }


async def info(request: web.Request) -> web.Response:
    from kiro_crew.private_crews.setup import state_of

    ctx = ctx_of(request)
    fields = info_fields(ctx.config)
    fields["setup_required"] = await state_of(ctx).needed(ctx)
    return json_ok(fields)


async def me(request: web.Request) -> web.Response:
    member = member_of(request)
    session = request.get(SESSION_KEY)
    return json_ok(
        {
            "member": member.to_public(),
            "auth": auth_kind_of(request),
            "csrf": session.csrf if isinstance(session, WebSession) else None,
        }
    )


async def profiles(request: web.Request) -> web.Response:
    config = ctx_of(request).config
    return json_ok(
        {
            "profiles": [
                {
                    "id": p.id,
                    "name": p.name,
                    "backend": p.backend,
                    "cpu": p.cpu or None,
                    "memory": p.memory or None,
                    "disk": p.disk or None,
                    "idle_stop_minutes": p.idle_stop_minutes,
                    "default": p.id == config.default_profile,
                }
                for p in config.profiles
            ],
            "default_profile": config.default_profile or None,
        }
    )


async def directory(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    query = query_text(request, "q")
    limit = query_int(request, "limit", DIRECTORY_LIMIT, 1, 100)
    found = await call(
        ctx, ctx.store.members, query=query, limit=limit + 1, verified_email_only=True
    )
    people = [person(m) for m in found if m.is_active and m.id != member.id][:limit]
    groups = await call(ctx, ctx.store.groups, query=query, limit=limit)
    return json_ok({"members": people, "groups": groups})


# -- tokens ----------------------------------------------------------------------------


async def list_tokens(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    tokens = await call(ctx, ctx.store.api_tokens, member.id)
    return json_ok({"tokens": [t.to_public() for t in tokens]})


async def create_token(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    body = await read_body(request, CREATE_TOKEN_BODY)
    existing = await call(ctx, ctx.store.api_tokens, member.id)
    if len(existing) >= MAX_TOKENS_PER_MEMBER:
        raise ApiError(
            409, "token_limit", f"Each person may hold at most {MAX_TOKENS_PER_MEMBER} tokens."
        )
    days = body.get("expires_in_days")
    token, secret = await call(
        ctx, ctx.store.create_api_token, member.id, body["name"], ttl=days * 86400 if days else 0
    )
    await call(ctx, ctx.audit, member, "token.create", token.id, expires_in_days=days)
    return json_ok({"token": token.to_public(), "secret": secret}, created=True)


async def delete_token(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    token_id = request.match_info.get("token_id", "")
    deleted = ids.TOKEN_ID_RE.fullmatch(token_id) and await call(
        ctx, ctx.store.delete_api_token, member.id, token_id
    )
    if not deleted:
        raise not_found("token")
    await call(ctx, ctx.audit, member, "token.delete", token_id)
    return web.Response(status=204)
