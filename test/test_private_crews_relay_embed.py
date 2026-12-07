"""The viewer leg for an embedded open: a console's iframe reaching a Crew through the relay.

An ``open`` with an embed grant mints a ticket that carries it; redeeming that ticket
makes an embedded viewer session. These tests drive the real relay part with a
scripted Crew side and read what crosses: the viewer cookie's attributes, the relay's
own framing header, the access token's embed claims, and what ends the session.
"""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from private_crews_relay_helpers import (
    ISSUER,
    Clock,
    CrewSide,
    RelayServer,
    add_member,
    connected,
    raw_config,
    running_crew,
)

from kiro_crew.private_crews.config import parse_config
from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_crews.store import EmbedGrant, Store
from kiro_crew.private_crews.tokens import Signer
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.asyncio

CONSOLE = "https://console.example.com"
GRANT = EmbedGrant(CONSOLE, ("chat", "sessions"))


def _context(home: Path, clock: Clock, origins: tuple[str, ...] = (CONSOLE,)) -> ServerContext:
    raw = raw_config(ISSUER)
    raw["embedding"] = {"allowed_origins": list(origins)}
    config = parse_config(raw, home)
    return ServerContext(
        config=config,
        store=Store(home / "state.db", clock=clock),
        signer=Signer.load_or_create(home, config.public_url, config.region, clock=clock),
        clock=clock,
    )


@pytest_asyncio.fixture
async def server(tmp_path: Path):
    async with RelayServer(_context(tmp_path, Clock())) as srv:
        yield srv


class World:
    def __init__(self, server: RelayServer) -> None:
        store = server.ctx.store
        self.server = server
        self.owner = add_member(store, "owner")
        self.crew = running_crew(store, self.owner, kind="personal")
        self.host = server.crew_host(self.crew)

    async def get(self, path: str, **headers: str) -> tuple[int, Any, bytes]:
        session = self.server.session
        assert session is not None
        headers.setdefault("Host", self.host)
        async with session.get(
            self.server.base + path, headers=headers, allow_redirects=False
        ) as response:
            return response.status, response.headers, await response.read()

    async def redeem(self, embed: EmbedGrant | None, path: str = "/embed/chat") -> Any:
        ticket = self.server.ctx.store.create_ticket(self.owner.id, self.crew.id, path, 60, embed)
        status, headers, _ = await self.get(f"/_kiro/relay/redeem?ticket={ticket}")
        assert status == 303, status
        return headers

    @staticmethod
    def cookie_pair(headers: Any) -> str:
        # Read by hand: SimpleCookie drops a whole cookie it sees Partitioned on.
        return str(headers["Set-Cookie"]).split(";", 1)[0].strip()


@pytest_asyncio.fixture
async def world(server: RelayServer) -> World:
    return World(server)


async def _answer(side: CrewSide, sid: int) -> None:
    await side.send(
        {
            "type": "response",
            "id": sid,
            "status": 200,
            "headers": {"content-type": "text/plain"},
            "body": base64.b64encode(b"ok").decode(),
            "bodyBase64": True,
        }
    )


def _claims(token: str) -> dict[str, Any]:
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


async def test_an_embedded_redeem_sets_a_partitioned_cross_site_cookie(world: World) -> None:
    headers = await world.redeem(GRANT)
    cookie = headers["Set-Cookie"]
    assert cookie.startswith("__Host-pcs_crew=")
    assert "SameSite=None" in cookie and "Secure" in cookie and "Partitioned" in cookie
    assert "HttpOnly" in cookie
    assert headers["Location"] == "/embed/chat"
    assert headers["Content-Security-Policy"] == f"frame-ancestors 'self' {CONSOLE}"


async def test_an_ordinary_redeem_keeps_the_lax_cookie_and_no_framing(world: World) -> None:
    headers = await world.redeem(None, path="/chat")
    cookie = headers["Set-Cookie"]
    assert "SameSite=Lax" in cookie and "Partitioned" not in cookie
    assert "Content-Security-Policy" not in headers


async def test_the_access_token_carries_the_embed_grant_only_for_that_session(
    world: World,
) -> None:
    side = await connected(world.server, world.crew)
    embedded = world.cookie_pair(await world.redeem(GRANT))
    ordinary = world.cookie_pair(await world.redeem(None, path="/chat"))

    tokens = []
    for cookie in (embedded, ordinary, embedded):
        pending = asyncio.ensure_future(world.get("/api/embed/context", Cookie=cookie))
        frame = await side.recv_type("request")
        await side.recv_type("request-end")
        await _answer(side, frame["id"])
        status, _, _ = await await_until(pending)
        assert status == 200
        world.server.ctx.signer.verify_access_token(frame["accessToken"])
        tokens.append(frame["accessToken"])

    grant = _claims(tokens[0])
    assert grant["embed_origin"] == CONSOLE
    assert grant["embed_components"] == "chat,sessions"
    assert "embed_origin" not in _claims(tokens[1])
    assert "embed_components" not in _claims(tokens[1])
    # Cached per grant: the embedded session reuses its own token, never the other.
    assert tokens[2] == tokens[0] != tokens[1]


async def test_the_starting_page_of_an_embedded_session_may_be_framed_by_its_console(
    world: World,
) -> None:
    embedded = world.cookie_pair(await world.redeem(GRANT))
    status, headers, _ = await world.get("/embed/chat", Cookie=embedded, Accept="text/html")
    assert status == 503
    assert headers["Content-Security-Policy"] == f"frame-ancestors 'self' {CONSOLE}"

    ordinary = world.cookie_pair(await world.redeem(None, path="/chat"))
    status, headers, _ = await world.get("/chat", Cookie=ordinary, Accept="text/html")
    assert status == 503 and "Content-Security-Policy" not in headers


async def test_a_console_the_server_stopped_allowing_ends_its_sessions(
    world: World,
) -> None:
    gone = EmbedGrant("https://old.example.com", ("chat",))
    embedded = world.cookie_pair(await world.redeem(gone))
    status, _, body = await world.get("/embed/chat", Cookie=embedded)
    assert status == 403
    assert json.loads(body)["error"]["code"] == "embed_revoked"


async def test_a_loopback_dev_server_keeps_the_lax_cookie_for_an_embedded_session(
    tmp_path: Path,
) -> None:
    from aiohttp import web

    from kiro_crew.private_crews.relay.viewer_leg import set_viewer_cookie

    raw = raw_config("http://127.0.0.1:8443")
    raw["embedding"] = {"allowed_origins": ["http://localhost:3000"]}
    config = parse_config(raw, tmp_path)
    response = web.Response()
    set_viewer_cookie(response, config, "sid", EmbedGrant("http://localhost:3000", ("chat",)))
    cookie = response.cookies["pcs_crew"].OutputString()
    assert "SameSite=Lax" in cookie and "Secure" not in cookie and "Partitioned" not in cookie
