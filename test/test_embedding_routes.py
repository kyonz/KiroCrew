"""Embedding end to end through the real auth middleware, CSRF barrier and header layer.

Mint (owner session and host key), the link->session exchange carrying the embed
claims, framing and cookie attributes, live revocation, the owner-admin refusal,
the stray-navigation redirect, refresh rotation, and the owner routes.
Spec: ``docs/system-specs/modules/embedding.md``.
"""

from __future__ import annotations

from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from token_auth_helpers import _session_token, clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew.config.sections_embedding import EmbeddingConfig
from kiro_crew.embedding import hosts, policy
from kiro_crew.embedding.claims import parse_embed_claims, payload_of

ORIGIN = "https://console.acme.test"
#: Token lifetimes, in seconds. These size a signed token, never a wait.
_SESSION_TTL = 1800
_SHORT_TTL = 120
_LONG_TTL = 600
HTTPS = {"X-Forwarded-Proto": "https"}


@pytest.fixture
def embed_cfg(monkeypatch):
    holder = SimpleNamespace(
        cfg=EmbeddingConfig(
            enabled=True,
            allowed_origins=[ORIGIN],
            components=[],
            token_ttl_seconds=_SESSION_TTL,  # flake-ok: a token lifetime, not a wait
        )
    )
    monkeypatch.setattr(policy, "live_embedding", lambda: holder.cfg)
    return holder


