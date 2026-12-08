"""The relay end to end: the shipped relay client, this server, and a Crew's web server.

The Crew side is the REAL ``kiro_crew.relay_client``: a ``RelayClient`` whose host
token comes from a ``LeaseHostTokenSource`` renewing against this server's ``/cps``
on loopback, handing requests to a Crew web server behind the gateway's own relay
ingress layers (``FakeCrew``). The access-token verifier reads this server's key
set through an injected fetch, so nothing leaves loopback.

The server's public URL is ``https://crews.example.com``, the only kind of issuer a
Crew verifies access tokens from. The lease answer names that host's relay URL, so
:class:`LoopbackDial` points the dial at the test server's loopback port, as DNS
would in a deployment; the token, its checks and every frame are unchanged.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, AsyncIterator, Optional

import aiohttp
import pytest
from private_crews_relay_helpers import (
    Clock,
    RelayServer,
    add_member,
    relay_context,
    relay_user,
    running_crew,
    until_connected,
)
from relay_client_helpers import FakeCrew, TopRng

from kiro_crew.dashboard.kiro_relay.caller import RelayCallerKind
from kiro_crew.private_crews.store import Crew, Member
from kiro_crew.relay_client.access_token import AccessTokenVerifier
from kiro_crew.relay_client.client import STATE_CONNECTED, RelayClient
from kiro_crew.relay_client.ingress import LoopbackIngress
from kiro_crew.relay_client.lease import TOKEN_TYPE_API_KEY, LeaseHostTokenSource
from kiro_crew.relay_client.protocol import WS_MESSAGE_MAX_BYTES
from kiro_crew.relay_client.token_source import (
    ConnectedPeople,
    HostCredential,
    NewTokenCallback,
    RelayConnected,
)
from kiro_crew.testing.wait import async_wait_until, await_until

pytestmark = pytest.mark.asyncio


async def _parked(delay: float) -> None:
    """The lease source's renewal timer: parked until the source is closed.

    Each test runs well inside one lease, so a renewal never comes due; a
    cancelled park is how ``aclose`` ends it.
    """
    await asyncio.Event().wait()


class LoopbackDial:
    """A host token source that dials *url* in place of the lease answer's ``hostUrl``."""

    def __init__(self, source: LeaseHostTokenSource, url: str) -> None:
        self.source = source
        self.url = url

    def _here(self, credential: HostCredential) -> HostCredential:
        return replace(credential, host_url=self.url)

    async def current(self) -> HostCredential:
        return self._here(await self.source.current())

    async def renew(self, *, host_token_requested: bool) -> HostCredential:
        return self._here(await self.source.renew(host_token_requested=host_token_requested))

    def on_new_token(self, callback: Optional[NewTokenCallback]) -> None:
        if callback is None:
            self.source.on_new_token(None)
            return

        async def _forward(credential: HostCredential) -> None:
            await callback(self._here(credential))

        self.source.on_new_token(_forward)

    def track_relay(
        self, connected: Optional[RelayConnected], people: Optional[ConnectedPeople] = None
    ) -> None:
        self.source.track_relay(connected, people)

    def relay_ready(self) -> None:
        self.source.relay_ready()

    async def aclose(self) -> None:
        await self.source.aclose()


