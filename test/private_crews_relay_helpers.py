"""Shared fixtures for the Private Shared Crews relay tests.

``relay_context`` builds a server context on a temporary home with one injected
clock for the store, the signer and the server. ``RelayServer`` runs the relay
part (``private_crews.relay.install``) on loopback port 0, or on a socket the test
bound first when the server's public URL must name its own port. ``host_dial``
opens a host leg the way a Crew's relay client does, so a test can script the
Crew's side frame by frame.
"""

from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path
from typing import Any, Optional

import aiohttp
from aiohttp import web

from kiro_crew.private_crews import ids
from kiro_crew.private_crews.config import parse_config
from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_crews.lease_service import LEASE_SECONDS, host_token_subject
from kiro_crew.private_crews.relay import install
from kiro_crew.private_crews.relay.host_leg import HostLegTimings
from kiro_crew.private_crews.relay.hub import RelayHubImpl
from kiro_crew.private_crews.store import Crew, Member, Store
from kiro_crew.private_crews.tokens import Signer
from kiro_crew.testing.wait import async_wait_until, await_until

ISSUER = "https://crews.example.com"
INSTANCE = "3f2b8c1e-7a4d-4e9b-9c61-2d5a8f0e4b17"
OTHER_INSTANCE = "9d0c4e2a-1b7f-4a63-8e25-6f3b1c9d7a02"
FIXTURES = Path(__file__).parent / "fixtures" / "relay_protocol_v1"


def fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


class Clock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def raw_config(public_url: str) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "public_url": public_url,
        "sandboxes": {
            "profiles": [{"id": "std", "backend": "kubernetes", "image": "ghcr.io/example/crew:1"}]
        },
    }
    if public_url.startswith("https://"):
        raw["auth"] = {
            "providers": [
                {
                    "id": "okta",
                    "issuer": "https://example.okta.com",
                    "client_id": "abc",
                    "client_secret": "env:PC_TEST_UNUSED",
                }
            ]
        }
    else:
        raw["auth"] = {"dev_login": True}
    return raw


def relay_context(home: Path, clock: Clock, public_url: str = ISSUER) -> ServerContext:
    config = parse_config(raw_config(public_url), home)
    return ServerContext(
        config=config,
        store=Store(home / "state.db", clock=clock),
        signer=Signer.load_or_create(home, config.public_url, config.region, clock=clock),
        clock=clock,
    )


def add_member(store: Store, name: str, *, groups: tuple[str, ...] = ()) -> Member:
    return store.upsert_member(
        provider="okta",
        issuer="https://example.okta.com",
        subject=f"sub-{name}",
        email=f"{name}@example.com",
        email_verified=True,
        name=name.title(),
        groups=groups,
        make_admin=False,
    )


def running_crew(store: Store, owner: Member, *, kind: str = "team", name: str = "Crew") -> Crew:
    crew = store.create_crew(
        name=name, kind=kind, owner_id=owner.id, profile_id="std", max_per_owner=50
    )
    updated = store.update_crew(crew.id, desired="running", state="starting")
    assert updated is not None
    return updated


def leased_host_token(ctx: ServerContext, crew: Crew, instance: str = INSTANCE) -> str:
    """Hold *crew*'s lease for *instance* and mint its host token, as a renewal would."""
    held, _ = ctx.store.hold_lease(crew.id, instance, LEASE_SECONDS)
    assert held is not None
    token, claims = ctx.signer.mint_host_token(
        endpoint_id=crew.endpoint_id,
        kind=crew.kind,
        subject=host_token_subject(crew),
        instance_id=instance,
    )
    ctx.store.record_host_token(crew.id, instance, claims.jti, claims.expires_at)
    return token