def _app() -> web.Application:
    from kiro_crew.dashboard import server  # noqa: F401 -- binds the header layer's names
    from kiro_crew.dashboard.handlers.auth_refresh import api_auth_refresh
    from kiro_crew.dashboard.routes import embedding as embed_routes
    from kiro_crew.dashboard.server_runtime.security_headers import _apply_security_headers
    from kiro_crew.dashboard.server_runtime.security_middleware import _make_csrf_middleware
    from kiro_crew.dashboard.token_auth import token_auth_middleware

    @web.middleware
    async def headers(request: web.Request, handler):
        resp = await handler(request)
        _apply_security_headers(resp, request.app, request.path, request)
        return resp

    async def ok(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    async def shell(_request: web.Request) -> web.Response:
        return web.Response(text="<html>shell</html>", content_type="text/html")

    app = web.Application(
        middlewares=[headers, _make_csrf_middleware("dashboard_user"), token_auth_middleware()]
    )
    app["state"] = SimpleNamespace(owner_id="owner")
    app["port"] = 5476
    app["allowed_origins"] = set()
    embed_routes.register(app)
    app.router.add_post("/api/auth/refresh", api_auth_refresh)
    app.router.add_put("/api/config/theme", ok)
    app.router.add_get("/api/config/kirocrew", ok)
    app.router.add_get("/{tail:.*}", shell)
    return app


async def _client() -> TestClient:
    client = TestClient(TestServer(_app()), cookie_jar=aiohttp.DummyCookieJar())
    await client.start_server()
    return client


def _owner_cookie(client: TestClient) -> dict[str, str]:
    return {"Cookie": f"mc_token_{client.port}={_session_token('owner')}"}


def _set_cookies(resp) -> dict[str, SimpleNamespace]:
    """Each Set-Cookie's value by name. Parsed by hand: ``Partitioned`` is an
    attribute ``http.cookies`` only learns in Python 3.14."""
    out = {}
    for raw in resp.headers.getall("Set-Cookie", ()):
        name, _, rest = raw.partition("=")
        out[name.strip()] = SimpleNamespace(value=rest.split(";", 1)[0].strip('"'))
    return out


def _raw_set_cookie(resp, name: str) -> str:
    return next(c for c in resp.headers.getall("Set-Cookie", ()) if c.startswith(name + "="))


async def _mint(client: TestClient, **body) -> dict:
    body.setdefault("origin", ORIGIN)
    resp = await client.post("/api/embed/tokens", json=body, headers=_owner_cookie(client))
    assert resp.status == 200, await resp.text()
    return await resp.json()


async def _embedded_session(client: TestClient, *, https: bool = False, **body):
    minted = await _mint(client, **body)
    path = minted["embed_url"].split("://", 1)[1].split("/", 1)[1]
    resp = await client.get("/" + path, headers=HTTPS if https else {})
    assert resp.status == 200, await resp.text()
    cookies = _set_cookies(resp)
    return resp, cookies[f"mc_token_{client.port}"].value, cookies


# -- mint --


@pytest.mark.asyncio
async def test_the_owner_mints_a_token_and_its_url(embed_cfg) -> None:
    client = await _client()
    try:
        minted = await _mint(
            client, components=["sessions", "chat"], ttl_seconds=_SHORT_TTL
        )  # flake-ok: a token lifetime, not a wait
        assert minted["embed_url"].startswith(f"http://127.0.0.1:{client.port}/embed/sessions?")
        claims = parse_embed_claims(payload_of(minted["token"]))
        assert claims is not None and claims.components == ("sessions", "chat")
        assert claims.host == ""
        assert minted["expires_at"] == int(claims.session_exp)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_mint_is_refused_while_embedding_is_off(embed_cfg) -> None:
    embed_cfg.cfg = EmbeddingConfig(enabled=False, allowed_origins=[ORIGIN])
    client = await _client()
    try:
        resp = await client.post(
            "/api/embed/tokens", json={"origin": ORIGIN}, headers=_owner_cookie(client)
        )
        assert resp.status == 409
        assert (await resp.json())["error"] == "embedding_disabled"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_mint_needs_the_owner(embed_cfg) -> None:
    client = await _client()
    try:
        resp = await client.post("/api/embed/tokens", json={"origin": ORIGIN})
        assert resp.status == 403
        resp = await client.post(
            "/api/embed/tokens",
            json={"origin": ORIGIN},
            headers={"Cookie": f"mc_token_{client.port}={_session_token('someone-else')}"},
        )
        assert resp.status == 403
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_cross_site_cookie_mint_is_stopped_by_csrf(embed_cfg) -> None:
    client = await _client()
    try:
        resp = await client.post(
            "/api/embed/tokens",
            json={"origin": ORIGIN},
            headers={**_owner_cookie(client), "Origin": "https://evil.test"},
        )
        assert resp.status == 403
        assert "CSRF" in await resp.text()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_host_backend_mints_with_its_key_alone(embed_cfg) -> None:
    record, key = hosts.add_host("Acme", [ORIGIN])
    client = await _client()
    try:
        # A server-to-server call: no cookie, and an Origin the CSRF barrier
        # would refuse for a cookie caller.
        resp = await client.post(
            "/api/embed/tokens",
            json={"origin": ORIGIN, "principal": {"subject": "u-7"}},
            headers={"Authorization": f"Bearer {key}", "Origin": "https://backend.test"},
        )
        assert resp.status == 200, await resp.text()
        claims = parse_embed_claims(payload_of((await resp.json())["token"]))
        assert claims is not None and claims.host == record.id
        assert claims.principal == {"subject": "u-7"}
        assert payload_of((await resp.json())["token"])["sub"] == "owner"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_bad_or_removed_host_key_is_refused(embed_cfg) -> None:
    record, key = hosts.add_host("Acme", [ORIGIN])
    client = await _client()
    try:
        resp = await client.post(
            "/api/embed/tokens",
            json={"origin": ORIGIN},
            headers={"Authorization": "Bearer kce_" + "0" * 12 + "_" + "x" * 43},
        )
        assert resp.status == 401
        assert (await resp.json())["error"] == "invalid_host_key"
        hosts.remove_host(record.id)
        resp = await client.post(
            "/api/embed/tokens", json={"origin": ORIGIN}, headers={"Authorization": f"Bearer {key}"}
        )
        assert resp.status == 401
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_host_may_mint_only_for_its_own_origins(embed_cfg) -> None:
    embed_cfg.cfg = EmbeddingConfig(enabled=True, allowed_origins=[ORIGIN, "https://b.test"])
    _, key = hosts.add_host("Acme", [ORIGIN])
    client = await _client()
    try:
        resp = await client.post(
            "/api/embed/tokens",
            json={"origin": "https://b.test"},
            headers={"Authorization": f"Bearer {key}"},
        )
        assert resp.status == 403
        assert (await resp.json())["field"] == "origin"
    finally:
        await client.close()


# -- exchange, framing, cookies --


@pytest.mark.asyncio
async def test_the_exchange_carries_the_claims_and_frames_for_the_origin(embed_cfg) -> None:
    client = await _client()
    try:
        resp, session, _ = await _embedded_session(client, principal={"subject": "u-1"})
        claims = parse_embed_claims(payload_of(session))
        assert claims is not None and claims.origin == ORIGIN
        assert claims.principal == {"subject": "u-1"}
        assert payload_of(session)["kind"] == "session"
        csp = " ".join(resp.headers.getall("Content-Security-Policy"))
        assert f"frame-ancestors 'self' {ORIGIN}" in csp
        assert "X-Frame-Options" not in resp.headers
        # The cookie-authenticated loads after it frame the same way.
        resp = await client.get(
            "/embed/chat", headers={"Cookie": f"mc_token_{client.port}={session}"}
        )
        assert resp.status == 200
        assert ORIGIN in " ".join(resp.headers.getall("Content-Security-Policy"))
        assert "X-Frame-Options" not in resp.headers
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_an_ordinary_session_keeps_the_default_framing(embed_cfg) -> None:
    client = await _client()
    try:
        resp = await client.get("/", headers=_owner_cookie(client))
        assert resp.status == 200
        assert resp.headers["X-Frame-Options"] == "DENY"
        assert ORIGIN not in " ".join(resp.headers.getall("Content-Security-Policy"))
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_over_https_embedded_cookies_are_cross_site_and_partitioned(embed_cfg) -> None:
    client = await _client()
    try:
        resp, _, _ = await _embedded_session(client, https=True)
        for name in (f"mc_token_{client.port}", f"mc_refresh_{client.port}"):
            raw = _raw_set_cookie(resp, name).lower()
            assert "samesite=none" in raw
            assert "secure" in raw
            assert "partitioned" in raw
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_over_http_embedded_cookies_stay_lax(embed_cfg) -> None:
    client = await _client()
    try:
        resp, _, _ = await _embedded_session(client)
        raw = _raw_set_cookie(resp, f"mc_token_{client.port}").lower()
        assert "samesite=lax" in raw and "partitioned" not in raw
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_an_ordinary_https_session_cookie_is_unchanged(embed_cfg) -> None:
    from kiro_crew.dashboard.token_auth import generate_token

    client = await _client()
    try:
        resp = await client.get(f"/?token={generate_token('owner')}", headers=HTTPS)
        raw = _raw_set_cookie(resp, f"mc_token_{client.port}").lower()
        assert "samesite=lax" in raw and "partitioned" not in raw
    finally:
        await client.close()


# -- revocation --


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["origin_removed", "disabled", "component_disabled"])
async def test_withdrawing_the_grant_ends_the_session_and_its_framing(embed_cfg, change) -> None:
    client = await _client()
    try:
        _, session, _ = await _embedded_session(client, components=["chat"])
        if change == "origin_removed":
            embed_cfg.cfg = EmbeddingConfig(enabled=True, allowed_origins=["https://other.test"])
        elif change == "disabled":
            embed_cfg.cfg = EmbeddingConfig(enabled=False, allowed_origins=[ORIGIN])
        else:
            embed_cfg.cfg = EmbeddingConfig(
                enabled=True, allowed_origins=[ORIGIN], components=["sessions"]
            )
        resp = await client.get(
            "/api/embed/context", headers={"Cookie": f"mc_token_{client.port}={session}"}
        )
        assert resp.status == 403
        assert (await resp.json())["code"] == "embed_revoked"
        assert ORIGIN not in " ".join(resp.headers.getall("Content-Security-Policy"))
        assert resp.headers["X-Frame-Options"] == "DENY"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_removing_the_host_ends_the_sessions_it_minted(embed_cfg) -> None:
    record, key = hosts.add_host("Acme", [ORIGIN])
    client = await _client()
    try:
        minted = await (
            await client.post(
                "/api/embed/tokens",
                json={"origin": ORIGIN},
                headers={"Authorization": f"Bearer {key}"},
            )
        ).json()
        resp = await client.get(f"/embed/chat?token={minted['token']}")
        session = _set_cookies(resp)[f"mc_token_{client.port}"].value
        cookie = {"Cookie": f"mc_token_{client.port}={session}"}
        assert (await client.get("/api/embed/context", headers=cookie)).status == 200
        hosts.remove_host(record.id)
        assert (await client.get("/api/embed/context", headers=cookie)).status == 403
    finally:
        await client.close()


