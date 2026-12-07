"""Draining a hosted Crew before a stop or restart, and holding its viewers across one.

The relay half runs the real relay on loopback with a scripted Crew side
(``CrewSide``); the reconciler half runs against a fake hub and backend, pass by
pass, so nothing here waits on time.
"""

from __future__ import annotations

import asyncio
import base64
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any

import aiohttp
import pytest
import pytest_asyncio
from private_crews_relay_helpers import (
    INSTANCE,
    OTHER_INSTANCE,
    Clock,
    CrewSide,
    RelayServer,
    add_member,
    connected,
    host_dial,
    leased_host_token,
    relay_context,
    running_crew,
    until_connected,
)

from kiro_crew import hosted_drain
from kiro_crew.private_crews.config import SandboxProfile, parse_config
from kiro_crew.private_crews.context import DrainingHub, ServerContext
from kiro_crew.private_crews.relay.restarts import CLOSE_CREW_RESTARTING
from kiro_crew.private_crews.sandboxes import base
from kiro_crew.private_crews.sandboxes.base import LaunchSpec, SandboxReport
from kiro_crew.private_crews.sandboxes.kubernetes import KubernetesBackend
from kiro_crew.private_crews.sandboxes.orchestrator import SandboxOrchestrator
from kiro_crew.private_crews.store import Crew, Store
from kiro_crew.relay_client.protocol import FEATURE_CREW_DRAIN
from kiro_crew.testing.wait import async_wait_until, await_until

DRAIN = ("flow-credit", FEATURE_CREW_DRAIN)


# -- the relay: drains -----------------------------------------------------------------------


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest_asyncio.fixture
async def server(tmp_path: Path, clock: Clock):
    async with RelayServer(relay_context(tmp_path, clock)) as srv:
        yield srv


class Setup:
    def __init__(self, server: RelayServer) -> None:
        store = server.ctx.store
        self.server = server
        self.owner = add_member(store, "owner")
        self.crew = running_crew(store, self.owner, kind="team")
        self.host = server.crew_host(self.crew)
        self.origin = f"https://{self.host}"

    async def cookie(self) -> str:
        ticket = self.server.ctx.store.create_ticket(self.owner.id, self.crew.id, "/", 60)
        session = self.server.session
        assert session is not None
        async with session.get(
            self.server.base + f"/_kiro/relay/redeem?ticket={ticket}",
            headers={"Host": self.host},
            allow_redirects=False,
        ) as response:
            assert response.status == 303
            jar: SimpleCookie = SimpleCookie()
            jar.load(response.headers["Set-Cookie"])
        (name,) = jar.keys()
        return f"{name}={jar[name].value}"

    async def get(self, path: str, cookie: str) -> tuple[int, Any, bytes]:
        session = self.server.session
        assert session is not None
        async with session.get(
            self.server.base + path, headers={"Host": self.host, "Cookie": cookie}
        ) as response:
            return response.status, response.headers, await response.read()

    async def websocket(self, cookie: str) -> aiohttp.ClientWebSocketResponse:
        session = self.server.session
        assert session is not None
        return await session.ws_connect(
            self.server.base + "/api/ws",
            headers={"Host": self.host, "Cookie": cookie, "Origin": self.origin},
        )


@pytest_asyncio.fixture
async def setup(server: RelayServer) -> Setup:
    return Setup(server)


async def _answer(side: CrewSide, sid: int, body: bytes = b"ok") -> None:
    await side.send(
        {
            "type": "response",
            "id": sid,
            "status": 200,
            "headers": {"content-type": "text/plain"},
            "body": base64.b64encode(body).decode(),
            "bodyBase64": True,
        }
    )


@pytest.mark.asyncio
async def test_the_hub_asks_the_crew_to_drain_and_returns_its_answer(setup: Setup) -> None:
    side = await connected(setup.server, setup.crew, features=DRAIN)
    hub = setup.server.hub
    assert isinstance(hub, DrainingHub) and hub.can_drain(setup.crew.endpoint_id)
    asked = asyncio.ensure_future(hub.drain(setup.crew.endpoint_id, 600, reason="restart"))
    frame = await side.recv_type("crew-drain")
    assert frame["deadlineSeconds"] in (599, 600) and frame["reason"] == "restart"
    await side.send({"type": "crew-drained", "outcome": "drained"})
    assert await await_until(asked) == "drained"


