"""Two replicas of the server sharing one database, on loopback.

Each replica is the server's front layer and relay part with its own
:class:`~kiro_crew.private_crews.cluster.Cluster`, on a socket bound first so its
replica URL names its port. Both open the same records (a SQLite file here; the
records are the same on PostgreSQL) and the shared signing key, so a Crew's host
leg can land on one replica and a viewer's request on the other, as a load
balancer spreads them.
"""

from __future__ import annotations

import asyncio
import base64
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web
from private_crews_relay_helpers import (
    Clock,
    CrewSide,
    add_member,
    bound_socket,
    leased_host_token,
    raw_config,
    relay_user,
    running_crew,
)

from kiro_crew.private_crews.cluster import AUTH_HEADER, INTERNAL_PREFIX, Cluster
from kiro_crew.private_crews.cluster_state import SharedLimiter, SharedPending
from kiro_crew.private_crews.config import parse_config
from kiro_crew.private_crews.context import CONTEXT_KEY, ServerContext
from kiro_crew.private_crews.relay import install
from kiro_crew.private_crews.relay.hub import RelayHubImpl
from kiro_crew.private_crews.secret_box import SecretBox
from kiro_crew.private_crews.server import _cluster_lifecycle, front_middleware
from kiro_crew.private_crews.store import Crew, Store
from kiro_crew.private_crews.tokens import Signer
from kiro_crew.testing.wait import async_wait_until, await_until

pytestmark = pytest.mark.asyncio

SECRET = "s" * 40


@dataclass(frozen=True)
class _Login:
    nonce: str
    expires_at: float