# -- scope and landing --


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("PUT", "/api/config/theme"),
        ("GET", "/api/embedding"),
        ("GET", "/api/embed/hosts"),
        ("POST", "/api/embed/tokens"),
    ],
)
async def test_an_embedded_session_cannot_administer(embed_cfg, method, path) -> None:
    client = await _client()
    try:
        _, session, _ = await _embedded_session(client)
        resp = await client.request(
            method, path, json={}, headers={"Cookie": f"mc_token_{client.port}={session}"}
        )
        assert resp.status == 403
        assert (await resp.json())["error"] == "embed_scope"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_an_embedded_session_reads_its_context(embed_cfg) -> None:
    client = await _client()
    try:
        _, session, _ = await _embedded_session(
            client, components=["sessions", "chat"], principal={"subject": "u-1"}
        )
        cookie = {"Cookie": f"mc_token_{client.port}={session}"}
        ctx = await (await client.get("/api/embed/context", headers=cookie)).json()
        assert ctx["embedded"] is True
        assert ctx["origin"] == ORIGIN
        assert ctx["components"] == ["sessions", "chat"]
        assert ctx["protocol"] == "kirocrew-embed/1"
        assert ctx["principal"] == {"subject": "u-1"}
        assert isinstance(ctx["expires_at"], int)
        assert (await client.get("/api/config/kirocrew", headers=cookie)).status == 200
        catalog = await (await client.get("/api/embed/catalog", headers=cookie)).json()
        assert catalog["enabled"] is True and len(catalog["components"]) == 5
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_an_ordinary_session_context_is_not_embedded(embed_cfg) -> None:
    client = await _client()
    try:
        ctx = await (await client.get("/api/embed/context", headers=_owner_cookie(client))).json()
        assert ctx["embedded"] is False and ctx["origin"] is None and ctx["expires_at"] is None
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_stray_navigation_lands_on_the_first_component(embed_cfg) -> None:
    client = await _client()
    try:
        _, session, _ = await _embedded_session(client, components=["sessions", "chat"])
        cookie = {"Cookie": f"mc_token_{client.port}={session}"}
        resp = await client.get("/settings", headers=cookie, allow_redirects=False)
        assert resp.status == 302
        assert resp.headers["Location"] == "/embed/sessions"
        resp = await client.get("/embed/chat", headers=cookie, allow_redirects=False)
        assert resp.status == 200
        # An ordinary session is never redirected.
        resp = await client.get("/settings", headers=_owner_cookie(client), allow_redirects=False)
        assert resp.status == 200
    finally:
        await client.close()