@pytest.mark.asyncio
async def test_a_crew_that_did_not_agree_the_drain_cannot_be_drained(setup: Setup) -> None:
    await connected(setup.server, setup.crew, features=("flow-credit",))
    assert not setup.server.hub.can_drain(setup.crew.endpoint_id)


@pytest.mark.asyncio
async def test_a_drain_that_loses_its_connection_ends_as_disconnected(setup: Setup) -> None:
    side = await connected(setup.server, setup.crew, features=DRAIN)
    hub = setup.server.hub
    hub.restarts.reconnect_grace = 0.0
    asked = asyncio.ensure_future(hub.drain(setup.crew.endpoint_id, 600))
    await side.recv_type("crew-drain")
    await side.ws.close()
    assert await await_until(asked) == "disconnected"


@pytest.mark.asyncio
async def test_a_drain_is_asked_again_on_the_connection_that_replaced_it(setup: Setup) -> None:
    side = await connected(setup.server, setup.crew, features=DRAIN)
    hub = setup.server.hub
    asked = asyncio.ensure_future(hub.drain(setup.crew.endpoint_id, 600))
    await side.recv_type("crew-drain")
    again = await host_dial(setup.server, leased_host_token(setup.server.ctx, setup.crew))
    await again.hello(DRAIN)
    assert (await again.recv_type("crew-drain"))["deadlineSeconds"] <= 600
    await again.send({"type": "crew-drained", "outcome": "timeout"})
    assert await await_until(asked) == "timeout"


# -- the relay: holds ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_request_sent_during_a_restart_is_held_and_answered_by_the_new_crew(
    setup: Setup,
) -> None:
    old = await connected(setup.server, setup.crew, features=DRAIN)
    cookie = await setup.cookie()
    hub = setup.server.hub
    hub.begin_restart_hold(setup.crew.endpoint_id, 60)
    await old.ws.close()
    await until_connected(setup.server, setup.crew, want=False)
    pending = asyncio.ensure_future(setup.get("/api/status", cookie))
    await async_wait_until(lambda: hub.restarts._holds[setup.crew.endpoint_id].held == 1)
    # The old Crew released its lease on the way out; the new one comes up and connects.
    assert setup.server.ctx.store.release_lease(setup.crew.id, INSTANCE)
    new = await host_dial(
        setup.server, leased_host_token(setup.server.ctx, setup.crew, OTHER_INSTANCE)
    )
    await new.hello(DRAIN)
    frame = await new.recv_type("request")
    assert frame["path"] == "/api/status"
    await _answer(new, frame["id"], b"back")
    status, _, body = await await_until(pending)
    assert (status, body) == (200, b"back")
    assert not hub.restarting(setup.crew.endpoint_id)


@pytest.mark.asyncio
async def test_a_message_posted_during_a_restart_reaches_the_new_crew_whole(
    setup: Setup,
) -> None:
    old = await connected(setup.server, setup.crew, features=DRAIN)
    cookie = await setup.cookie()
    hub = setup.server.hub
    hub.begin_restart_hold(setup.crew.endpoint_id, 60)
    await old.ws.close()
    await until_connected(setup.server, setup.crew, want=False)
    session = setup.server.session
    assert session is not None

    async def post() -> tuple[int, bytes]:
        async with session.post(
            setup.server.base + "/api/chat",
            data=b'{"message":"hello"}',
            headers={"Host": setup.host, "Cookie": cookie, "Origin": setup.origin},
        ) as response:
            return response.status, await response.read()

    pending = asyncio.ensure_future(post())
    await async_wait_until(lambda: hub.restarts._holds[setup.crew.endpoint_id].held == 1)
    assert setup.server.ctx.store.release_lease(setup.crew.id, INSTANCE)
    new = await host_dial(
        setup.server, leased_host_token(setup.server.ctx, setup.crew, OTHER_INSTANCE)
    )
    await new.hello(DRAIN)
    frame = await new.recv_type("request")
    chunk = await new.recv_type("request-chunk")
    await new.recv_type("request-end")
    assert (frame["method"], frame["path"]) == ("POST", "/api/chat")
    assert base64.b64decode(chunk["data"]) == b'{"message":"hello"}'
    await _answer(new, frame["id"], b"sent")
    assert await await_until(pending) == (200, b"sent")


