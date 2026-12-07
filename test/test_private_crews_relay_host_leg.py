"""The relay's host leg (``GET /_relay/host``), driven frame by frame as a Crew would.

The Crew's side here is a plain WebSocket client the test scripts, so every rule of
the leg is pinned on its own: the plain 401, hello and ready, replacement, keepalive,
token frames, the streams it multiplexes and the bounds on what it buffers. The real
relay client against this leg is ``test_private_crews_relay_e2e.py``.
"""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path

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
    fixture,
    host_dial,
    leased_host_token,
    relay_context,
    running_crew,
    until_connected,
)

from kiro_crew.private_crews.lease_service import LEASE_SECONDS
from kiro_crew.private_crews.relay.host_leg import HostLegTimings
from kiro_crew.private_crews.relay.streams import (
    RESPONSE_INITIAL_CREDIT,
    WS_FLOW_PAUSE_BYTES,
    StreamFailed,
    WsClose,
)
from kiro_crew.relay_client.protocol import REQUEST_CREDIT_INITIAL_BYTES
from kiro_crew.testing.wait import async_wait_until, await_until

pytestmark = pytest.mark.asyncio

ALL_FEATURES = ("flow-credit", "ws-flow", "request-credit", "move-done")


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest_asyncio.fixture
async def server(tmp_path: Path, clock: Clock):
    async with RelayServer(relay_context(tmp_path, clock)) as srv:
        yield srv


def _team(server: RelayServer, kind: str = "team"):
    store = server.ctx.store
    return running_crew(store, add_member(store, "owner"), kind=kind)


def _head(user: str = "m-" + "a" * 26) -> dict:
    return {
        "method": "GET",
        "path": "/api/sessions",
        "query": "",
        "headers": {"accept": "application/json"},
        "user": user,
    }


async def _refused_status(server: RelayServer, token: str) -> int:
    with pytest.raises(aiohttp.WSServerHandshakeError) as caught:
        await host_dial(server, token)
    return caught.value.status


# -- admission -------------------------------------------------------------------------------


async def test_no_or_a_bad_token_gets_a_plain_401(server: RelayServer) -> None:
    assert server.session is not None
    async with server.session.get(server.base + "/_relay/host") as response:
        assert response.status == 401
        assert "WWW-Authenticate" not in response.headers
    assert await _refused_status(server, "") == 401
    assert await _refused_status(server, "not.a.token") == 401


@pytest.mark.parametrize("why", ["stopped", "other_instance", "lapsed", "kind", "deleted"])
async def test_a_token_whose_crew_may_not_hold_the_endpoint_is_refused(
    server: RelayServer, clock: Clock, why: str
) -> None:
    store = server.ctx.store
    crew = _team(server)
    token = leased_host_token(server.ctx, crew)
    if why == "stopped":
        store.update_crew(crew.id, desired="stopped")
    elif why == "other_instance":
        store.release_lease(crew.id, INSTANCE)
        store.hold_lease(crew.id, OTHER_INSTANCE, LEASE_SECONDS)
    elif why == "lapsed":
        clock.now += LEASE_SECONDS
    elif why == "kind":
        token, _ = server.ctx.signer.mint_host_token(
            endpoint_id=crew.endpoint_id, kind="personal", subject=crew.id, instance_id=INSTANCE
        )
    else:
        store.delete_crew(crew.id)

    assert await _refused_status(server, token) == 401
    assert not server.hub.is_connected(crew.endpoint_id)


async def test_hello_gets_ready_and_the_crew_is_running(server: RelayServer, clock: Clock) -> None:
    crew = _team(server)
    side = await host_dial(server, leased_host_token(server.ctx, crew))

    ready = await side.hello(ALL_FEATURES)

    assert ready == {
        "type": "ready",
        "protocolVersion": 1,
        "mode": "http",
        "features": ["flow-credit", "request-credit", "ws-flow"],
        "endpointId": crew.endpoint_id,
        "minProtocolVersion": 1,
    }
    await until_connected(server, crew)
    record = server.ctx.store.crew(crew.id)
    assert record is not None and (record.state, record.connected_at) == ("running", clock.now)


