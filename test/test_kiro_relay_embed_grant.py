"""A relayed request whose verified Kiro access token carries an embed grant.

A Crew hosted by a Private Shared Crews server is opened in a console's iframe
through the relay. The relay's access token then carries ``embed_origin`` and
``embed_components``: the relay client reads them only from a token that verified,
stamps them beside the caller, and token auth narrows the request with them exactly
as it narrows a dashboard embed token, honoring them only while this Crew's own
``dashboard.embedding`` allows the origin. A token without them behaves as before.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_kiro_relay_caller_identity import OWNER, _personal
from test_relay_client_access_token import TEAM, TEAMMATE, _Issuer, _verifier
from token_auth_helpers import clear_nonces  # noqa: F401 -- the autouse fixture registers by import

from kiro_crew.config.sections_embedding import EmbeddingConfig
from kiro_crew.dashboard.kiro_relay.caller import RELAY_EMBED_HEADER
from kiro_crew.dashboard.kiro_relay.ingress import (
    RELAY_INGRESS_APP_KEY,
    RelayIngress,
    relay_ingress_middleware,
)
from kiro_crew.dashboard.relay_headers import relay_header_strip_middleware
from kiro_crew.dashboard.server_internal_paths import _STRICT_INTERNAL_API_PATHS
from kiro_crew.dashboard.token_auth import token_auth_middleware
from kiro_crew.embedding import policy
from kiro_crew.embedding.routes import api_embed_context
from kiro_crew.relay_client.access_token import AccessTokenRefused, EmbedGrant
from kiro_crew.relay_client.ingress import LoopbackIngress

CONSOLE = "https://console.example.com"
GRANT = EmbedGrant(CONSOLE, ("chat", "sessions"))


# -- the token -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_verified_token_yields_its_embed_grant() -> None:
    issuer = _Issuer()
    token = issuer.token(embed_origin=CONSOLE, embed_components="chat,sessions")
    access = await _verifier(issuer).verify_access(token, scope=TEAM, user=TEAMMATE)
    assert (access.user, access.embed) == (TEAMMATE, GRANT)


@pytest.mark.asyncio
async def test_a_token_without_a_grant_has_none() -> None:
    issuer = _Issuer()
    access = await _verifier(issuer).verify_access(issuer.token(), scope=TEAM, user=TEAMMATE)
    assert access.embed is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "claims",
    [
        {"embed_origin": CONSOLE},
        {"embed_components": "chat"},
        {"embed_origin": "HTTPS://CONSOLE.EXAMPLE.COM", "embed_components": "chat"},
        {"embed_origin": "https://*.example.com", "embed_components": "chat"},
        {"embed_origin": CONSOLE, "embed_components": "chat,terminal"},
        {"embed_origin": CONSOLE, "embed_components": "chat,chat"},
        {"embed_origin": CONSOLE, "embed_components": ""},
        {"embed_origin": CONSOLE, "embed_components": ["chat"]},
    ],
)
async def test_a_malformed_grant_refuses_the_token(claims: dict[str, Any]) -> None:
    issuer = _Issuer()
    with pytest.raises(AccessTokenRefused) as refused:
        await _verifier(issuer).verify_access(issuer.token(**claims), scope=TEAM, user=TEAMMATE)
    assert refused.value.code == "embed"


def test_the_stamped_form_round_trips_and_rejects_anything_else() -> None:
    assert EmbedGrant.from_header(GRANT.header_value()) == GRANT
    for bad in ("", CONSOLE, f"{CONSOLE} chat,admin", "chat " + CONSOLE, None):
        assert EmbedGrant.from_header(bad) is None


# -- the stamp ---------------------------------------------------------------------------


def test_the_grant_is_stamped_beside_the_caller_and_never_copied_from_the_client() -> None:
    gateway = _personal()
    ingress = LoopbackIngress("127.0.0.1", 9, gateway=gateway, max_ws_message_bytes=1)
    forged = [(RELAY_EMBED_HEADER, "https://evil.example.com chat")]
    plain = ingress._stamped(forged, OWNER)
    assert RELAY_EMBED_HEADER not in plain
    stamped = ingress._stamped(forged, OWNER, embed=GRANT)
    assert stamped.getall(RELAY_EMBED_HEADER) == [GRANT.header_value()]


# -- token auth ----------------------------------------------------------------------------


def _embedding(monkeypatch: pytest.MonkeyPatch, **over: Any) -> None:
    cfg = EmbeddingConfig(**{"enabled": True, "allowed_origins": [CONSOLE], **over})
    monkeypatch.setattr(policy, "live_embedding", lambda: cfg)


def _app(ingress: RelayIngress) -> web.Application:
    """The relay layers and token auth in the gateway chain's order."""
    app = web.Application(
        middlewares=[
            relay_ingress_middleware(strict_internal_paths=_STRICT_INTERNAL_API_PATHS),
            relay_header_strip_middleware,
            token_auth_middleware(port=5476, mixed_internal_paths=frozenset()),
        ]
    )
    app["state"] = SimpleNamespace(owner_id="")
    app["allowed_origins"] = set()
    app[RELAY_INGRESS_APP_KEY] = ingress
    app.router.add_get("/api/embed/context", api_embed_context)
    app.router.add_route("*", "/{tail:.*}", _seen)
    return app