@pytest.mark.asyncio
async def test_past_the_hold_bounds_a_request_gets_503_with_retry_after(setup: Setup) -> None:
    cookie = await setup.cookie()
    hub = setup.server.hub
    hub.restarts.held_per_crew = 0
    hub.begin_restart_hold(setup.crew.endpoint_id, 60)
    status, headers, body = await setup.get("/api/status", cookie)
    assert status == 503 and headers["Retry-After"] == "5"
    assert b"crew_restarting" in body
    # A wait that runs out is the same answer.
    hub.restarts.held_per_crew = 32
    hub.restarts.hold_wait_max = 0.0
    status, headers, body = await setup.get("/api/status", cookie)
    assert status == 503 and b"crew_restarting" in body


@pytest.mark.asyncio
async def test_without_a_hold_a_disconnected_crew_still_answers_not_connected(
    setup: Setup,
) -> None:
    cookie = await setup.cookie()
    status, _, body = await setup.get("/api/status", cookie)
    assert status == 502 and b"crew_not_connected" in body


@pytest.mark.asyncio
async def test_viewer_websockets_close_with_the_restarting_code(setup: Setup) -> None:
    side = await connected(setup.server, setup.crew, features=DRAIN)
    cookie = await setup.cookie()
    ws = await setup.websocket(cookie)
    await side.recv_type("ws-upgrade")
    setup.server.hub.begin_restart_hold(setup.crew.endpoint_id, 60)
    await side.ws.close()
    msg = await await_until(asyncio.ensure_future(ws.receive()))
    assert (msg.type, msg.data, msg.extra) == (
        aiohttp.WSMsgType.CLOSE,
        CLOSE_CREW_RESTARTING,
        "crew restarting",
    )
    # An upgrade during the gap is accepted and closed the same way.
    await until_connected(setup.server, setup.crew, want=False)
    again = await setup.websocket(cookie)
    msg = await await_until(asyncio.ensure_future(again.receive()))
    assert (msg.type, msg.data) == (aiohttp.WSMsgType.CLOSE, CLOSE_CREW_RESTARTING)


# -- the reconciler ---------------------------------------------------------------------------

ISSUER = "https://crews.example.com"


class FakeBackend:
    name = "runner"

    def __init__(self) -> None:
        self.state = base.SANDBOX_RUNNING
        self.calls: list[str] = []

    async def ensure_running(self, crew: Crew, profile: SandboxProfile, launch: LaunchSpec):
        self.calls.append("start")
        self.state = base.SANDBOX_STARTING
        return SandboxReport(base.SANDBOX_STARTING)

    async def ensure_stopped(self, crew: Crew, profile: SandboxProfile):
        self.calls.append("stop")
        self.state = base.SANDBOX_STOPPED
        return SandboxReport(base.SANDBOX_STOPPED)

    async def destroy(self, crew: Crew, profile: SandboxProfile) -> None:
        self.calls.append("destroy")

    async def status(self, crew: Crew, profile: SandboxProfile):
        return SandboxReport(self.state)

    async def keepalive(self, crew: Crew, profile: SandboxProfile) -> None:
        self.calls.append("keepalive")