# -- refresh --


@pytest.mark.asyncio
async def test_refresh_keeps_the_claims_and_never_outlives_the_session(embed_cfg) -> None:
    client = await _client()
    try:
        resp, _, cookies = await _embedded_session(
            client, ttl_seconds=_LONG_TTL
        )  # flake-ok: a token lifetime, not a wait
        refresh = cookies[f"mc_refresh_{client.port}"].value
        chain_exp = payload_of(refresh)["session_exp"]
        assert payload_of(refresh)["embed_origin"] == ORIGIN
        resp = await client.post(
            "/api/auth/refresh", headers={"Cookie": f"mc_refresh_{client.port}={refresh}"}
        )
        assert resp.status == 200, await resp.text()
        rotated = _set_cookies(resp)
        access = rotated[f"mc_token_{client.port}"].value
        new_refresh = rotated[f"mc_refresh_{client.port}"].value
        assert parse_embed_claims(payload_of(access)).origin == ORIGIN
        assert parse_embed_claims(payload_of(new_refresh)).origin == ORIGIN
        assert payload_of(access)["session_exp"] <= chain_exp + 1
        assert payload_of(new_refresh)["session_exp"] <= chain_exp + 1
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_withdrawn_grant_stops_refresh(embed_cfg) -> None:
    client = await _client()
    try:
        _, _, cookies = await _embedded_session(client)
        refresh = cookies[f"mc_refresh_{client.port}"].value
        embed_cfg.cfg = EmbeddingConfig(enabled=False, allowed_origins=[ORIGIN])
        resp = await client.post(
            "/api/auth/refresh", headers={"Cookie": f"mc_refresh_{client.port}={refresh}"}
        )
        assert resp.status == 401
        assert (await resp.json())["code"] == "embed_revoked"
    finally:
        await client.close()


