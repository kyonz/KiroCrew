"""Private Shared Crews server assembly: headers, hosts, proxies, cookies, sign-in pages.

Covers what sits around the API: the front middleware (``/healthz``, the Host
check, trusted proxies), the order the parts' middlewares run in, the response
headers of the public host, the session cookie's attributes on an https server
and on a loopback trial, developer sign-in and sign-out end to end, the key set,
the upkeep loop and the access log.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from private_crews_helpers import (
    Browser,
    Clock,
    add_member,
    idp_running,
    make_ctx,
    raw_config,
    running,
)

from kiro_crew.private_crews import relay, server
from kiro_crew.private_crews.context import MEMBER_KEY, ServerContext
from kiro_crew.private_crews.server import (
    HOST_CREW,
    HOST_PUBLIC,
    AccessLogger,
    classify_host,
    content_security_policy,
    forwarded_client,
)

HTTPS_URL = "https://crews.example.com"
ENDPOINT = "a" * 26


def https_over(**more: Any) -> dict[str, Any]:
    auth = raw_config()["auth"]
    auth.pop("dev_login")
    over: dict[str, Any] = {"public_url": HTTPS_URL, "auth": auth}
    over.update(more)
    return over


# -- hosts -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "host, expected",
    [
        ("crews.example.com", (HOST_PUBLIC, "")),
        ("Crews.Example.Com:443", (HOST_PUBLIC, "")),
        ("crews.example.com.", (HOST_PUBLIC, "")),
        (f"{ENDPOINT}.crews.example.com", (HOST_CREW, ENDPOINT)),
        (f"{ENDPOINT}.crews.example.com:8443", (HOST_CREW, ENDPOINT)),
        (f"x.{ENDPOINT}.crews.example.com", (None, "")),
        ("short.crews.example.com", (None, "")),
        ("evil.example.com", (None, "")),
        ("crews.example.com.evil.test", (None, "")),
        ("", (None, "")),
    ],
)
def test_classify_host(tmp_path: Path, host: str, expected: tuple[Any, str]) -> None:
    config = make_ctx(tmp_path, **https_over()).config
    assert classify_host(config, host) == expected


@pytest.mark.asyncio
async def test_an_unknown_host_is_misdirected_and_health_answers_anywhere(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    async with running(ctx) as client:
        browser = Browser(client, host="evil.example.com")
        status, body, _ = await browser.get("/api/v1/info")
        assert status == 421 and body == "Unknown host."
        status, body, _ = await browser.get("/healthz")
    assert status == 200 and body == "ok"


@pytest.mark.asyncio
async def test_a_crew_host_never_reaches_the_portal(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    async with running(ctx) as client:
        crew_host = Browser(client, host=f"{ENDPOINT}.crews.localhost:8443")
        for path in ("/api/v1/info", "/auth/login", "/.well-known/jwks.json"):
            status, body, headers = await crew_host.get(path)
            # The viewer leg answers for an endpoint no Crew holds.
            assert status == 404 and body["error"]["code"] == "crew_not_found"
            assert "Content-Security-Policy" not in headers


@pytest.mark.asyncio
async def test_a_relay_middleware_runs_before_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, bool]] = []

    @web.middleware
    async def viewer(request: web.Request, handler: Any) -> web.StreamResponse:
        seen.append((request[server.HOST_KIND_KEY], MEMBER_KEY in request))
        if request[server.HOST_KIND_KEY] == HOST_CREW:
            return web.Response(text=f"relayed {request[server.CREW_ENDPOINT_KEY]}")
        return await handler(request)

    def install(app: web.Application, ctx: ServerContext) -> None:
        app.middlewares.append(viewer)

    monkeypatch.setattr(relay, "install", install)
    ctx = make_ctx(tmp_path)
    async with running(ctx) as client:
        status, body, _ = await Browser(client, host=f"{ENDPOINT}.crews.localhost").get("/x")
        assert (status, body) == (200, f"relayed {ENDPOINT}")
        ada = Browser(client)
        await ada.dev_login("ada@corp.example")
        status, _b, _h = await ada.get("/api/v1/me")
    assert status == 200
    assert seen[0] == (HOST_CREW, False)
    assert all(has_member is False for _kind, has_member in seen)


# -- trusted proxies -------------------------------------------------------------------


@pytest.mark.parametrize(
    "peer, header, expected",
    [
        ("10.0.0.5", ["203.0.113.9"], "203.0.113.9"),
        ("10.0.0.5", ["1.1.1.1, 203.0.113.9, 10.0.0.7"], "203.0.113.9"),
        ("10.0.0.5", ["1.1.1.1", "203.0.113.9"], "203.0.113.9"),
        ("198.51.100.1", ["203.0.113.9"], "198.51.100.1"),
        ("10.0.0.5", ["not-an-ip, 10.0.0.6"], "10.0.0.6"),
        ("10.0.0.5", [], "10.0.0.5"),
    ],
)
def test_forwarded_client(peer: str, header: list[str], expected: str) -> None:
    networks = [ipaddress.ip_network("10.0.0.0/8")]
    assert forwarded_client(peer, header, networks) == expected


@pytest.mark.asyncio
async def test_forwarded_headers_count_only_from_a_trusted_proxy(tmp_path: Path) -> None:
    trusting = make_ctx(tmp_path / "a", trusted_proxies=["127.0.0.1/32"])
    async with running(trusting) as client:
        browser = Browser(client)
        status, _b, _h = await browser.request(
            "POST",
            "/auth/dev-login",
            data={"email": "ada@corp.example"},
            headers={"X-Forwarded-For": "203.0.113.9", "Accept": "application/json"},
        )
        # Behind the proxy the caller is 203.0.113.9, not loopback: no developer sign-in.
        assert status == 403
    distrusting = make_ctx(tmp_path / "b")
    async with running(distrusting) as client:
        browser = Browser(client)
        status, _b, _h = await browser.request(
            "POST",
            "/auth/dev-login",
            data={"email": "ada@corp.example"},
            headers={"X-Forwarded-For": "203.0.113.9", "Accept": "application/json"},
        )
    assert status == 200


# -- headers ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_public_responses_carry_the_security_headers(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, **https_over(branding={"logo_url": "https://cdn.example.com/l.svg"}))
    async with running(ctx) as client:
        browser = Browser(client, host="crews.example.com")
        for path in ("/api/v1/info", "/api/v1/me", "/no-such-page"):
            _s, _b, headers = await browser.get(path)
            csp = headers["Content-Security-Policy"]
            assert "default-src 'self'" in csp and "frame-ancestors 'self'" in csp
            assert "img-src 'self' data: https://cdn.example.com" in csp
            assert headers["X-Content-Type-Options"] == "nosniff"
            assert headers["Referrer-Policy"] == "same-origin"
            assert headers["Strict-Transport-Security"].startswith("max-age=")


@pytest.mark.asyncio
async def test_a_loopback_trial_sends_no_hsts(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    async with running(ctx) as client:
        _s, _b, headers = await Browser(client).get("/api/v1/info")
    assert "Strict-Transport-Security" not in headers
    assert headers["Content-Security-Policy"] == content_security_policy(ctx.config)


@pytest.mark.asyncio
async def test_the_key_set_is_published(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    async with running(ctx) as client:
        status, body, _ = await Browser(client).get("/.well-known/jwks.json")
    assert status == 200 and body == ctx.signer.key_set()


# -- cookies ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_https_server_uses_host_prefixed_secure_cookies(tmp_path: Path) -> None:
    clock = Clock()
    ctx = make_ctx(tmp_path, clock, **https_over())
    async with idp_running(clock) as (idp, fetcher), running(ctx, fetcher) as client:
        browser = Browser(client, host="crews.example.com", origin=HTTPS_URL)
        status, _b, headers = await browser.get("/auth/login", params={"provider": "corp"})
        assert status == 302
        login = browser.last_set_cookies[0]["__Host-pcs_login"]
        assert login["secure"] and login["httponly"] and login["samesite"] == "Lax"
        assert login["path"] == "/" and not login["domain"]
        code, state = idp.authorize(headers["Location"])
        status, _b, _h = await browser.get("/auth/callback", params={"code": code, "state": state})
        assert status == 303
        cookies = {name: m for jar in browser.last_set_cookies for name, m in jar.items()}
        session = cookies["__Host-pcs_session"]
        assert session["secure"] and session["httponly"] and session["samesite"] == "Lax"
        assert session["path"] == "/" and not session["domain"]
        assert int(session["max-age"]) == 12 * 3600
        status, me, _ = await browser.get("/api/v1/me")
        assert status == 200
        browser.csrf = me["csrf"]
        status, _b, _h = await browser.post("/api/v1/crews", {"name": "x", "kind": "team"})
    assert status == 201


@pytest.mark.asyncio
async def test_an_unprefixed_cookie_name_counts_nothing_on_an_https_server(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, **https_over())
    member = add_member(ctx, "ada@corp.example")
    session_id, _session = ctx.store.create_web_session(member.id, 3600)
    async with running(ctx) as client:
        browser = Browser(client, host="crews.example.com")
        browser.cookies["pcs_session"] = session_id
        status, _b, _h = await browser.get("/api/v1/me")
        assert status == 401
        browser.cookies = {"__Host-pcs_session": session_id}
        status, _b, _h = await browser.get("/api/v1/me")
    assert status == 200


# -- developer sign-in and sign-out ----------------------------------------------------


@pytest.mark.asyncio
async def test_dev_login_form_post_signs_in_and_redirects(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    async with running(ctx) as client:
        browser = Browser(client)
        status, _b, headers = await browser.request(
            "POST",
            "/auth/dev-login",
            data={"email": "Ada@Corp.Example", "name": "Ada L", "next": "/crews"},
        )
        assert status == 303 and headers["Location"] == "/crews"
        session = browser.last_set_cookies[0]["pcs_session"]
        assert not session["secure"] and session["httponly"] and session["samesite"] == "Lax"
        status, me, _ = await browser.get("/api/v1/me")
    assert status == 200
    assert me["member"]["email"] == "ada@corp.example" and me["member"]["name"] == "Ada L"
    assert me["member"]["provider"] == "dev"


@pytest.mark.asyncio
async def test_dev_login_makes_configured_admins_admins(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    async with running(ctx) as client:
        browser = Browser(client)
        body = await browser.dev_login("boss@corp.example")
    assert body["member"]["role"] == "admin"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "form",
    [
        {"email": ""},
        {"email": "no-at-sign"},
        {"email": "two@@corp.example"},
        {"email": "a b@corp.example"},
        {"email": "ada@corp.example", "name": "x" * 65},
    ],
)
async def test_dev_login_validates_its_form(tmp_path: Path, form: dict[str, str]) -> None:
    ctx = make_ctx(tmp_path)
    async with running(ctx) as client:
        status, _b, _h = await Browser(client).request("POST", "/auth/dev-login", data=form)
    assert status == 400
    assert ctx.store.member_count() == 0


@pytest.mark.asyncio
async def test_dev_login_needs_our_origin_and_is_absent_when_off(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    async with running(ctx) as client:
        status, _b, _h = await Browser(client, origin="https://evil.test").request(
            "POST", "/auth/dev-login", data={"email": "ada@corp.example"}
        )
    assert status == 403
    auth = raw_config()["auth"]
    auth["dev_login"] = False
    off = make_ctx(tmp_path / "off", auth=auth)
    async with running(off) as client:
        status, _b, _h = await Browser(client).request(
            "POST", "/auth/dev-login", data={"email": "ada@corp.example"}
        )
    assert status == 404


@pytest.mark.asyncio
async def test_logout_ends_the_session_and_viewer_sessions(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    async with running(ctx) as client:
        browser = Browser(client)
        body = await browser.dev_login("ada@corp.example")
        member_id = body["member"]["id"]
        crew = ctx.store.create_crew(
            name="c", kind="team", owner_id=member_id, profile_id="std", max_per_owner=5
        )
        viewer = ctx.store.create_viewer_session(member_id, crew.id, 3600)
        session_id = browser.cookies["pcs_session"]
        status, _b, _h = await Browser(client, origin="https://evil.test").request(
            "POST", "/auth/logout", headers={"Cookie": f"pcs_session={session_id}"}
        )
        assert status == 403 and ctx.store.web_session(session_id) is not None
        status, _b, headers = await browser.request("POST", "/auth/logout")
        assert status == 303 and headers["Location"] == "/"
        assert "pcs_session" not in browser.cookies
        status, _b, _h = await browser.get("/api/v1/me")
    assert status == 401
    assert ctx.store.viewer_session(viewer, crew.id) is None
    assert "auth.sign_out" in [e.action for e in ctx.store.audit_entries()]


# -- upkeep and logging ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_upkeep_loop_prunes_at_start(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    pruned = asyncio.Event()
    real_prune = ctx.store.prune

    def prune() -> None:
        real_prune()
        pruned.set()

    ctx.store.prune = prune  # type: ignore[method-assign]
    async with running(ctx):
        await asyncio.wait_for(pruned.wait(), timeout=10)


def test_the_access_log_never_carries_a_query(caplog: pytest.LogCaptureFixture) -> None:
    from aiohttp.test_utils import make_mocked_request

    request = make_mocked_request("GET", "/auth/callback?code=secret-code&state=s")
    response = web.Response(status=303)
    access = AccessLogger(logging.getLogger("test.private_crews.access"), "")
    with caplog.at_level(logging.INFO, logger="test.private_crews.access"):
        access.log(request, response, 0.01)
    assert "/auth/callback" in caplog.text and "secret-code" not in caplog.text


def test_tls_is_off_without_a_certificate(tmp_path: Path) -> None:
    assert server.tls_context(make_ctx(tmp_path).config) is None


@pytest.mark.asyncio
async def test_dev_sign_in_makes_the_first_person_an_admin_only(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, auth={"dev_login": True})
    async with running(ctx) as client:
        for email in ("first@corp.example", "second@corp.example"):
            browser = Browser(client)
            await browser.dev_login(email)
        roles = {m.email: m.role for m in ctx.store.members()}
    assert roles == {"first@corp.example": "admin", "second@corp.example": "member"}
