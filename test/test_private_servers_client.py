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
    normalize_server_url,
    private_server_rows,
    server_id_for,
)
from kiro_crew.dashboard.handlers import private_servers as ps
from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_servers import store
from kiro_crew.private_servers.flows import FLOW_TTL_SECONDS, Flows

REDIRECT = "http://127.0.0.1:7999/settings/remote-crew"


class Env:
    def __init__(self, ctx: ServerContext, server: TestClient, gateway: TestClient) -> None:
        self.ctx, self.server, self.gateway = ctx, server, gateway
        self.url = ctx.config.public_url
        self.owner = True
        self.locked = False

    async def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        async with self.gateway.request(method, path, json=body) as response:
            return response.status, await response.json()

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
            "POST", "/api/private-servers/connect", {"url": self.url, "redirectUri": REDIRECT}
        )
        assert status == 200, started
        assert started["pasteCode"] is False
        status, _, headers = await self.approve(started["authorizeUrl"], browser)
        assert status == 303
        back = urlsplit(headers["Location"])
        assert back.geturl().startswith(REDIRECT)
        query = {k: v[0] for k, v in parse_qs(back.query).items()}
        assert query["state"] == started["state"]
        status, done = await self.call(
            "POST", "/api/private-servers/connect/finish", query | {"code": query["code"]}
        )
        assert status == 200, done
        return dict(done["server"])


@pytest_asyncio.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    ctx = make_ctx(tmp_path / "server", Clock())
    ctx.orchestrator = FakeOrchestrator(ctx)
    monkeypatch.setattr(ps, "_flows", Flows())
    async with running(ctx) as server:
        ctx.hub = FakeHub()
        ctx.config = dataclasses.replace(
            ctx.config, public_url=f"http://127.0.0.1:{server.server.port}"
        )
        app = web.Application()
        app.router.add_get("/api/private-servers", ps.api_private_servers)
        app.router.add_post("/api/private-servers/probe", ps.api_private_servers_probe)
        app.router.add_post("/api/private-servers/connect", ps.api_private_servers_connect)
        app.router.add_post(
            "/api/private-servers/connect/finish", ps.api_private_servers_connect_finish
        )
        app.router.add_get("/api/private-servers/crews", ps.api_private_servers_crews)
        app.router.add_delete("/api/private-servers/{server_id}", ps.api_private_server_delete)
        app.router.add_post("/api/private-servers/{server_id}/open", ps.api_private_server_open)
        gateway = TestClient(TestServer(app))
        await gateway.start_server()
        state = Env(ctx, server, gateway)

        async def owner(request: web.Request, operation: str) -> Any:
            return None if state.owner else web.json_response({"code": "owner_only"}, status=403)

        monkeypatch.setattr(ps, "require_owner_dashboard_request", owner)
        monkeypatch.setattr(ps, "local_enable_locked", lambda control: state.locked)
        try:
            yield state
        finally:
            await gateway.close()
    ctx.store.close()


def _team_crew(env: Env, owner_email: str, name: str, share_with: str = "") -> Any:
    owner = env.ctx.store.members_by_email(owner_email)[0]
    crew = env.ctx.store.create_crew(
        name=name, kind="team", owner_id=owner.id, profile_id="std", max_per_owner=10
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


@pytest.mark.asyncio
async def test_a_finish_spends_its_flow(env: Env) -> None:
    status, started = await env.call(
        "POST", "/api/private-servers/connect", {"url": env.url, "redirectUri": REDIRECT}
    )
    _, _, headers = await env.approve(started["authorizeUrl"])
    query = {k: v[0] for k, v in parse_qs(urlsplit(headers["Location"]).query).items()}
    assert (await env.call("POST", "/api/private-servers/connect/finish", query))[0] == 200
    status, again = await env.call("POST", "/api/private-servers/connect/finish", query)
    assert status == 409 and again["code"] == "FLOW_EXPIRED"


@pytest.mark.asyncio
async def test_a_wrong_code_is_the_servers_refusal(env: Env) -> None:
    status, started = await env.call(
        "POST", "/api/private-servers/connect", {"url": env.url, "redirectUri": REDIRECT}
    )
    status, answer = await env.call(
        "POST",
        "/api/private-servers/connect/finish",
        {"state": started["state"], "code": "pcc_not-a-code"},
    )
    assert status == 400 and answer["code"] == "invalid_grant"
    assert store.servers() == []


@pytest.mark.asyncio
async def test_without_a_loopback_page_the_person_pastes_a_code(env: Env) -> None:
    status, started = await env.call(
        "POST",
        "/api/private-servers/connect",
        {"url": env.url, "redirectUri": "https://phone.example.com/settings"},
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
    mine = _team_crew(env, "ada@corp.example", "Ada's crew")
    shared = _team_crew(env, "bob@corp.example", "Bob's team", share_with="ada@corp.example")
    _team_crew(env, "bob@corp.example", "Not shared")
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
    assert crews["Bob's team"]["ownerName"] == "Bob"
    assert crews["Bob's team"]["endpointId"] == shared.endpoint_id


@pytest.mark.asyncio
async def test_open_answers_the_servers_one_time_link(env: Env) -> None:
    await env.person()
    crew = _team_crew(env, "ada@corp.example", "Ada's crew")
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
    other = _team_crew(env, "bob@corp.example", "Bob's private team")
    server = await env.connect()
    status, answer = await env.call(
        "POST", f"/api/private-servers/{server['id']}/open", {"crewId": other.id}
    )
    assert status == 404 and answer["code"] == "not_found"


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


def test_server_urls_are_normalized() -> None:
    assert normalize_server_url("https://Crews.Example.com:443/") == "https://crews.example.com"
    assert normalize_server_url("http://localhost:8123") == "http://localhost:8123"
    assert normalize_server_url("http://[::1]:9") == "http://[::1]:9"
    for bad in ("http://crews.example.com", "https://u@h", "https://h/p", "https://h#x", 3):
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


def test_flows_expire_and_spend_once() -> None:
    now = [100.0]
    flows = Flows(clock=lambda: now[0])
    first = flows.start("https://a", "A", REDIRECT)
    assert flows.spend(first.state) is not None
    assert flows.spend(first.state) is None
    second = flows.start("https://a", "A", REDIRECT)
    now[0] += FLOW_TTL_SECONDS + 1
    assert flows.spend(second.state) is None


@pytest.mark.asyncio
async def test_a_local_browser_opens_an_https_crew_through_the_relay_viewer(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.private_servers import client
    from kiro_crew.relay_viewer import browser_origin, cps

    await env.person()
    crew = _team_crew(env, "ada@corp.example", "Ada's crew")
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
