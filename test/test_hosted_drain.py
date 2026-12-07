"""A hosted Crew's drain (``kiro_crew.hosted_drain``): finish work, then stop."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from relay_client_helpers import OWNER, TOKEN, ready_frame

from kiro_crew import hosted_drain
from kiro_crew.hosted_drain import (
    HOLDER,
    OUTCOME_DRAINED,
    OUTCOME_TIMEOUT,
    PHASE_DRAINING,
    PHASE_IDLE,
    PHASE_RESTARTING,
    HostedDrain,
)
from kiro_crew.relay_client import protocol
from kiro_crew.relay_client.connection import HostConnection, RelayTimings
from kiro_crew.relay_client.protocol import FrameError, parse_inbound
from kiro_crew.relay_client.token_source import HostCredential
from kiro_crew.testing.wait import async_wait_until, await_until

BOUND = 600


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Sessions:
    def __init__(self) -> None:
        self.paused = 0

    async def pause_turn_admission_for_update(self) -> bool:
        self.paused += 1
        return True


class Orchestrator:
    """The census a drain reads, and the pause holder it sets."""

    def __init__(self, turns: int = 0, background: int = 0) -> None:
        self.turns = turns
        self.background = background
        self.sessions = Sessions()
        self._update_pause_holder: Any = None
        self.released = 0

    def _in_flight_work_counts(self) -> tuple[int, int]:
        return self.turns, self.background

    async def _finish_auto_update_apply(self) -> None:
        self.released += 1
        self._update_pause_holder = None


class State:
    def __init__(self) -> None:
        self.frames: list[tuple[str, dict[str, Any]]] = []

    def broadcast_ws(self, msg_type: str, data: dict[str, Any]) -> None:
        self.frames.append((msg_type, dict(data)))


def make(orch: Orchestrator, state: State, clock: Clock, sleep: Any) -> HostedDrain:
    return HostedDrain(orch, state, bound_seconds=BOUND, clock=clock, sleep=sleep, poll_seconds=1.0)


@pytest.mark.asyncio
async def test_a_drain_lets_a_running_turn_finish_then_reports_drained() -> None:
    clock, state = Clock(), State()
    orch = Orchestrator(turns=1, background=1)
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        # Each poll is one step of the work: the job ends, then the turn.
        sleeps.append(seconds)
        clock.now += seconds
        if orch.background:
            orch.background = 0
        else:
            orch.turns = 0

    drain = make(orch, state, clock, sleep)
    outcome = await await_until(asyncio.ensure_future(drain.drain(300)))
    assert outcome == OUTCOME_DRAINED
    assert sleeps == [1.0, 1.0]
    # Admission closed through the restart's own pause, held under the drain's name.
    assert orch.sessions.paused == 1 and orch._update_pause_holder == HOLDER
    phases = [data["phase"] for kind, data in state.frames if kind == hosted_drain.FRAME]
    assert phases == [PHASE_DRAINING, PHASE_RESTARTING]
    assert drain.ended() and drain.refuses_sends()


@pytest.mark.asyncio
async def test_a_drain_ends_at_its_bound_with_work_still_running() -> None:
    clock, state = Clock(), State()
    orch = Orchestrator(turns=2)

    async def sleep(seconds: float) -> None:
        clock.now += seconds

    drain = make(orch, state, clock, sleep)
    assert await await_until(asyncio.ensure_future(drain.drain(30))) == OUTCOME_TIMEOUT
    assert clock.now == 1030.0


@pytest.mark.asyncio
async def test_the_launch_bound_caps_what_the_server_asks_for() -> None:
    clock, state = Clock(), State()
    orch = Orchestrator(turns=1)

    async def sleep(seconds: float) -> None:
        clock.now += seconds

    drain = make(orch, state, clock, sleep)
    assert await await_until(asyncio.ensure_future(drain.drain(10 * BOUND))) == OUTCOME_TIMEOUT
    assert clock.now == 1000.0 + BOUND


@pytest.mark.asyncio
async def test_an_idle_crew_drains_without_waiting() -> None:
    clock, state = Clock(), State()

    async def sleep(seconds: float) -> None:
        raise AssertionError("an idle Crew never waits")

    drain = make(Orchestrator(), state, clock, sleep)
    assert await await_until(asyncio.ensure_future(drain.drain(BOUND))) == OUTCOME_DRAINED


@pytest.mark.asyncio
async def test_a_second_ask_joins_the_running_drain() -> None:
    clock, state = Clock(), State()
    orch = Orchestrator(turns=1)
    gate = asyncio.Event()

    async def sleep(seconds: float) -> None:
        await gate.wait()
        orch.turns = 0

    drain = make(orch, state, clock, sleep)
    first = asyncio.ensure_future(drain.drain(BOUND))
    second = asyncio.ensure_future(drain.drain(BOUND))
    await async_wait_until(lambda: drain.phase == PHASE_DRAINING)
    gate.set()
    assert await await_until(asyncio.ensure_future(asyncio.gather(first, second))) == [
        OUTCOME_DRAINED,
        OUTCOME_DRAINED,
    ]
    assert orch.sessions.paused == 1


@pytest.mark.asyncio
async def test_a_new_send_is_refused_while_the_crew_drains() -> None:
    clock, state = Clock(), State()
    orch = Orchestrator(turns=1)
    gate = asyncio.Event()

    async def sleep(seconds: float) -> None:
        await gate.wait()
        orch.turns = 0

    state._hosted_drain = make(orch, state, clock, sleep)  # type: ignore[attr-defined]
    app = web.Application()
    app["state"] = state
    request = make_mocked_request("POST", "/api/chat", app=app)
    assert hosted_drain.refuse_send(request) is None
    task = asyncio.ensure_future(state._hosted_drain.drain(BOUND))  # type: ignore[attr-defined]
    await async_wait_until(lambda: state._hosted_drain.phase == PHASE_DRAINING)  # type: ignore[attr-defined]
    refused = hosted_drain.refuse_send(request)
    assert refused is not None and refused.status == 503
    assert json.loads(refused.text or "{}")["code"] == "crew_restarting"
    assert refused.headers["Retry-After"] == "10"
    gate.set()
    await await_until(asyncio.ensure_future(task))


@pytest.mark.asyncio
async def test_a_drain_no_stop_follows_reopens_admission() -> None:
    clock, state = Clock(), State()
    orch = Orchestrator()
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    drain = HostedDrain(
        orch, state, bound_seconds=BOUND, clock=clock, sleep=sleep, release_after=300.0
    )
    await await_until(asyncio.ensure_future(drain.drain(BOUND)))
    drain.arm_release()
    assert drain._release is not None
    await await_until(asyncio.ensure_future(drain._release))
    assert waits == [300.0]
    assert orch.released == 1 and orch._update_pause_holder is None
    assert drain.phase == PHASE_IDLE and not drain.refuses_sends()
    assert state.frames[-1] == (hosted_drain.FRAME, {"phase": PHASE_IDLE, "reason": "stop"})


@pytest.mark.asyncio
async def test_sigterm_drains_first_then_stops() -> None:
    clock, state = Clock(), State()
    orch = Orchestrator(turns=1)
    stopped = asyncio.Event()

    async def sleep(seconds: float) -> None:
        orch.turns = 0

    state._hosted_drain = make(orch, state, clock, sleep)  # type: ignore[attr-defined]
    assert hosted_drain.begin_shutdown(state, stopped.set) is True
    await await_until(stopped)
    assert state._hosted_drain.outcome == OUTCOME_DRAINED  # type: ignore[attr-defined]
    # A drain that already ended (the server asked first) is not run twice.
    assert hosted_drain.begin_shutdown(state, stopped.set) is False


def test_sigterm_on_a_crew_with_no_drain_is_the_plain_shutdown() -> None:
    assert hosted_drain.begin_shutdown(State(), lambda: None) is False


def test_the_drain_bound_comes_from_the_launch_environment() -> None:
    env = hosted_drain.ENV_DRAIN_SECONDS
    assert hosted_drain.configured_seconds({}) == 0
    assert hosted_drain.configured_seconds({env: "600"}) == 600
    assert hosted_drain.configured_seconds({env: "-5"}) == 0
    assert hosted_drain.configured_seconds({env: "10e9"}) == 0
    assert hosted_drain.configured_seconds({env: "999999"}) == hosted_drain.MAX_DRAIN_SECONDS
    state = State()
    hosted_drain.wire(state, Orchestrator(), {env: "0"})
    assert hosted_drain.drain_of(state) is None
    hosted_drain.wire(state, Orchestrator(), {env: "120"})
    drain = hosted_drain.drain_of(state)
    assert drain is not None and drain.bound_seconds == 120


# -- the relay extension frames -------------------------------------------------------


def test_crew_drain_frames_parse_and_refuse() -> None:
    frame = parse_inbound(json.dumps(protocol.build_crew_drain(600)))
    assert (frame["deadlineSeconds"], protocol.crew_drain_reason(frame)) == (600, "restart")
    stop = parse_inbound(json.dumps(protocol.build_crew_drain(0, protocol.DRAIN_REASON_STOP)))
    assert protocol.crew_drain_reason(stop) == "stop"
    # A reason this side does not know reads as a stop, the wording that promises less.
    odd = parse_inbound(json.dumps({"type": "crew-drain", "deadlineSeconds": 5, "reason": "x"}))
    assert protocol.crew_drain_reason(odd) == "stop"
    for bad in (-1, protocol.CREW_DRAIN_MAX_SECONDS + 1, "600", True, None):
        with pytest.raises(FrameError) as caught:
            parse_inbound(json.dumps({"type": "crew-drain", "deadlineSeconds": bad}))
        assert caught.value.code == "invalid_message"
    with pytest.raises(FrameError):
        parse_inbound(json.dumps({"type": "crew-drain", "deadlineSeconds": 5, "reason": 1}))
    with pytest.raises(ValueError):
        protocol.build_crew_drain(-1)
    with pytest.raises(ValueError):
        protocol.build_crew_drain(5, "pause")


def test_crew_drained_carries_one_of_two_outcomes() -> None:
    for outcome in (OUTCOME_DRAINED, OUTCOME_TIMEOUT):
        frame = protocol.build_crew_drained(outcome)
        assert protocol.crew_drained_outcome(frame) == outcome
    for bad in ({"type": "crew-drained", "outcome": "maybe"}, {"type": "crew-drained"}):
        with pytest.raises(FrameError):
            protocol.crew_drained_outcome(bad)
    with pytest.raises(ValueError):
        protocol.build_crew_drained("maybe")


def test_hello_offers_the_drain_extension_only_when_asked() -> None:
    assert protocol.FEATURE_CREW_DRAIN not in protocol.build_hello(client_version="1")["features"]
    hello = protocol.build_hello(client_version="1", extra_features=(protocol.FEATURE_CREW_DRAIN,))
    assert hello["features"] == [*protocol.OFFERED_FEATURES, protocol.FEATURE_CREW_DRAIN]


@pytest.mark.asyncio
async def test_the_relay_handler_drains_and_arms_the_release(monkeypatch) -> None:
    monkeypatch.setenv(hosted_drain.ENV_DRAIN_SECONDS, "60")
    clock, state = Clock(), State()

    async def sleep(seconds: float) -> None:
        await asyncio.Event().wait()  # the release waits until the test ends

    drain = make(Orchestrator(), state, clock, sleep)
    state._hosted_drain = drain  # type: ignore[attr-defined]
    handler = hosted_drain.relay_handler(state)
    assert handler is not None
    assert await await_until(asyncio.ensure_future(handler(60, "restart"))) == OUTCOME_DRAINED
    assert state.frames[-1] == ("crew_restart", {"phase": "restarting", "reason": "restart"})
    assert drain._release is not None
    drain._release.cancel()
    monkeypatch.delenv(hosted_drain.ENV_DRAIN_SECONDS)
    assert hosted_drain.relay_handler(state) is None


class _RelaySocket:
    """The relay's side of a client connection: records each frame the client sends."""

    closed = False

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_str(self, text: str) -> None:
        self.sent.append(json.loads(text))