class Replica:
    """One replica: the front layer, the relay and its cluster membership."""

    def __init__(self, home: Path, clock: Clock, box: SecretBox, name: str) -> None:
        self.sock = bound_socket()
        port = self.sock.getsockname()[1]
        config = parse_config(raw_config("https://crews.example.com"), home)
        store = Store(home / "state.db", clock=clock)
        signer = Signer.load_or_create_shared(
            store, box, config.public_url, config.region, clock=clock
        )
        self.ctx = ServerContext(config=config, store=store, signer=signer, clock=clock)
        self.cluster = Cluster(
            self.ctx,
            replica_url=f"http://127.0.0.1:{port}",
            secret=SECRET,
            replica_id=name,
            heartbeat_seconds=0.05,
        )
        self.ctx.cluster = self.cluster
        self.app = web.Application(middlewares=[front_middleware])
        self.app[CONTEXT_KEY] = self.ctx
        self.app.cleanup_ctx.append(_cluster_lifecycle(self.ctx))
        self.hub: RelayHubImpl = install(self.app, self.ctx)
        self._runner: Optional[web.AppRunner] = None
        self.session: Optional[aiohttp.ClientSession] = None
        self.port = port

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def host_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/_relay/host"

    async def start(self) -> None:
        self._runner = web.AppRunner(self.app, handle_signals=False)
        await self._runner.setup()
        await web.SockSite(self._runner, self.sock).start()
        self.session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())

    async def close(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
        if self.session is not None:
            await self.session.close()
        self.ctx.store.close()

    def crew_host(self, crew: Crew) -> str:
        return f"{crew.endpoint_id}.{self.ctx.config.crew_domain}"

    async def request(
        self, method: str, path: str, *, host: str, **headers: str
    ) -> tuple[int, Any, bytes]:
        assert self.session is not None
        async with self.session.request(
            method,
            self.base + path,
            headers={"Host": host, **{k.replace("_", "-"): v for k, v in headers.items()}},
            allow_redirects=False,
        ) as response:
            return response.status, response.headers, await response.read()


@pytest_asyncio.fixture
async def pair(tmp_path: Path):
    clock = Clock()
    box = SecretBox(os.urandom(32))
    a = Replica(tmp_path, clock, box, "replica-a")
    b = Replica(tmp_path, clock, box, "replica-b")
    await a.start()
    await b.start()
    try:
        yield a, b
    finally:
        await b.close()
        await a.close()


async def _connected(replica: Replica, crew: Crew) -> CrewSide:
    assert replica.session is not None
    ws = await replica.session.ws_connect(
        replica.host_url,
        headers={
            "Authorization": f"Bearer {leased_host_token(replica.ctx, crew)}",
            "Host": "crews.example.com",
        },
        autoping=True,
    )
    side = CrewSide(ws)
    await side.hello()
    await async_wait_until(
        lambda: replica.hub.connection(crew.endpoint_id) is not None,
        describe=lambda: "the crew to attach",
    )
    return side


async def _cookie(replica: Replica, member: Any, crew: Crew) -> str:
    ticket = replica.ctx.store.create_ticket(member.id, crew.id, "/", 60)
    status, headers, _ = await replica.request(
        "GET", f"/_kiro/relay/redeem?ticket={ticket}", host=replica.crew_host(crew)
    )
    assert status == 303, status
    return headers["Set-Cookie"].split(";", 1)[0]


async def test_both_replicas_share_one_signing_key(pair) -> None:
    a, b = pair
    assert a.ctx.signer.kid == b.ctx.signer.kid
    assert a.ctx.signer.key_set() == b.ctx.signer.key_set()


async def test_a_viewer_on_one_replica_reaches_a_crew_connected_to_the_other(pair) -> None:
    a, b = pair
    store = a.ctx.store
    owner = add_member(store, "owner")
    crew = running_crew(store, owner)
    side = await _connected(a, crew)
    await async_wait_until(
        lambda: b.hub.is_connected(crew.endpoint_id),
        describe=lambda: "the other replica to see the crew's route",
    )
    cookie = await _cookie(b, owner, crew)

    pending = asyncio.ensure_future(
        b.request("GET", "/api/sessions?limit=5", host=b.crew_host(crew), Cookie=cookie)
    )
    frame = await side.recv_type("request")
    await side.send(
        {
            "type": "response",
            "id": frame["id"],
            "status": 200,
            "headers": {"content-type": "text/plain"},
            "body": base64.b64encode(b"from the crew").decode(),
            "bodyBase64": True,
        }
    )
    status, _, body = await await_until(pending)
    assert (status, body) == (200, b"from the crew")
    assert (frame["path"], frame["query"]) == ("/api/sessions", "limit=5")
    assert frame["user"] == relay_user(owner)
    assert b.hub.connection(crew.endpoint_id) is None


async def test_a_redial_to_the_other_replica_moves_the_route_and_closes_the_old_leg(
    pair,
) -> None:
    a, b = pair
    owner = add_member(a.ctx.store, "owner")
    crew = running_crew(a.ctx.store, owner)
    old = await _connected(a, crew)
    new = await _connected(b, crew)
    route = b.ctx.store.route(crew.endpoint_id)
    assert route is not None and route.replica_id == "replica-b"
    # The old replica closes its leg as replaced at its next heartbeat, and its
    # ending does not take the route from the new one.
    await async_wait_until(
        lambda: a.hub.connection(crew.endpoint_id) is None,
        describe=lambda: "the replaced leg to leave its replica",
    )
    code, _ = await old.closed()
    assert code == 4409
    assert b.hub.connection(crew.endpoint_id) is not None and not new.ws.closed
    route = b.ctx.store.route(crew.endpoint_id)
    assert route is not None and route.replica_id == "replica-b"
    await async_wait_until(
        lambda: a.hub.is_connected(crew.endpoint_id),
        describe=lambda: "the old replica to read the crew's new route",
    )
    crew_now = b.ctx.store.crew(crew.id)
    assert crew_now is not None and crew_now.connected_at > 0


async def test_an_internal_call_must_be_signed_by_a_replica(pair) -> None:
    a, b = pair
    assert a.session is not None
    url = a.base + INTERNAL_PREFIX + "hub.recheck_viewers"
    async with a.session.post(url, json={}) as response:
        assert response.status == 403
    forged = "v1.replica-b.1.deadbeef"
    async with a.session.post(url, json={}, headers={AUTH_HEADER: forged}) as response:
        assert response.status == 403
    answers = await b.cluster.broadcast("hub.recheck_viewers", {"endpoint_id": "e" * 26})
    assert isinstance(answers, list)


async def test_a_request_claiming_to_be_handed_over_must_be_signed(pair) -> None:
    a, _b = pair
    status, _, _ = await a.request(
        "GET", "/", host="crews.example.com", **{AUTH_HEADER: "v1.replica-b.1.00"}
    )
    assert status == 403


async def test_sign_in_state_is_shared_across_replicas(pair) -> None:
    a, b = pair
    pending_a = SharedPending(a.ctx.store, "test-login", _Login, limit=10)
    pending_b = SharedPending(b.ctx.store, "test-login", _Login, limit=10)
    key = pending_a.add(_Login("n-1", 1e12))
    # Taken once, from whichever replica the callback lands on.
    assert pending_b.pop(key) == _Login("n-1", 1e12)
    assert pending_a.pop(key) is None

    limit_a = SharedLimiter(a.ctx.store, "test-login", limit=2, window_seconds=60)
    limit_b = SharedLimiter(b.ctx.store, "test-login", limit=2, window_seconds=60)
    limit_a.fail("ada@example.com")
    limit_b.fail("ada@example.com")
    assert limit_a.retry_after("ada@example.com") > 0
    limit_b.clear("ada@example.com")
    assert limit_a.retry_after("ada@example.com") == 0


async def test_a_stopped_replica_leaves_the_cluster(pair) -> None:
    a, b = pair
    live = {r.id for r in a.ctx.store.live_replicas()}
    assert live == {"replica-a", "replica-b"}
    await b.cluster.stop()
    assert {r.id for r in a.ctx.store.live_replicas()} == {"replica-a"}