async def _get(path: str, embed: EmbedGrant | None, **extra: str) -> tuple[int, Any, Any]:
    ingress = _personal()
    app = _app(ingress)
    async with TestClient(TestServer(app)) as client:
        headers = ingress.stamp_headers(list(extra.items()), relay_user=OWNER, relay_embed=embed)
        resp = await client.get(path, headers=headers, allow_redirects=False)
        body = await resp.json() if resp.content_type == "application/json" else None
        return resp.status, body, resp.headers


async def _seen(request: web.Request) -> web.Response:
    claims = policy.request_claims(request)
    return web.json_response(
        {
            "user": request.get("user"),
            "origin": claims.origin if claims else None,
            "frame": policy.frame_origin(request),
            "components": request.get(policy.LIVE_COMPONENTS_KEY),
        }
    )


@pytest.mark.asyncio
async def test_an_allowed_grant_makes_the_request_embedded(monkeypatch: pytest.MonkeyPatch) -> None:
    _embedding(monkeypatch, components=["chat"])
    status, body, _ = await _get("/api/status", GRANT)
    assert status == 200
    assert body["origin"] == CONSOLE and body["frame"] == CONSOLE
    assert body["components"] == ["chat"]
    assert body["user"] == "local-app"


@pytest.mark.asyncio
async def test_the_frame_learns_its_console_from_the_embed_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _embedding(monkeypatch)
    status, body, _ = await _get("/api/embed/context", GRANT)
    assert status == 200
    assert body["embedded"] is True and body["origin"] == CONSOLE
    assert body["components"] == list(GRANT.components)
    assert body["principal"] is None and body["expires_at"] is None


@pytest.mark.asyncio
async def test_no_grant_is_exactly_the_ordinary_relayed_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _embedding(monkeypatch)
    status, body, _ = await _get("/api/white-label", None)
    assert status == 200
    assert body == {"user": "local-app", "origin": None, "frame": "", "components": None}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "over",
    [
        {"enabled": False},
        {"allowed_origins": ["https://other.example.com"]},
        {"components": ["projects"]},
    ],
)
async def test_a_grant_this_crew_does_not_allow_ends_the_request(
    monkeypatch: pytest.MonkeyPatch, over: dict[str, Any]
) -> None:
    _embedding(monkeypatch, **over)
    status, body, _ = await _get("/api/status", GRANT)
    assert status == 403 and body["code"] == "embed_revoked"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/white-label", "/api/embedding", "/api/embed/hosts"])
async def test_a_grant_keeps_the_owner_off_the_owner_admin_surface(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    _embedding(monkeypatch)
    status, body, _ = await _get(path, GRANT)
    assert status == 403 and body["code"] == "embed_scope"


@pytest.mark.asyncio
async def test_a_stray_page_load_lands_on_the_first_component(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _embedding(monkeypatch)
    status, _, headers = await _get("/settings", GRANT, Accept="text/html")
    assert status == 302 and headers["Location"].endswith("/embed/chat")


@pytest.mark.asyncio
async def test_an_unreadable_stamped_grant_is_refused_not_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _embedding(monkeypatch)
    ingress = _personal()
    app = _app(ingress)
    async with TestClient(TestServer(app)) as client:
        headers = ingress.stamp_headers([], relay_user=OWNER)
        headers[RELAY_EMBED_HEADER] = f"{CONSOLE} chat,admin"
        resp = await client.get("/api/status", headers=headers)
        body = await resp.json()
    assert resp.status == 400 and body["code"] == "relay_embed_invalid"