class FakeDrainingHub:
    """A hub whose Crews drain when the test says so."""

    def __init__(self) -> None:
        self.connected: set[str] = set()
        self.asked: list[tuple[str, int, str]] = []
        self.answer: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self.holds: list[tuple[str, float]] = []
        self.disconnected: list[str] = []

    def is_connected(self, endpoint_id: str) -> bool:
        return endpoint_id in self.connected

    def connected_people(self, endpoint_id: str) -> int:
        return 0

    async def disconnect(self, endpoint_id: str, *, code: int, reason: str) -> None:
        self.disconnected.append(endpoint_id)
        self.connected.discard(endpoint_id)

    def can_drain(self, endpoint_id: str) -> bool:
        return endpoint_id in self.connected

    async def drain(self, endpoint_id: str, seconds: int, *, reason: str = "stop") -> str:
        self.asked.append((endpoint_id, seconds, reason))
        return await self.answer

    def begin_restart_hold(self, endpoint_id: str, seconds: float) -> None:
        self.holds.append((endpoint_id, seconds))

    def restarting(self, endpoint_id: str) -> bool:
        return any(ep == endpoint_id for ep, _ in self.holds)


class World:
    def __init__(self, tmp_path: Path, drain_seconds: int = 600) -> None:
        self.clock = Clock()
        config = parse_config(
            {
                "public_url": ISSUER,
                "auth": {"dev_login": False, "providers": [_PROVIDER]},
                "sandboxes": {
                    "drain_seconds": drain_seconds,
                    "restart_hold_seconds": 90,
                    "profiles": [{"id": "std", "backend": "runner", "image": "x/crew:1"}],
                },
            },
            tmp_path,
        )
        store = Store(tmp_path / "state.db", clock=self.clock)
        from kiro_crew.private_crews.tokens import Signer

        self.ctx = ServerContext(
            config=config,
            store=store,
            signer=Signer.load_or_create(tmp_path, ISSUER, config.region, clock=self.clock),
            clock=self.clock,
        )
        self.hub = FakeDrainingHub()
        self.ctx.hub = self.hub
        self.backend = FakeBackend()
        self.orch = SandboxOrchestrator(self.ctx, {"runner": self.backend}, clock=self.clock)
        owner = add_member(store, "owner")
        self.crew = running_crew(store, owner)
        store.update_crew(self.crew.id, state="running")
        self.hub.connected.add(self.crew.endpoint_id)

    def crew_now(self) -> Crew:
        crew = self.ctx.store.crew(self.crew.id)
        assert crew is not None
        return crew

    async def drained(self, outcome: str = "drained") -> None:
        self.hub.answer.set_result(outcome)
        await async_wait_until(lambda: self.crew.id in self.orch._drained)


_PROVIDER = {"id": "okta", "issuer": "https://example.okta.com", "client_id": "abc"}


@pytest_asyncio.fixture
async def world(tmp_path: Path):
    w = World(tmp_path)
    yield w
    await w.orch.close()
    w.ctx.store.close()


@pytest.mark.asyncio
async def test_a_restart_drains_first_then_stops_holds_and_relaunches(world: World) -> None:
    await world.orch.restart(world.crew, actor="m")
    # The API answers at once; nothing is stopped yet.
    assert world.backend.calls == []
    await world.orch.reconcile_crew(world.crew.id)
    assert world.crew_now().state == "draining"
    await async_wait_until(lambda: world.hub.asked)
    assert world.hub.asked == [(world.crew.endpoint_id, 600, "restart")]
    assert world.backend.calls == ["keepalive"]
    # Another pass while it drains changes nothing.
    await world.orch.reconcile_crew(world.crew.id)
    assert world.backend.calls == ["keepalive"] and len(world.hub.asked) == 1
    await world.drained()
    world.backend.calls.clear()
    await world.orch.reconcile_crew(world.crew.id)
    assert world.backend.calls == ["stop"]
    assert world.hub.holds == [(world.crew.endpoint_id, 90)]
    assert world.hub.disconnected == [world.crew.endpoint_id]
    await world.orch.reconcile_crew(world.crew.id)
    assert world.backend.calls == ["stop", "start"]
    assert world.crew_now().desired == "running"