def _client_connection(drain: Any) -> tuple[Any, _RelaySocket]:
    socket = _RelaySocket()
    conn = HostConnection(
        session=MagicMock(),
        url="ws://127.0.0.1:9/v1/host",
        credential=HostCredential(TOKEN, crew_kind="personal", owner_user_id=OWNER),
        ingress=MagicMock(),
        binding=("personal", OWNER),
        client_version="0.0.0-test",
        timings=RelayTimings(),
        drain=drain,
    )
    conn._ws = socket  # type: ignore[assignment]
    return conn, socket


@pytest.mark.asyncio
async def test_the_client_drains_on_ask_and_answers_crew_drained() -> None:
    asked: list[tuple[int, str]] = []
    release = asyncio.Event()

    async def drain(seconds: int, reason: str) -> str:
        asked.append((seconds, reason))
        await release.wait()
        return OUTCOME_TIMEOUT

    conn, socket = _client_connection(drain)
    ready = {**ready_frame(), "features": [*ready_frame()["features"], "crew-drain"]}
    assert await conn._dispatch(json.dumps(ready)) is None
    assert protocol.FEATURE_CREW_DRAIN in conn.features
    ask = json.dumps(protocol.build_crew_drain(120))
    assert await conn._dispatch(ask) is None
    # A second ask while the first is awaited is answered by the same drain.
    assert await conn._dispatch(ask) is None
    await async_wait_until(lambda: asked)
    release.set()
    await async_wait_until(lambda: any(f["type"] == "crew-drained" for f in socket.sent))
    assert asked == [(120, "restart")]
    assert [f for f in socket.sent if f["type"] == "crew-drained"] == [
        {"type": "crew-drained", "outcome": "timeout"}
    ]


@pytest.mark.asyncio
async def test_a_client_that_did_not_agree_the_drain_refuses_the_ask() -> None:
    async def drain(seconds: int, reason: str) -> str:
        raise AssertionError("never asked")

    conn, socket = _client_connection(drain)
    assert await conn._dispatch(json.dumps(ready_frame())) is None
    assert protocol.FEATURE_CREW_DRAIN not in conn.features
    await conn._dispatch(json.dumps(protocol.build_crew_drain(120)))
    assert [f.get("code") for f in socket.sent if f["type"] == "error"] == ["unsupported_frame"]