class World:
    """The server, one team Crew hosted by the real relay client, and its people."""

    def __init__(
        self,
        server: RelayServer,
        crew: Crew,
        mate: Member,
        stranger: Member,
        web: FakeCrew,
        client: RelayClient,
        ingress: LoopbackIngress,
        source: LoopbackDial,
    ) -> None:
        self.server = server
        self.crew = crew
        self.mate = mate
        self.stranger = stranger
        self.web = web
        self.client = client
        self.ingress = ingress
        self.source = source
        self.host = server.crew_host(crew)
        self.origin = f"https://{self.host}"

    @property
    def session(self) -> aiohttp.ClientSession:
        assert self.server.session is not None
        return self.server.session

    async def cookie(self, member: Member, path: str = "/") -> str:
        ticket = self.server.ctx.store.create_ticket(member.id, self.crew.id, path, 60)
        async with self.session.get(
            f"{self.server.base}/_kiro/relay/redeem?ticket={ticket}",
            headers={"Host": self.host},
            allow_redirects=False,
        ) as response:
            assert response.status == 303, response.status
            assert response.headers["Location"] == path
            morsel = response.cookies["__Host-pcs_crew"]
            return f"__Host-pcs_crew={morsel.value}"

    def access_token(self, member: Member) -> str:
        token, _ = self.server.ctx.signer.mint_access_token(
            user=relay_user(member), endpoint_id=self.crew.endpoint_id
        )
        return token

    async def request(
        self, method: str, path: str, *, data: Any = None, **headers: str
    ) -> tuple[int, Any, bytes]:
        sent = {"Host": self.host, **{k.replace("_", "-"): v for k, v in headers.items()}}
        async with self.session.request(
            method, self.server.base + path, data=data, headers=sent, allow_redirects=False
        ) as response:
            return response.status, response.headers, await response.read()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@asynccontextmanager
async def open_world(tmp_path: Path, clock: Clock) -> AsyncIterator[World]:
    """The world, torn down inside the test: its tasks outlive no part of it."""
    ctx = relay_context(tmp_path / "server", clock)
    store = ctx.store
    owner = add_member(store, "owner")
    mate = add_member(store, "mate", groups=("eng",))
    stranger = add_member(store, "stranger")
    crew = running_crew(store, owner)
    store.add_share(crew.id, "group", mate.group_keys[0], owner.id)
    crew_key = store.rotate_crew_key(crew.id)

    async with RelayServer(ctx) as server, FakeCrew() as web:
        signer = ctx.signer

        async def key_set(url: str) -> bytes:
            assert url == "https://crews.example.com/.well-known/jwks.json"
            return json.dumps(signer.key_set()).encode()

        lease = LeaseHostTokenSource(
            lease_url=server.base + "/cps",
            credential="secret://PC_TEST_CREW_KEY",
            read_credential=lambda _ref: crew_key,
            token_type=TOKEN_TYPE_API_KEY,
            crew_version="0.0.0-test",
            home=tmp_path / "crew",
            rng=TopRng(),
            sleep=_parked,
        )
        source = LoopbackDial(lease, server.host_url)
        ingress = LoopbackIngress(
            "127.0.0.1",
            web.port,
            gateway=web.gateway,
            max_ws_message_bytes=WS_MESSAGE_MAX_BYTES,
            verifier=AccessTokenVerifier(fetch=key_set, clock=clock),
        )
        client = RelayClient(
            host_url=server.host_url,
            crew_url_for=lambda ep: f"https://{ep}.crews.example.com",
            token_source=source,
            ingress=ingress,
            client_version="0.0.0-test",
            rng=TopRng(),
        )
        await client.start()
        try:
            await until_connected(server, crew)
            await async_wait_until(
                lambda: client.state == STATE_CONNECTED,
                describe=lambda: f"the relay client to be connected ({client.state})",
            )
            yield World(server, crew, mate, stranger, web, client, ingress, source)
        finally:
            await await_until(asyncio.ensure_future(client.stop()), what="the client to stop")
            await ingress.aclose()
            await await_until(asyncio.ensure_future(source.aclose()), what="the lease release")


# -- the lease and the host leg -----------------------------------------------------------


async def test_the_lease_brings_the_crew_online(tmp_path: Path, clock: Clock) -> None:
    async with open_world(tmp_path, clock) as world:
        record = world.server.ctx.store.crew(world.crew.id)
        assert record is not None
        assert record.state == "running" and record.connected_at == world.server.ctx.clock()
        assert world.client.public_url == world.origin


async def test_a_stopped_client_takes_the_crew_offline(tmp_path: Path, clock: Clock) -> None:
    async with open_world(tmp_path, clock) as world:
        cookie = await world.cookie(world.mate)
        await await_until(asyncio.ensure_future(world.client.stop()), what="the client to stop")
        await until_connected(world.server, world.crew, want=False)
        status, _, body = await world.request("GET", "/api/sessions", Cookie=cookie)
        assert status == 502
        assert json.loads(body)["error"]["code"] == "crew_not_connected"