@pytest.mark.asyncio
async def test_a_drain_that_runs_out_still_stops(world: World) -> None:
    await world.orch.stop(world.crew, actor="m")
    await world.orch.reconcile_crew(world.crew.id)
    assert world.crew_now().state == "draining"
    await world.drained("timeout")
    world.backend.calls.clear()
    await world.orch.reconcile_crew(world.crew.id)
    assert world.backend.calls == ["stop"]
    assert world.crew_now().state == "stopped"
    # A plain stop opens no restart hold.
    assert world.hub.holds == []


@pytest.mark.asyncio
async def test_a_draining_sandbox_is_kept_alive_until_its_drain_ends(world: World) -> None:
    # An E2B sandbox pauses when its timeout passes; a drain must not run into it.
    world.orch._last_keepalive[world.crew.id] = world.clock()
    await world.orch.stop(world.crew, actor="m")
    await world.orch.reconcile_crew(world.crew.id)
    assert world.backend.calls == ["keepalive"]
    await world.orch.reconcile_crew(world.crew.id)
    assert world.backend.calls == ["keepalive"]  # at most once per keepalive period
    world.clock.now += world.orch.keepalive_seconds
    await world.orch.reconcile_crew(world.crew.id)
    assert world.backend.calls == ["keepalive", "keepalive"]
    await world.drained()
    await world.orch.reconcile_crew(world.crew.id)
    assert world.backend.calls == ["keepalive", "keepalive", "stop"]


@pytest.mark.asyncio
async def test_a_crew_that_cannot_drain_stops_at_once(world: World) -> None:
    world.hub.connected.discard(world.crew.endpoint_id)
    await world.orch.stop(world.crew, actor="m")
    await world.orch.reconcile_crew(world.crew.id)
    assert world.hub.asked == []
    assert world.backend.calls == ["stop"]


@pytest.mark.asyncio
async def test_drain_seconds_zero_restarts_at_once(tmp_path: Path) -> None:
    w = World(tmp_path, drain_seconds=0)
    try:
        await w.orch.restart(w.crew, actor="m")
        assert w.backend.calls == ["stop"] and w.hub.asked == []
    finally:
        await w.orch.close()
        w.ctx.store.close()


@pytest.mark.asyncio
async def test_a_draining_crew_keeps_draining_when_its_connection_comes_back(
    world: World,
) -> None:
    from kiro_crew.private_crews.relay.hub import _mark_connected, _mark_disconnected

    await world.orch.stop(world.crew, actor="m")
    await world.orch.restart(world.crew, actor="m")
    await world.orch.reconcile_crew(world.crew.id)
    store = world.ctx.store
    _mark_disconnected(store, world.crew.id)
    _mark_connected(store, world.crew.id, world.clock())
    assert world.crew_now().state == "draining"


@pytest.mark.asyncio
async def test_the_crew_view_says_restarting_while_it_drains(world: World) -> None:
    from kiro_crew.private_crews.api_crews import _with_hub

    view = {"endpoint_id": world.crew.endpoint_id, "desired": "running", "state": "draining"}
    assert _with_hub(world.ctx, dict(view))["restarting"] is True
    assert _with_hub(world.ctx, {**view, "desired": "stopped"})["restarting"] is False
    world.hub.holds.append((world.crew.endpoint_id, 90))
    assert _with_hub(world.ctx, {**view, "state": "starting"})["restarting"] is True


# -- the launch and the backends' grace -----------------------------------------------------------


def _launch(drain_seconds: int, tmp_path: Path) -> tuple[Any, Crew, SandboxProfile, LaunchSpec]:
    config = parse_config(
        {
            "public_url": ISSUER,
            "auth": {"providers": [_PROVIDER]},
            "sandboxes": {
                "drain_seconds": drain_seconds,
                "profiles": [{"id": "std", "backend": "kubernetes", "image": "x/crew:1"}],
            },
        },
        tmp_path,
    )
    store = Store(tmp_path / "state.db", clock=Clock())
    crew = running_crew(store, add_member(store, "owner"))
    store.close()
    profile = config.profile("std")
    assert profile is not None

    async def mint() -> str:
        return "pck_" + "a" * 43

    async def identity() -> dict[str, str]:
        return {}

    return config, crew, profile, LaunchSpec.build(config, crew, profile, mint, identity)