async def test_a_minimal_hello_agrees_no_features(server: RelayServer) -> None:
    crew = _team(server)
    side = await host_dial(server, leased_host_token(server.ctx, crew))
    await side.send(fixture("frames/hello")["valid"][1]["message"])
    assert (await side.recv_type("ready"))["features"] == []


@pytest.mark.parametrize("case", fixture("frames/hello")["invalid"], ids=lambda c: c["name"])
async def test_a_refused_hello_gets_its_error_then_4401(server: RelayServer, case: dict) -> None:
    crew = _team(server)
    side = await host_dial(server, leased_host_token(server.ctx, crew))
    await side.send(case["message"])

    error = await side.recv_type("error")
    code, reason = await side.closed()

    assert error["code"] in case["expect"]
    assert (code, reason) == (4401, error["code"])
    assert not server.hub.is_connected(crew.endpoint_id)


async def test_no_hello_in_time_closes_4408(tmp_path: Path, clock: Clock) -> None:
    ctx = relay_context(tmp_path, clock)
    async with RelayServer(ctx, timings=HostLegTimings(hello=0.05)) as server:
        crew = _team(server)
        side = await host_dial(server, leased_host_token(ctx, crew))
        assert (await side.closed())[0] == 4408


# -- one connection per endpoint -------------------------------------------------------------


async def test_a_new_instance_replaces_the_old_with_4409(server: RelayServer) -> None:
    store = server.ctx.store
    crew = _team(server)
    old = await connected(server, crew)
    store.release_lease(crew.id, INSTANCE)

    new = await host_dial(server, leased_host_token(server.ctx, crew, OTHER_INSTANCE))
    await new.hello()

    assert (await old.closed())[0] == 4409
    conn = server.hub.connection(crew.endpoint_id)
    assert conn is not None and conn.instance_id == OTHER_INSTANCE


async def test_the_same_instance_redialing_moves_the_old_with_1012(server: RelayServer) -> None:
    crew = _team(server)
    old = await connected(server, crew)
    new = await host_dial(server, leased_host_token(server.ctx, crew))
    await new.hello()
    assert (await old.closed())[0] == 1012
    assert server.hub.is_connected(crew.endpoint_id)


async def test_a_lost_connection_leaves_the_crew_starting_or_stopped(server: RelayServer) -> None:
    store = server.ctx.store
    crew = _team(server)
    side = await connected(server, crew)
    await side.ws.close()
    await until_connected(server, crew, want=False)
    await async_wait_until(
        lambda: store.crew(crew.id).state == "starting",  # type: ignore[union-attr]
        off_loop=True,
        describe=lambda: store.crew(crew.id),
    )

    side = await connected(server, crew)
    store.update_crew(crew.id, desired="stopped")
    await server.hub.disconnect(crew.endpoint_id, code=1000, reason="stopped")
    await side.closed()
    await until_connected(server, crew, want=False)
    await async_wait_until(
        lambda: store.crew(crew.id).state == "stopped",  # type: ignore[union-attr]
        off_loop=True,
        describe=lambda: store.crew(crew.id),
    )


# -- keepalive and tokens -------------------------------------------------------------------


async def test_a_ping_gets_a_pong_with_its_nonce(server: RelayServer) -> None:
    side = await connected(server, _team(server))
    await side.send({"type": "ping", "nonce": "p-000123"})
    assert await side.recv() == {"type": "pong", "nonce": "p-000123"}


async def test_the_relay_pings_and_closes_a_silent_connection(tmp_path: Path, clock: Clock) -> None:
    ctx = relay_context(tmp_path, clock)
    async with RelayServer(ctx, timings=HostLegTimings(ping_interval=0.01, silence=0.3)) as srv:
        side = await connected(srv, _team(srv))
        assert (await side.recv(skip_pings=False))["type"] == "ping"
        assert (await side.closed())[0] == 1013