async def test_stopping_the_crew_releases_its_lease(tmp_path: Path, clock: Clock) -> None:
    async with open_world(tmp_path, clock) as world:
        store = world.server.ctx.store
        lease = store.lease(world.crew.id)
        assert lease is not None and lease.expires_at > clock.now
        await await_until(asyncio.ensure_future(world.client.stop()), what="the client to stop")
        await await_until(asyncio.ensure_future(world.source.aclose()), what="the release")
        held = store.lease(world.crew.id)
        assert held is None or held.expires_at <= clock.now
        await async_wait_until(
            lambda: getattr(store.crew(world.crew.id), "state", "") == "starting",
            describe=lambda: "the crew to read as starting once its connection ended",
        )


# -- browser viewers -----------------------------------------------------------------------


async def test_a_redeemed_cookie_reaches_the_crew_as_the_member(
    tmp_path: Path, clock: Clock
) -> None:
    async with open_world(tmp_path, clock) as world:
        cookie = await world.cookie(world.mate, "/api/sessions")
        status, headers, body = await world.request(
            "GET",
            "/api/sessions?view=all",
            Cookie=f"{cookie}; theme=dark",
            X_Kiro_Relay_User="u-0001.forged",
        )
        assert status == 200, body
        assert json.loads(body) == {"ok": True, "query": "view=all"}
        # The Crew's own cookies come back; the relay's never reaches the Crew.
        assert sorted(c.split("=", 1)[0] for c in headers.getall("Set-Cookie")) == [
            "kc_session",
            "kc_theme",
        ]
        (seen,) = world.web.seen
        caller = seen["caller"]
        assert caller is not None
        assert caller.kiro_user_id == relay_user(world.mate)
        assert caller.kind == RelayCallerKind.TEAMMATE
        assert (caller.email, caller.display_name) == ("mate@example.com", "Mate")
        assert "pcs_crew" not in seen["headers"].get("Cookie", "")
        assert "theme=dark" in seen["headers"].get("Cookie", "")
        # The Crew checked the access token the relay sent against this server's key set.
        assert (world.ingress.tokenless_frames, world.ingress.refused_tokens) == (0, 0)