# -- owner routes --


@pytest.mark.asyncio
async def test_the_owner_manages_hosts(embed_cfg) -> None:
    client = await _client()
    try:
        resp = await client.post(
            "/api/embed/hosts",
            json={"name": "Acme", "origins": [ORIGIN]},
            headers=_owner_cookie(client),
        )
        assert resp.status == 201
        created = await resp.json()
        assert created["key"].startswith("kce_")
        listed = await (await client.get("/api/embed/hosts", headers=_owner_cookie(client))).json()
        assert [h["id"] for h in listed["hosts"]] == [created["host"]["id"]]
        assert "key" not in listed["hosts"][0] and "key_hash" not in listed["hosts"][0]
        resp = await client.post(
            "/api/embed/hosts",
            json={"name": "", "origins": [ORIGIN]},
            headers=_owner_cookie(client),
        )
        assert resp.status == 400 and (await resp.json())["field"] == "name"
        resp = await client.delete(
            f"/api/embed/hosts/{created['host']['id']}", headers=_owner_cookie(client)
        )
        assert resp.status == 200
        resp = await client.delete(
            f"/api/embed/hosts/{created['host']['id']}", headers=_owner_cookie(client)
        )
        assert resp.status == 404
        assert (await client.get("/api/embed/hosts")).status == 403
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_the_owner_reads_and_writes_the_section(embed_cfg, tmp_path) -> None:
    client = await _client()
    try:
        resp = await client.put(
            "/api/embedding",
            json={"enabled": True, "allowed_origins": ["HTTPS://Console.Acme.Test/"]},
            headers=_owner_cookie(client),
        )
        assert resp.status == 200, await resp.text()
        body = await resp.json()
        assert body["config"]["enabled"] is True
        assert body["config"]["allowed_origins"] == [ORIGIN]
        assert body["protocol"] == "kirocrew-embed/1"
        got = await (await client.get("/api/embedding", headers=_owner_cookie(client))).json()
        assert got["config"] == body["config"]
        resp = await client.put(
            "/api/embedding", json={"allowed_origins": ["*"]}, headers=_owner_cookie(client)
        )
        assert resp.status == 400
        assert (await resp.json())["field"] == "allowed_origins"
        assert (await client.get("/api/embedding")).status == 403
    finally:
        await client.close()