def test_the_launch_carries_the_drain_bound(tmp_path: Path) -> None:
    _, _, _, launch = _launch(450, tmp_path)
    assert launch.env[hosted_drain.ENV_DRAIN_SECONDS] == "450"
    assert hosted_drain.configured_seconds(launch.env) == 450


def test_a_pod_is_given_its_drain_and_its_shutdown_to_stop(tmp_path: Path) -> None:
    _, crew, profile, launch = _launch(450, tmp_path)
    pod = KubernetesBackend._pod(crew, "crews", base.sandbox_name(crew.id), profile, launch)
    assert pod["spec"]["terminationGracePeriodSeconds"] == 450 + base.STOP_MARGIN_SECONDS
    assert base.STOP_MARGIN_SECONDS > 20  # the gateway's own bounded shutdown fits in it


def test_the_drain_bound_sizes_every_engines_stop() -> None:
    from kiro_crew.private_crews.sandboxes import runner_engines

    env = {hosted_drain.ENV_DRAIN_SECONDS: "600"}
    assert base.launch_stop_grace(env) == 600 + base.STOP_MARGIN_SECONDS
    assert base.launch_stop_grace({}) == runner_engines.STOP_GRACE == base.STOP_MARGIN_SECONDS


@pytest.mark.asyncio
async def test_a_container_crew_stops_with_its_own_timeout(tmp_path: Path, monkeypatch) -> None:
    from kiro_crew.private_crews.sandboxes import runner_engines

    calls: list[list[str]] = []

    async def run(argv: list[str], *, timeout: float = 0) -> tuple[int, str]:
        calls.append(list(argv))
        if argv[1] == "inspect" and "StopTimeout" in argv[3]:
            return 0, "630\n"
        if argv[1:3] == ["network", "inspect"]:
            return 0, ""
        return 0, ""

    monkeypatch.setattr(runner_engines, "run_command", run)
    monkeypatch.setattr(runner_engines.shutil, "which", lambda name: "/usr/bin/" + name)
    engine = runner_engines.ContainerEngine("docker", tmp_path)
    name = "kc-" + "a" * 20
    launch = runner_engines.Launch(
        crew_id="c-" + "a" * 20,
        name=name,
        image="x/crew:1",
        env={hosted_drain.ENV_DRAIN_SECONDS: "600"},
    )
    await engine.start(launch)
    run_argv = next(a for a in calls if a[1] == "run")
    assert run_argv[run_argv.index("--stop-timeout") + 1] == "630"
    await engine.stop(name)
    stop_argv = next(a for a in calls if a[1] == "stop")
    assert stop_argv[stop_argv.index("--time") + 1] == "630"


@pytest.mark.asyncio
async def test_a_process_crew_is_given_its_drain_to_stop(tmp_path: Path, monkeypatch) -> None:
    from kiro_crew import platform_compat
    from kiro_crew.private_crews.sandboxes import runner_engines

    graces: list[float] = []

    async def reap(proc: Any, *, grace: float) -> None:
        graces.append(grace)

    monkeypatch.setattr(platform_compat, "terminate_and_reap", reap)
    engine = runner_engines.ProcessEngine(tmp_path)
    name = "kc-" + "b" * 20

    class Child:
        returncode = None

    engine._children[name] = Child()  # type: ignore[assignment]
    engine._graces[name] = base.launch_stop_grace({hosted_drain.ENV_DRAIN_SECONDS: "600"})
    await engine.stop(name)
    assert graces == [600 + base.STOP_MARGIN_SECONDS]


def test_an_unknown_drain_bound_in_config_is_refused(tmp_path: Path) -> None:
    from kiro_crew.private_crews.config import ConfigError

    for bad in (-1, 86401, "600", True):
        with pytest.raises(ConfigError):
            _launch(bad, tmp_path)  # type: ignore[arg-type]