def bound_socket() -> socket.socket:
    """A loopback socket on port 0, bound and kept, so its port can go in a URL first."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    return sock


class RelayServer:
    """The relay part of the server on loopback."""

    def __init__(
        self,
        ctx: ServerContext,
        *,
        timings: Optional[HostLegTimings] = None,
        sock: Optional[socket.socket] = None,
    ) -> None:
        self.ctx = ctx
        self.app = web.Application()
        self.hub: RelayHubImpl = install(self.app, ctx, timings=timings)
        self._sock = sock
        self._runner: Optional[web.AppRunner] = None
        self.port = 0
        self.session: Optional[aiohttp.ClientSession] = None

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def host_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/_relay/host"

    async def __aenter__(self) -> "RelayServer":
        self._runner = web.AppRunner(self.app, handle_signals=False)
        await self._runner.setup()
        site: web.BaseSite
        if self._sock is not None:
            site = web.SockSite(self._runner, self._sock)
        else:
            site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        server = site._server
        assert server is not None
        self.port = server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        self.session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
        if self.session is not None:
            await self.session.close()
        self.ctx.store.close()

    def crew_host(self, crew: Crew) -> str:
        return f"{crew.endpoint_id}.{self.ctx.config.crew_domain}"

    async def cps(
        self, target: str, body: dict[str, Any], *, bearer: str = "", token_type: str = ""
    ) -> tuple[int, dict[str, Any], "aiohttp.typedefs.LooseHeaders"]:
        assert self.session is not None
        headers = {
            "Content-Type": "application/x-amz-json-1.0",
            "X-Amz-Target": f"KiroControlPlaneBearerService.{target}",
        }
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        if token_type:
            headers["TokenType"] = token_type
        async with self.session.post(
            self.base + "/cps", data=json.dumps(body), headers=headers
        ) as response:
            payload = await response.json(content_type=None)
            return response.status, payload, response.headers


class CrewSide:
    """The Crew's end of one host leg, scripted by the test."""

    def __init__(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        self.ws = ws

    async def send(self, frame: dict[str, Any]) -> None:
        await self.ws.send_str(json.dumps(frame))

    async def recv(self, *, skip_pings: bool = True) -> dict[str, Any]:
        while True:
            msg = await await_until(
                asyncio.ensure_future(self.ws.receive()), what="a frame from the relay"
            )
            if msg.type != aiohttp.WSMsgType.TEXT:
                raise AssertionError(f"the relay ended the host leg: {msg.type} {msg.data}")
            frame = json.loads(msg.data)
            if skip_pings and frame.get("type") == "ping":
                continue
            return frame

    async def recv_type(self, kind: str) -> dict[str, Any]:
        frame = await self.recv()
        assert frame["type"] == kind, frame
        return frame

    async def closed(self) -> tuple[Optional[int], str]:
        """Read until the relay closes; its close code and reason."""
        while True:
            msg = await await_until(
                asyncio.ensure_future(self.ws.receive()), what="the relay to close"
            )
            if msg.type == aiohttp.WSMsgType.CLOSE:
                return msg.data, msg.extra or ""
            if msg.type == aiohttp.WSMsgType.CLOSED:
                return self.ws.close_code, ""
            if msg.type == aiohttp.WSMsgType.CLOSING:
                continue

    async def hello(self, features: tuple[str, ...] = ()) -> dict[str, Any]:
        await self.send(
            {"type": "hello", "protocolVersion": 1, "mode": "http", "features": list(features)}
        )
        return await self.recv_type("ready")


async def host_dial(server: RelayServer, token: str) -> CrewSide:
    assert server.session is not None
    ws = await server.session.ws_connect(
        server.host_url, headers={"Authorization": f"Bearer {token}"}, autoping=True
    )
    return CrewSide(ws)


async def connected(server: RelayServer, crew: Crew, features: tuple[str, ...] = ()) -> CrewSide:
    """A ready host leg for *crew*, attached in the hub."""
    side = await host_dial(server, leased_host_token(server.ctx, crew))
    await side.hello(features)
    await until_connected(server, crew)
    return side


async def until_connected(server: RelayServer, crew: Crew, want: bool = True) -> None:
    await async_wait_until(
        lambda: server.hub.is_connected(crew.endpoint_id) == want,
        describe=lambda: f"the hub to see the crew {'connected' if want else 'gone'}",
    )


def relay_user(member: Member) -> str:
    return ids.relay_user_id(member.id)