async def test_a_newer_token_is_taken_and_an_older_one_closes_4401(
    server: RelayServer, clock: Clock
) -> None:
    crew = _team(server)
    side = await connected(server, crew)
    older = leased_host_token(server.ctx, crew)
    clock.now += 10
    newer = leased_host_token(server.ctx, crew)

    await side.send({"type": "token", "token": newer})
    await side.send({"type": "ping", "nonce": "after"})
    assert (await side.recv())["nonce"] == "after"

    await side.send({"type": "token", "token": older})
    assert (await side.closed())[0] == 4401


@pytest.mark.parametrize("bad", ["", "garbage", "foreign"])
async def test_a_bad_token_frame_closes_4401(server: RelayServer, clock: Clock, bad: str) -> None:
    crew = _team(server)
    side = await connected(server, crew)
    clock.now += 10
    token = bad
    if bad == "foreign":
        other = _team(server)
        token = leased_host_token(server.ctx, other)
    await side.send({"type": "token", "token": token})
    assert (await side.closed())[0] == 4401


async def test_an_expired_token_with_no_newer_one_closes_4403(
    server: RelayServer, clock: Clock
) -> None:
    side = await connected(server, _team(server))
    clock.now += 300
    await side.send({"type": "ping"})
    assert (await side.closed())[0] == 4403


async def test_frames_outside_the_contract_get_an_error_and_keep_the_connection(
    server: RelayServer,
) -> None:
    side = await connected(server, _team(server))
    await side.send(fixture("frames/opaque")["valid"][0]["message"])
    assert (await side.recv()) == {
        "type": "error",
        "code": "unsupported_frame",
        "message": "frame type 'opaque' is not agreed",
        "id": 9,
    }
    await side.ws.send_str("x" * 70000)
    assert (await side.recv())["code"] == "message_too_large"
    await side.send({"type": "hello", "protocolVersion": 1, "mode": "http", "features": []})
    assert (await side.recv())["code"] == "invalid_message"
    await side.send({"type": "flow-credit", "id": 1, "credit": 10})
    assert (await side.recv())["code"] == "unsupported_frame"


# -- streams -------------------------------------------------------------------------------


async def test_an_http_stream_relays_the_head_body_and_end(server: RelayServer) -> None:
    crew = _team(server)
    side = await connected(server, crew, features=("flow-credit",))
    conn = server.hub.connection(crew.endpoint_id)
    assert conn is not None

    stream = await conn.open_http(_head())
    request = await side.recv_type("request")
    assert request["id"] == stream.id and request["streaming"] is True
    assert request["initialCredit"] == RESPONSE_INITIAL_CREDIT
    await stream.end_body()
    assert (await side.recv_type("request-end"))["id"] == stream.id

    await side.send(
        {
            "type": "response",
            "id": stream.id,
            "status": 200,
            "headers": {"content-type": "text/plain"},
            "setCookies": ["a=b"],
            "streaming": True,
        }
    )
    for part in (b"hello ", b"world"):
        data = base64.b64encode(part).decode()
        await side.send({"type": "response-chunk", "id": stream.id, "data": data, "base64": True})
    await side.send({"type": "response-end", "id": stream.id})

    head = await stream.response_head(5)
    assert (head.status, head.headers, head.set_cookies) == (
        200,
        (("content-type", "text/plain"),),
        ("a=b",),
    )
    body = b""
    while (piece := await stream.read()) is not None:
        body += piece
    assert body == b"hello world"
    assert conn.stream_count == 0


