"""The gateway's ``/api/private-servers`` routes against a real Private Shared Crews server.

The server runs in-process (``build_app`` on a loopback test listener), the
gateway's routes run on another, and a "person" approves on the server's own
``/connect`` page with the developer sign-in. Nothing is faked between the two
but the owner gate, which the dashboard's own tests cover.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import parse_qs, urlsplit

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from private_crews_helpers import Browser, Clock, FakeHub, FakeOrchestrator, make_ctx, running

from kiro_crew.config.sections_private_servers import (
    MAX_PRIVATE_SERVERS,
    normalize_server_url,
    private_server_rows,
    server_id_for,
)
from kiro_crew.dashboard.handlers import private_servers as ps
from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_servers import store
from kiro_crew.private_servers.flows import FLOW_TTL_SECONDS, Flows

ORIGIN = "http://127.0.0.1:7999"
CALLBACK = ORIGIN + "/api/private-servers/callback"


class Env:
    def __init__(self, ctx: ServerContext, server: TestClient, gateway: TestClient) -> None:
        self.ctx, self.server, self.gateway = ctx, server, gateway
        self.url = ctx.config.public_url
        self.owner = True
        self.locked = False
        self.operations: list[tuple[str, Any, str]] = []

    async def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        async with self.gateway.request(method, path, json=body) as response:
            return response.status, await response.json()

    async def back(self, location: str) -> tuple[int, str]:
        """Follow the server's redirect to this gateway's callback, as a browser
        holding no dashboard credential would."""
        parts = urlsplit(location)
        assert f"{parts.scheme}://{parts.netloc}{parts.path}" == CALLBACK
        async with self.gateway.get(f"{parts.path}?{parts.query}") as response:
            return response.status, await response.text()

    async def status_of(self, state: str) -> Any:
        status, body = await self.call("GET", f"/api/private-servers/connect/status?state={state}")
        assert status == 200
        return body

    async def person(self, email: str = "ada@corp.example") -> Browser:
        browser = Browser(self.server, origin=self.url)
        await browser.dev_login(email, email.partition("@")[0].title())
        return browser

    async def approve(self, authorize_url: str, browser: Browser | None = None) -> Any:
        browser = browser or await self.person()
        parts = urlsplit(authorize_url)
        assert f"{parts.scheme}://{parts.netloc}" == self.url and parts.path == "/connect"
        params = {k: v[0] for k, v in parse_qs(parts.query).items()}
        status, page, _ = await browser.get("/connect", params=params)
        assert status == 200 and "Allow Kiro Crew" in page
        form = {**params, "csrf": browser.csrf, "decision": "allow"}
        return await browser.request("POST", "/connect/approve", data=form)

    async def connect(self, browser: Browser | None = None) -> dict[str, Any]:
        status, started = await self.call(
            "POST", "/api/private-servers/connect", {"url": self.url, "origin": ORIGIN}
        )
        assert status == 200, started
        assert started["pasteCode"] is False
        assert await self.status_of(started["state"]) == {"status": "pending"}
        status, _, headers = await self.approve(started["authorizeUrl"], browser)
        assert status == 303
        status, page = await self.back(headers["Location"])
        assert status == 200 and "data-kind='connected'" in page, page
        done = await self.status_of(started["state"])
        assert done["status"] == "connected", done
        return dict(done["server"])


@pytest_asyncio.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    ctx = make_ctx(tmp_path / "server", Clock())
    ctx.orchestrator = FakeOrchestrator(ctx)
    async with running(ctx) as server:
        ctx.hub = FakeHub()
        ctx.config = dataclasses.replace(
            ctx.config, public_url=f"http://127.0.0.1:{server.server.port}"
        )
        app = web.Application()
        ps.install(app)
        app.router.add_get("/api/private-servers", ps.api_private_servers)
        app.router.add_post("/api/private-servers/probe", ps.api_private_servers_probe)
        app.router.add_post("/api/private-servers/connect", ps.api_private_servers_connect)
        app.router.add_post(
            "/api/private-servers/connect/finish", ps.api_private_servers_connect_finish
        )
        app.router.add_get(
            "/api/private-servers/connect/status", ps.api_private_servers_connect_status
        )
        app.router.add_get("/api/private-servers/callback", ps.api_private_servers_callback)
        app.router.add_get("/api/private-servers/crews", ps.api_private_servers_crews)
        app.router.add_delete("/api/private-servers/{server_id}", ps.api_private_server_delete)
        app.router.add_post("/api/private-servers/{server_id}/open", ps.api_private_server_open)
        gateway = TestClient(TestServer(app))
        await gateway.start_server()
        state = Env(ctx, server, gateway)

        async def owner(request: web.Request, operation: str) -> Any:
            state.operations.append((request.method, request.match_info.route, operation))
            return None if state.owner else web.json_response({"code": "owner_only"}, status=403)

        monkeypatch.setattr(ps, "require_owner_dashboard_request", owner)
        monkeypatch.setattr(ps, "local_enable_locked", lambda control: state.locked)
        try:
            yield state
        finally:
            await gateway.close()
    ctx.store.close()


def _crew(env: Env, owner_email: str, name: str, share_with: str = "") -> Any:
    owner = env.ctx.store.members_by_email(owner_email)[0]
    crew = env.ctx.store.create_crew(
        name=name, owner_id=owner.id, profile_id="std", max_per_owner=10
    )
    if share_with:
        member = env.ctx.store.members_by_email(share_with)[0]
        env.ctx.store.add_share(crew.id, "member", member.id, owner.id)
    return crew


@pytest.mark.asyncio
async def test_probe_names_the_server(env: Env) -> None:
    status, answer = await env.call("POST", "/api/private-servers/probe", {"url": env.url + "/"})
    assert status == 200, answer
    assert answer["server"]["productName"] == env.ctx.config.branding.product_name
    assert answer["id"] == server_id_for(env.url)


@pytest.mark.asyncio
async def test_probe_hands_over_a_logo_on_the_server_inline(env: Env) -> None:
    # A loopback trial server is http, whose images the dashboard's CSP refuses.
    branding = dataclasses.replace(env.ctx.config.branding, logo_url="/logo.png")
    env.ctx.config = dataclasses.replace(env.ctx.config, branding=branding)
    status, answer = await env.call("POST", "/api/private-servers/probe", {"url": env.url})
    assert status == 200, answer
    assert answer["server"]["logoUrl"].startswith("data:image/png;base64,iVBORw0KGgo")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "logo, expected",
    [
        ("https://cdn.example.com/acme.png", "https://cdn.example.com/acme.png"),
        ("/api/v1/info", None),
        ("/no-such-logo.png", None),
        ("", None),
    ],
)
async def test_probe_keeps_an_https_logo_and_drops_one_that_is_not_an_image(
    env: Env, logo: str, expected: Any
) -> None:
    branding = dataclasses.replace(env.ctx.config.branding, logo_url=logo)
    env.ctx.config = dataclasses.replace(env.ctx.config, branding=branding)
    status, answer = await env.call("POST", "/api/private-servers/probe", {"url": env.url})
    assert status == 200, answer
    assert answer["server"]["logoUrl"] == expected


@pytest.mark.parametrize(
    "data, expected",
    [
        (b'<?xml version="1.0"?>\n<svg xmlns="http://www.w3.org/2000/svg"/>', "image/svg+xml"),
        (b"  <svg viewBox='0 0 1 1'></svg>", "image/svg+xml"),
        (b"\xff\xd8\xff\xe0rest", "image/jpeg"),
        (b"<html><body>not a logo</body></html>", None),
        (b"", None),
    ],
)
def test_a_logo_is_typed_by_its_bytes(data: bytes, expected: Any) -> None:
    from kiro_crew.private_servers.client import _image_type

    assert _image_type(data) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["", "ftp://x", "http://crews.example.com", "https://a/b?c"])
async def test_probe_refuses_an_unusable_address(env: Env, url: str) -> None:
    status, answer = await env.call("POST", "/api/private-servers/probe", {"url": url})
    assert status == 400 and answer["code"] == "INVALID_URL"


@pytest.mark.asyncio
async def test_probe_says_when_the_address_is_not_a_server(env: Env) -> None:
    gateway_url = str(env.gateway.make_url("")).rstrip("/")
    status, answer = await env.call("POST", "/api/private-servers/probe", {"url": gateway_url})
    assert status == 502 and answer["code"] == "NOT_A_SERVER"


@pytest.mark.asyncio
async def test_connect_keeps_the_token_in_the_vault_and_the_server_in_config(env: Env) -> None:
    server = await env.connect()
    assert server == {
        "id": server_id_for(env.url),
        "url": env.url,
        "name": env.ctx.config.branding.product_name,
        "signedIn": True,
        "member": {"name": "Ada", "email": "ada@corp.example"},
    }
    from kiro_crew.config.loader import config_path

    written = json.loads(Path(config_path()).read_text())
    assert written["private_servers"]["servers"] == [
        {"id": server["id"], "url": env.url, "name": server["name"]}
    ]
    assert "pcs_pat_" not in Path(config_path()).read_text()
    conn = store.connection(server["id"])
    assert conn is not None and conn.token.startswith("pcs_pat_")
    assert conn.token not in repr(conn)
    member = env.ctx.store.members_by_email("ada@corp.example")[0]
    tokens = env.ctx.store.api_tokens(member.id)
    assert [t.name for t in tokens] == [ps._client_name()]
    status, listed = await env.call("GET", "/api/private-servers")
    assert status == 200 and listed["servers"] == [server]


async def _connect_outcome(env: Env) -> Any:
    """Run one connect through the callback; how it ended."""
    _, started = await env.call(
        "POST", "/api/private-servers/connect", {"url": env.url, "origin": ORIGIN}
    )
    _, _, headers = await env.approve(started["authorizeUrl"])
    await env.back(headers["Location"])
    return await env.status_of(started["state"])


def _ada_token_ids(env: Env) -> list[str]:
    member = env.ctx.store.members_by_email("ada@corp.example")[0]
    return [t.id for t in env.ctx.store.api_tokens(member.id)]


@pytest.mark.asyncio
async def test_connecting_again_revokes_the_token_it_replaces(env: Env) -> None:
    server = await env.connect()
    first = store.connection(server["id"])
    await env.connect()
    second = store.connection(server["id"])
    assert first is not None and second is not None
    assert first.token_id != second.token_id
    assert _ada_token_ids(env) == [second.token_id]


@pytest.mark.asyncio
async def test_a_full_list_keeps_nothing_and_revokes_the_new_token(env: Env) -> None:
    from kiro_crew.config.loader import update_config_locked

    others = [f"https://s{i}.example.com" for i in range(MAX_PRIVATE_SERVERS)]

    def fill(current: dict) -> dict:
        current["private_servers"] = {
            "servers": [{"id": server_id_for(u), "url": u, "name": "Other"} for u in others]
        }
        return current

    update_config_locked(mutate=fill)
    outcome = await _connect_outcome(env)
    assert outcome["status"] == "failed" and outcome["code"] == "TOO_MANY_SERVERS"
    assert store.connection(server_id_for(env.url)) is None
    assert server_id_for(env.url) not in [s["id"] for s in store.servers()]
    assert _ada_token_ids(env) == []


@pytest.mark.asyncio
async def test_a_sign_in_that_cannot_be_kept_settles_and_revokes(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(store, "save", broken)
    outcome = await _connect_outcome(env)
    assert outcome["status"] == "failed" and outcome["code"] == "NOT_SAVED"
    assert _ada_token_ids(env) == []


@pytest.mark.asyncio
async def test_a_callback_spends_its_flow(env: Env) -> None:
    status, started = await env.call(
        "POST", "/api/private-servers/connect", {"url": env.url, "origin": ORIGIN}
    )
    _, _, headers = await env.approve(started["authorizeUrl"])
    assert (await env.back(headers["Location"]))[0] == 200
    status, page = await env.back(headers["Location"])
    assert status == 400 and "data-kind='stale'" in page
    query = {k: v[0] for k, v in parse_qs(urlsplit(headers["Location"]).query).items()}
    status, again = await env.call("POST", "/api/private-servers/connect/finish", query)
    assert status == 409 and again["code"] == "FLOW_EXPIRED"


@pytest.mark.asyncio
async def test_only_the_origin_is_taken_the_code_always_comes_to_the_callback(env: Env) -> None:
    _, started = await env.call(
        "POST",
        "/api/private-servers/connect",
        {"url": env.url, "origin": ORIGIN + "/settings/instances?x=1#frag"},
    )
    params = parse_qs(urlsplit(started["authorizeUrl"]).query)
    assert params["redirect_uri"] == [CALLBACK]


@pytest.mark.asyncio
async def test_a_declined_connect_says_so(env: Env) -> None:
    _, started = await env.call(
        "POST", "/api/private-servers/connect", {"url": env.url, "origin": ORIGIN}
    )
    browser = await env.person()
    params = {k: v[0] for k, v in parse_qs(urlsplit(started["authorizeUrl"]).query).items()}
    form = {**params, "csrf": browser.csrf, "decision": "deny"}
    status, _, headers = await browser.request("POST", "/connect/approve", data=form)
    assert status == 303
    status, page = await env.back(headers["Location"])
    assert status == 200 and "data-kind='denied'" in page
    outcome = await env.status_of(started["state"])
    assert outcome["status"] == "failed" and outcome["code"] == "ACCESS_DENIED"
    assert store.servers() == []


@pytest.mark.asyncio
async def test_an_unknown_state_reads_expired_and_admits_nothing(env: Env) -> None:
    assert await env.status_of("nope") == {"status": "expired"}
    async with env.gateway.get("/api/private-servers/callback?state=nope&code=x") as r:
        assert r.status == 400
    env.locked = True
    async with env.gateway.get("/api/private-servers/callback?state=nope&code=x") as r:
        assert r.status == 404


@pytest.mark.asyncio
async def test_a_wrong_code_is_the_servers_refusal(env: Env) -> None:
    status, started = await env.call(
        "POST", "/api/private-servers/connect", {"url": env.url, "origin": ORIGIN}
    )
    status, answer = await env.call(
        "POST",
        "/api/private-servers/connect/finish",
        {"state": started["state"], "code": "pcc_not-a-code"},
    )
    assert status == 400 and answer["code"] == "INVALID_CODE"
    assert (await env.status_of(started["state"]))["code"] == "INVALID_CODE"
    assert store.servers() == []


@pytest.mark.asyncio
async def test_without_a_loopback_page_the_person_pastes_a_code(env: Env) -> None:
    status, started = await env.call(
        "POST",
        "/api/private-servers/connect",
        {"url": env.url, "origin": "https://phone.example.com"},
    )
    assert status == 200 and started["pasteCode"] is True
    assert "redirect_uri=urn%3Aietf%3Awg%3Aoauth%3A2.0%3Aoob" in started["authorizeUrl"]
    status, page, _ = await env.approve(started["authorizeUrl"])
    assert status == 200
    code = page.split('data-testid="connect-code">', 1)[1].split("<", 1)[0]
    status, done = await env.call(
        "POST",
        "/api/private-servers/connect/finish",
        {"state": started["state"], "code": code.lower()},
    )
    assert status == 200, done
    assert done["server"]["signedIn"] is True


@pytest.mark.asyncio
async def test_crews_lists_owned_and_shared_crews_with_the_server_name(env: Env) -> None:
    ada = await env.person()
    await env.person("bob@corp.example")
    mine = _crew(env, "ada@corp.example", "Ada's crew")
    shared = _crew(env, "bob@corp.example", "Bob's team", share_with="ada@corp.example")
    _crew(env, "bob@corp.example", "Not shared")
    env.ctx.hub.connected.add(mine.endpoint_id)
    server = await env.connect(ada)
    status, answer = await env.call("GET", "/api/private-servers/crews")
    assert status == 200
    [listed] = answer["servers"]
    assert (listed["id"], listed["name"], listed["status"]) == (
        server["id"],
        env.ctx.config.branding.product_name,
        "OK",
    )
    crews = {c["name"]: c for c in listed["crews"]}
    assert set(crews) == {"Ada's crew", "Bob's team"}
    assert crews["Ada's crew"]["access"] == "owner" and crews["Ada's crew"]["connected"] is True
    assert crews["Bob's team"]["access"] == "teammate"
    # Shared or not is all a row says about a Crew: there is no kind.
    assert "kind" not in crews["Ada's crew"]
    assert crews["Ada's crew"]["shared"] is False and crews["Bob's team"]["shared"] is True
    assert crews["Bob's team"]["ownerName"] == "Bob"
    assert crews["Bob's team"]["endpointId"] == shared.endpoint_id


@pytest.mark.asyncio
async def test_open_answers_the_servers_one_time_link(env: Env) -> None:
    await env.person()
    crew = _crew(env, "ada@corp.example", "Ada's crew")
    server = await env.connect()
    status, answer = await env.call(
        "POST", f"/api/private-servers/{server['id']}/open", {"crewId": crew.id}
    )
    assert status == 200, answer
    assert answer["via"] == "link"
    assert answer["url"].startswith(f"http://{crew.endpoint_id}.{env.ctx.config.crew_domain}:")
    assert "/_kiro/relay/redeem?ticket=" in answer["url"]


@pytest.mark.asyncio
async def test_open_refuses_a_crew_the_person_cannot_open(env: Env) -> None:
    await env.person()
    await env.person("bob@corp.example")
    other = _crew(env, "bob@corp.example", "Bob's private team")
    server = await env.connect()
    status, answer = await env.call(
        "POST", f"/api/private-servers/{server['id']}/open", {"crewId": other.id}
    )
    assert status == 404 and answer["code"] == "CREW_NOT_FOUND"


@pytest.mark.asyncio
async def test_a_revoked_token_asks_to_connect_again(env: Env) -> None:
    server = await env.connect()
    member = env.ctx.store.members_by_email("ada@corp.example")[0]
    [token] = env.ctx.store.api_tokens(member.id)
    env.ctx.store.delete_api_token(member.id, token.id)
    status, answer = await env.call("GET", "/api/private-servers/crews")
    assert status == 200 and answer["servers"][0]["status"] == "SIGNED_OUT"
    status, answer = await env.call(
        "POST", f"/api/private-servers/{server['id']}/open", {"crewId": "c-" + "a" * 20}
    )
    assert status == 409 and answer["code"] == "SIGNED_OUT"


@pytest.mark.asyncio
async def test_a_server_that_went_away_reads_unreachable(env: Env) -> None:
    await env.connect()
    await env.server.server.close()
    status, answer = await env.call("GET", "/api/private-servers/crews")
    assert status == 200 and answer["servers"][0]["status"] == "UNREACHABLE"


@pytest.mark.asyncio
async def test_disconnect_revokes_on_the_server_and_forgets_here(env: Env) -> None:
    server = await env.connect()
    member = env.ctx.store.members_by_email("ada@corp.example")[0]
    status, answer = await env.call("DELETE", f"/api/private-servers/{server['id']}")
    assert status == 200 and answer == {"ok": True, "revoked": True}
    assert env.ctx.store.api_tokens(member.id) == []
    assert store.servers() == [] and store.connection(server["id"]) is None


@pytest.mark.asyncio
async def test_disconnect_forgets_even_when_the_server_is_gone(env: Env) -> None:
    server = await env.connect()
    await env.server.server.close()
    status, answer = await env.call("DELETE", f"/api/private-servers/{server['id']}")
    assert status == 200 and answer == {"ok": True, "revoked": False}
    assert store.servers() == []


@pytest.mark.asyncio
async def test_only_the_owner_and_only_where_the_build_allows(env: Env) -> None:
    env.owner = False
    for method, path in (
        ("GET", "/api/private-servers"),
        ("GET", "/api/private-servers/crews"),
        ("POST", "/api/private-servers/connect"),
    ):
        assert (await env.call(method, path, {} if method == "POST" else None))[0] == 403
    env.owner, env.locked = True, True
    status, answer = await env.call("GET", "/api/private-servers")
    assert status == 404 and answer["code"] == "PRIVATE_SERVERS_OFF"


@pytest.mark.asyncio
async def test_each_route_audits_under_its_route_access_label(env: Env) -> None:
    from kiro_crew.dashboard.route_access import ROUTES

    env.owner = False
    sid = server_id_for(env.url)
    for method, path in [
        ("GET", "/api/private-servers"),
        ("POST", "/api/private-servers/probe"),
        ("POST", "/api/private-servers/connect"),
        ("POST", "/api/private-servers/connect/finish"),
        ("GET", "/api/private-servers/connect/status"),
        ("GET", "/api/private-servers/crews"),
        ("DELETE", f"/api/private-servers/{sid}"),
        ("POST", f"/api/private-servers/{sid}/open"),
    ]:
        assert (await env.call(method, path, {}))[0] == 403
    assert len(env.operations) == 8
    for method, route, operation in env.operations:
        canonical = route.resource.canonical
        assert ROUTES[(method, canonical)].action == operation, canonical


def test_server_urls_are_normalized() -> None:
    assert normalize_server_url("https://Crews.Example.com:443/") == "https://crews.example.com"
    assert normalize_server_url("http://localhost:8123") == "http://localhost:8123"
    assert normalize_server_url("http://[::1]:9") == "http://[::1]:9"
    # Every loopback address the server itself calls loopback.
    assert normalize_server_url("http://127.0.0.2:8443") == "http://127.0.0.2:8443"
    for bad in (
        "http://crews.example.com",
        "http://127.0.0.1.example.com",
        "https://u@h",
        "https://h/p",
        "https://h#x",
        3,
    ):
        assert normalize_server_url(bad) is None


def test_config_rows_drop_bad_and_duplicate_entries() -> None:
    rows = private_server_rows(
        [
            {"url": "https://a.example.com", "name": "A"},
            {"url": "https://a.example.com/", "name": "dup"},
            {"url": "http://b.example.com", "name": "B"},
            {"url": "https://c.example.com", "name": "\x00"},
            "nope",
        ]
    )
    assert [(r["url"], r["name"]) for r in rows] == [
        ("https://a.example.com", "A"),
        ("https://c.example.com", "c.example.com"),
    ]


def test_each_app_keeps_its_own_connects_in_progress() -> None:
    first, second = web.Application(), web.Application()
    ps.install(first)
    ps.install(second)
    flow = first[ps.FLOWS_KEY].start("https://crews.example.com", "Crews", "oob")
    assert second[ps.FLOWS_KEY].spend(flow.state) is None
    assert first[ps.FLOWS_KEY].spend(flow.state) == flow


def test_flows_expire_and_spend_once() -> None:
    now = [100.0]
    flows = Flows(clock=lambda: now[0])
    first = flows.start("https://a", "A", CALLBACK)
    assert flows.spend(first.state) is not None
    assert flows.spend(first.state) is None
    flows.settle(first.state, {"status": "connected"})
    assert flows.outcome(first.state) == {"status": "connected"}
    second = flows.start("https://a", "A", CALLBACK)
    assert flows.outcome(second.state) == {"status": "pending"}
    assert flows.outcome(second.state + "x") == {"status": "expired"}
    now[0] += FLOW_TTL_SECONDS + 1
    assert flows.spend(second.state) is None
    assert flows.outcome(first.state) == {"status": "expired"}


def test_a_spent_flow_reads_pending_until_it_settles() -> None:
    # The callback spends the flow, then awaits the code exchange: a status poll
    # in between must keep waiting, not report the sign-in expired.
    flows = Flows(clock=lambda: 100.0)
    flow = flows.start("https://a", "A", CALLBACK)
    assert flows.spend(flow.state) is not None
    assert flows.outcome(flow.state) == {"status": "pending"}
    flows.settle(flow.state, {"status": "connected"})
    assert flows.outcome(flow.state) == {"status": "connected"}


@pytest.mark.asyncio
async def test_a_local_browser_opens_an_https_crew_through_the_relay_viewer(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.private_servers import client
    from kiro_crew.relay_viewer import browser_origin, cps

    await env.person()
    crew = _crew(env, "ada@corp.example", "Ada's crew")
    server = await env.connect()
    crew_url = f"https://{crew.endpoint_id}.crews.example.com"
    minted: list[tuple[str, str]] = []

    async def listed(url: str, token: str) -> list[dict[str, Any]]:
        return [
            {"id": crew.id, "url": crew_url, "connected": True, "endpoint_id": crew.endpoint_id}
        ]

    async def mint(url: str, bearer: str, endpoint_id: str, **_: Any) -> cps.CrewAccessToken:
        minted.append((url, endpoint_id))
        assert bearer.startswith("pcs_pat_")
        return cps.CrewAccessToken("access-token", 2000.0, 240.0, 1700.0)

    monkeypatch.setattr(ps, "_relay_port", lambda request: ":7999")
    monkeypatch.setattr(client, "list_crews", listed)
    monkeypatch.setattr(cps, "create_crew_access_token", mint)
    status, answer = await env.call(
        "POST", f"/api/private-servers/{server['id']}/open", {"crewId": crew.id}
    )
    assert status == 200 and answer["via"] == "relay"
    host = urlsplit(answer["url"]).hostname or ""
    assert host.startswith(browser_origin.RELAY_ORIGIN_PREFIX) and answer["url"].endswith(":7999/")
    assert minted == [(env.url + "/cps", crew.endpoint_id)]
    browser_origin.close_all()