async def test_the_launchs_owner_reaches_the_crew_as_its_owner_and_a_sharee_as_a_teammate(
    tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every Crew here binds as the relay's team kind; the launch contract names the
    one person the Crew treats as its owner over this server's own relay."""
    # add_member keys a member by its name, so the owner's id is known up front.
    owner_id = add_member(relay_context(tmp_path / "probe", clock).store, "owner").id
    monkeypatch.setenv("KIROCREW_PRIVATE_CREWS_URL", "https://crews.example.com")
    monkeypatch.setenv("KIROCREW_PRIVATE_CREWS_OWNER", owner_id)
    async with open_world(tmp_path, clock) as world:
        owner = world.server.ctx.store.member(world.crew.owner_id)
        assert owner is not None and relay_user(owner) == owner_id
        expected = ((owner, RelayCallerKind.OWNER), (world.mate, RelayCallerKind.TEAMMATE))
        for member, kind in expected:
            cookie = await world.cookie(member, "/api/sessions")
            status, _h, body = await world.request("GET", "/api/sessions", Cookie=cookie)
            assert status == 200, body
            caller = world.web.seen[-1]["caller"]
            assert (caller.kiro_user_id, caller.kind) == (relay_user(member), kind)


async def test_a_streamed_response_arrives_whole(tmp_path: Path, clock: Clock) -> None:
    async with open_world(tmp_path, clock) as world:
        world.web.stream_bytes = 300 * 1024
        cookie = await world.cookie(world.mate)
        status, _, body = await world.request("GET", "/stream", Cookie=cookie)
        assert status == 200
        expected = b"".join(
            bytes([sent // 1024 % 251]) * min(16 * 1024, world.web.stream_bytes - sent)
            for sent in range(0, world.web.stream_bytes, 16 * 1024)
        )
        assert body == expected


async def test_a_request_body_reaches_the_crew(tmp_path: Path, clock: Clock) -> None:
    async with open_world(tmp_path, clock) as world:
        cookie = await world.cookie(world.mate)
        payload = bytes(range(256)) * 600
        status, _, body = await world.request(
            "POST", "/upload", data=payload, Cookie=cookie, Origin=world.origin
        )
        assert status == 200, body
        assert json.loads(body) == {"bytes": len(payload), "head": payload[:16].decode("latin-1")}


async def test_a_cookie_write_from_another_origin_never_reaches_the_crew(
    tmp_path: Path, clock: Clock
) -> None:
    async with open_world(tmp_path, clock) as world:
        cookie = await world.cookie(world.mate)
        status, _, _ = await world.request(
            "POST", "/upload", data=b"x", Cookie=cookie, Origin="https://evil.example.com"
        )
        assert status == 403
        assert world.web.seen == []


async def test_a_websocket_echoes_through_both_legs(tmp_path: Path, clock: Clock) -> None:
    async with open_world(tmp_path, clock) as world:
        cookie = await world.cookie(world.mate)
        ws = await world.session.ws_connect(
            world.server.base + "/ws",
            headers={"Host": world.host, "Cookie": cookie, "Origin": world.origin},
        )
        try:
            await ws.send_str("hello crew")
            msg = await await_until(asyncio.ensure_future(ws.receive()), what="the text echo")
            assert (msg.type, msg.data) == (aiohttp.WSMsgType.TEXT, "hello crew")
            await ws.send_bytes(b"\x00\x01\x02")
            msg = await await_until(asyncio.ensure_future(ws.receive()), what="the binary echo")
            assert (msg.type, msg.data) == (aiohttp.WSMsgType.BINARY, b"\x00\x01\x02")
        finally:
            await ws.close()
        (seen,) = world.web.seen
        assert seen["caller"].kiro_user_id == relay_user(world.mate)


# -- machine viewers and refusals ---------------------------------------------------------


async def test_an_access_token_reaches_the_crew_as_its_member(tmp_path: Path, clock: Clock) -> None:
    async with open_world(tmp_path, clock) as world:
        token = world.access_token(world.mate)
        status, _, body = await world.request(
            "GET", "/api/sessions", Kiro_Relay_Authorization=f"Bearer {token}"
        )
        assert status == 200, body
        (seen,) = world.web.seen
        assert seen["caller"].kiro_user_id == relay_user(world.mate)
        assert "Kiro-Relay-Authorization" not in seen["headers"]


async def test_a_member_without_access_is_refused_both_ways_in(
    tmp_path: Path, clock: Clock
) -> None:
    async with open_world(tmp_path, clock) as world:
        ticket = world.server.ctx.store.create_ticket(world.stranger.id, world.crew.id, "/", 60)
        async with world.session.get(
            f"{world.server.base}/_kiro/relay/redeem?ticket={ticket}",
            headers={"Host": world.host},
            allow_redirects=False,
        ) as response:
            assert response.status == 403
            assert "Set-Cookie" not in response.headers
        token = world.access_token(world.stranger)
        status, _, body = await world.request(
            "GET", "/api/sessions", Kiro_Relay_Authorization=f"Bearer {token}"
        )
        assert status == 403
        assert json.loads(body)["error"]["code"] == "crew_access_not_granted"
        assert world.web.seen == []


async def test_an_unshared_member_loses_the_crew_on_the_next_request(
    tmp_path: Path, clock: Clock
) -> None:
    async with open_world(tmp_path, clock) as world:
        cookie = await world.cookie(world.mate)
        assert (await world.request("GET", "/api/sessions", Cookie=cookie))[0] == 200
        store = world.server.ctx.store
        for share in store.shares(world.crew.id):
            store.remove_share(world.crew.id, share.id)
        status, _, _ = await world.request("GET", "/api/sessions", Cookie=cookie)
        assert status == 403
        assert len(world.web.seen) == 1