async def test_a_complete_response_carries_its_body_inline(server: RelayServer) -> None:
    crew = _team(server)
    side = await connected(server, crew)
    conn = server.hub.connection(crew.endpoint_id)
    assert conn is not None
    stream = await conn.open_http(_head())
    request = await side.recv_type("request")
    assert "initialCredit" not in request
    message = dict(fixture("frames/response")["valid"][0]["message"], id=stream.id)
    await side.send(message)

    assert (await stream.response_head(5)).status == 200
    assert await stream.read() == b'{"ok":true}'
    assert await stream.read() is None


@pytest.mark.parametrize("case", fixture("frames/response")["invalid"], ids=lambda c: c["name"])
async def test_an_invalid_response_head_ends_the_stream_with_crew_error(
    server: RelayServer, case: dict
) -> None:
    crew = _team(server)
    side = await connected(server, crew)
    conn = server.hub.connection(crew.endpoint_id)
    assert conn is not None
    stream = await conn.open_http(_head())
    await side.recv_type("request")
    await side.send(dict(case["message"], id=stream.id))

    error = await side.recv_type("error")
    assert (error["code"], error["id"]) == ("invalid_message", stream.id)
    with pytest.raises(StreamFailed) as failed:
        await stream.response_head(5)
    assert (failed.value.code, failed.value.status) == ("crew_error", 502)


async def test_the_crew_may_not_send_past_its_response_credit(server: RelayServer) -> None:
    crew = _team(server)
    side = await connected(server, crew, features=("flow-credit",))
    conn = server.hub.connection(crew.endpoint_id)
    assert conn is not None
    stream = await conn.open_http(_head())
    await side.recv_type("request")
    await side.send(
        {"type": "response", "id": stream.id, "status": 200, "headers": {}, "streaming": True}
    )
    piece = base64.b64encode(b"x" * 40960).decode()
    for _ in range(RESPONSE_INITIAL_CREDIT // 40960 + 1):
        await side.send({"type": "response-chunk", "id": stream.id, "data": piece, "base64": True})

    error = await side.recv_type("error")
    assert error["code"] == "invalid_message" and "credit" in error["message"]


async def test_reading_the_response_grants_credit_back(server: RelayServer) -> None:
    crew = _team(server)
    side = await connected(server, crew, features=("flow-credit",))
    conn = server.hub.connection(crew.endpoint_id)
    assert conn is not None
    stream = await conn.open_http(_head())
    await side.recv_type("request")
    await side.send(
        {"type": "response", "id": stream.id, "status": 200, "headers": {}, "streaming": True}
    )
    piece = base64.b64encode(b"y" * 40960).decode()
    await side.send({"type": "response-chunk", "id": stream.id, "data": piece, "base64": True})

    await stream.response_head(5)
    taken = await stream.read()
    assert taken is not None
    await stream.consumed(len(taken))

    assert await side.recv() == {"type": "flow-credit", "id": stream.id, "credit": 40960}


async def test_a_request_body_waits_for_the_crews_request_credit(server: RelayServer) -> None:
    crew = _team(server)
    side = await connected(server, crew, features=("request-credit",))
    conn = server.hub.connection(crew.endpoint_id)
    assert conn is not None
    stream = await conn.open_http(dict(_head(), method="POST"))
    await side.recv_type("request")
    body = bytes(range(256)) * ((REQUEST_CREDIT_INITIAL_BYTES + 1000) // 256 + 1)

    sending = asyncio.ensure_future(stream.send_body(body))
    received = b""
    while len(received) < REQUEST_CREDIT_INITIAL_BYTES:
        chunk = await side.recv_type("request-chunk")
        received += base64.b64decode(chunk["data"])
    assert len(received) == REQUEST_CREDIT_INITIAL_BYTES and not sending.done()

    await side.send({"type": "flow-credit", "id": stream.id, "credit": 1 << 20})
    while len(received) < len(body):
        received += base64.b64decode((await side.recv_type("request-chunk"))["data"])
    await await_until(sending, what="the body to finish sending")
    assert received == body


async def test_a_cancelled_stream_tells_the_crew_once(server: RelayServer) -> None:
    crew = _team(server)
    side = await connected(server, crew)
    conn = server.hub.connection(crew.endpoint_id)
    assert conn is not None
    stream = await conn.open_http(_head())
    await side.recv_type("request")

    await stream.cancel()
    await stream.cancel()
    assert await side.recv() == {"type": "request-cancel", "id": stream.id}
    await side.send({"type": "response", "id": stream.id, "status": 200, "headers": {}})
    await side.send({"type": "ping", "nonce": "still-up"})
    assert (await side.recv())["nonce"] == "still-up"


async def test_a_crew_error_frame_ends_the_stream(server: RelayServer) -> None:
    crew = _team(server)
    side = await connected(server, crew)
    conn = server.hub.connection(crew.endpoint_id)
    assert conn is not None
    stream = await conn.open_http(_head())
    await side.recv_type("request")
    await side.send({"type": "error", "code": "crew_not_answering", "id": stream.id})
    with pytest.raises(StreamFailed) as failed:
        await stream.response_head(5)
    assert failed.value.status == 504


async def test_streams_end_when_the_host_connection_does(server: RelayServer) -> None:
    crew = _team(server)
    side = await connected(server, crew)
    conn = server.hub.connection(crew.endpoint_id)
    assert conn is not None
    http = await conn.open_http(_head())
    ws = await conn.open_ws({"path": "/ws", "query": "", "headers": [], "user": "m-" + "b" * 26})
    assert conn.people() == 2

    await side.ws.close(code=4410)

    with pytest.raises(StreamFailed):
        await http.response_head(5)
    assert await await_until(asyncio.ensure_future(ws.next())) == WsClose(
        4410, "remote control turned off"
    )


async def test_a_websocket_relays_both_ways_and_pauses_a_slow_viewer(server: RelayServer) -> None:
    crew = _team(server)
    side = await connected(server, crew, features=("ws-flow",))
    conn = server.hub.connection(crew.endpoint_id)
    assert conn is not None
    stream = await conn.open_ws(
        {"path": "/ws", "query": "", "headers": [], "user": "m-" + "c" * 26}
    )
    upgrade = await side.recv_type("ws-upgrade")
    assert upgrade["id"] == stream.id

    await stream.send_message("hi")
    await stream.send_message(b"\x00\x01")
    assert await side.recv() == {"type": "ws-frame", "id": stream.id, "data": "hi"}
    assert await side.recv() == {
        "type": "ws-frame",
        "id": stream.id,
        "data": "AAE=",
        "binary": True,
    }

    piece = "z" * 50000
    sent = 0
    while sent <= WS_FLOW_PAUSE_BYTES:
        await side.send({"type": "ws-frame", "id": stream.id, "data": piece, "partial": True})
        await side.send({"type": "ws-frame", "id": stream.id, "data": piece})
        sent += 2 * len(piece)
    assert await side.recv() == {"type": "ws-flow", "id": stream.id, "paused": True}

    first = await await_until(asyncio.ensure_future(stream.next()))
    assert first == piece * 2
    while True:
        await await_until(asyncio.ensure_future(stream.next()))
        if stream._queued < 256 * 1024:
            break
    assert await side.recv() == {"type": "ws-flow", "id": stream.id, "paused": False}

    await side.send({"type": "ws-close", "id": stream.id, "code": 4404, "reason": "fake"})
    while True:
        event = await await_until(asyncio.ensure_future(stream.next()))
        if isinstance(event, WsClose):
            break
    assert event == WsClose(1011, "fake")


async def test_shutdown_closes_every_host_connection(tmp_path: Path, clock: Clock) -> None:
    ctx = relay_context(tmp_path, clock)
    srv = RelayServer(ctx)
    await srv.__aenter__()
    side: CrewSide = await connected(srv, _team(srv))
    closing = asyncio.ensure_future(side.closed())
    await srv.__aexit__(None, None, None)
    assert (await await_until(closing))[0] == 1001
