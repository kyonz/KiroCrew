"""The relay's viewer leg: requests for ``<endpoint>.<crew_domain>``, relayed to a Crew.

The Crew's side is a scripted host leg (``CrewSide``), so each test reads the exact
frame the viewer leg sent and answers it by hand: who the person is, what headers
cross, what never reaches a Crew, and what a viewer hears when a Crew is gone.
"""

from __future__ import annotations

import asyncio
import base64
import json
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any, Optional

import aiohttp
import pytest
import pytest_asyncio
from private_crews_relay_helpers import (
    Clock,
    CrewSide,
    RelayServer,
    add_member,
    bound_socket,
    connected,
    relay_context,
    relay_user,
    running_crew,
)

from kiro_crew.private_crews.relay.viewer_leg import (
    crew_cookie_allowed,
    crew_endpoint_for_host,
    safe_redirect_path,
)
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.asyncio

EP = "k7qm3x2vtzr4hbn6cwapfe5dj3"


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
        self.mate = add_member(store, "mate", groups=("eng",))
        self.stranger = add_member(store, "stranger")
        self.crew = running_crew(store, self.owner, kind="team")
        store.add_share(self.crew.id, "group", self.mate.group_keys[0], self.owner.id)
        self.host = server.crew_host(self.crew)
        self.origin = f"https://{self.host}"

    async def cookie(self, member: Any, path: str = "/") -> str:
        """Redeem a fresh ticket for *member*; the viewer cookie's ``name=value``."""
        ticket = self.server.ctx.store.create_ticket(member.id, self.crew.id, path, 60)
        status, headers, _ = await self.get(f"/_kiro/relay/redeem?ticket={ticket}")
        assert status == 303, status
        jar: SimpleCookie = SimpleCookie()
        jar.load(headers["Set-Cookie"])
        (name,) = jar.keys()
        return f"{name}={jar[name].value}"

    async def request(
        self, method: str, path: str, *, data: Any = None, **headers: str
    ) -> tuple[int, Any, bytes]:
        session = self.server.session
        assert session is not None
        headers.setdefault("Host", self.host)
        async with session.request(
            method,
            self.server.base + path,
            data=data,
            headers={k.replace("_", "-"): v for k, v in headers.items()},
            allow_redirects=False,
        ) as response:
            return response.status, response.headers, await response.read()

    async def get(self, path: str, **headers: str) -> tuple[int, Any, bytes]:
        return await self.request("GET", path, **headers)


@pytest_asyncio.fixture
async def setup(server: RelayServer) -> Setup:
    return Setup(server)


async def _answer(side: CrewSide, sid: int, status: int = 200, body: bytes = b"ok", **extra: Any):
    frame = {
        "type": "response",
        "id": sid,
        "status": status,
        "headers": {"content-type": "text/plain"},
        "body": base64.b64encode(body).decode(),
        "bodyBase64": True,
        **extra,
    }
    await side.send(frame)


# -- hosts and paths --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "host, endpoint",
    [
        (f"{EP}.crews.example.com", EP),
        (f"{EP.upper()}.CREWS.EXAMPLE.COM", EP),
        (f"{EP}.crews.example.com:443", EP),
        (f"{EP}.crews.example.com.", EP),
        (f"{EP}.crews.example.com:9999", None),
        ("crews.example.com", None),
        (f"a.{EP}.crews.example.com", None),
        ("short.crews.example.com", None),
        (f"{EP}.crews.example.com.evil.com", None),
        (None, None),
    ],
)
async def test_only_a_crew_host_is_the_viewer_leg(
    tmp_path: Path, clock: Clock, host: Optional[str], endpoint: Optional[str]
) -> None:
    config = relay_context(tmp_path, clock).config
    assert crew_endpoint_for_host(config, host) == endpoint


@pytest.mark.parametrize(
    "path, safe",
    [
        ("/chat/abc?x=1", "/chat/abc?x=1"),
        ("//evil.example.com", "/"),
        ("/\\evil", "/"),
        ("https://evil.example.com", "/"),
        ("/_kiro/relay/redeem", "/"),
        ("/has space", "/"),
    ],
)
async def test_a_ticket_redirects_only_to_a_local_path(path: str, safe: str) -> None:
    assert safe_redirect_path(path) == safe


@pytest.mark.parametrize(
    "cookie, allowed",
    [
        ("kc_session=abc; Path=/; HttpOnly", True),
        ("__Host-pcs_crew=forged; Path=/; Secure", False),
        ("pcs_crew=forged; Path=/", False),
        ("__Host-pcs_session=forged; Path=/; Secure", False),
        ("theme=dark; Domain=crews.example.com; Path=/", False),
    ],
)
async def test_a_crew_cookie_reaches_the_viewer_only_host_only(cookie: str, allowed: bool) -> None:
    assert crew_cookie_allowed(cookie) is allowed


async def test_a_request_for_another_host_is_not_the_viewer_legs(setup: Setup) -> None:
    status, _, _ = await setup.get("/api/sessions", Host="crews.example.com")
    assert status == 404


# -- redeem -------------------------------------------------------------------------------


async def test_a_ticket_sets_the_host_cookie_and_redirects_once(setup: Setup) -> None:
    store = setup.server.ctx.store
    ticket = store.create_ticket(setup.mate.id, setup.crew.id, "/chat/s-1", 60)

    status, headers, _ = await setup.get(f"/_kiro/relay/redeem?ticket={ticket}")

    assert status == 303 and headers["Location"] == "/chat/s-1"
    assert headers["Cache-Control"] == "no-store"
    assert headers["Referrer-Policy"] == "no-referrer"
    cookie = headers["Set-Cookie"]
    assert cookie.startswith("__Host-pcs_crew=")
    for attribute in ("HttpOnly", "Path=/", "SameSite=Lax", "Secure", "Max-Age=43200"):
        assert attribute in cookie
    assert "Domain" not in cookie
    assert "crew.viewer.open" in [e.action for e in store.audit_entries()]

    status, _, body = await setup.get(f"/_kiro/relay/redeem?ticket={ticket}")
    assert status == 403 and b"expired" in body


async def test_a_ticket_for_another_crew_or_a_lost_share_opens_nothing(setup: Setup) -> None:
    store = setup.server.ctx.store
    other = running_crew(store, setup.owner, kind="team", name="Other")
    ticket = store.create_ticket(setup.mate.id, other.id, "/", 60)
    status, _, _ = await setup.get(f"/_kiro/relay/redeem?ticket={ticket}")
    assert status == 403

    ticket = store.create_ticket(setup.stranger.id, setup.crew.id, "/", 60)
    status, _, _ = await setup.get(f"/_kiro/relay/redeem?ticket={ticket}")
    assert status == 403


async def test_a_loopback_dev_server_uses_a_cookie_a_browser_keeps(
    tmp_path: Path, clock: Clock
) -> None:
    sock = bound_socket()
    port = sock.getsockname()[1]
    ctx = relay_context(tmp_path, clock, public_url=f"http://127.0.0.1:{port}")
    async with RelayServer(ctx, sock=sock) as server:
        setup = Setup(server)
        assert setup.host == f"{setup.crew.endpoint_id}.crews.localhost"
        cookie = await setup.cookie(setup.mate)
        assert cookie.startswith("pcs_crew=")
        status, headers, _ = await setup.get(
            "/_kiro/relay/redeem?ticket=x", Host=f"{setup.host}:{port}"
        )
        assert status == 403


# -- who may come in ------------------------------------------------------------------------


async def test_no_cookie_is_told_to_open_the_crew_from_the_portal(setup: Setup) -> None:
    status, _, body = await setup.get("/api/sessions")
    assert status == 401 and json.loads(body)["error"]["code"] == "not_signed_in"
    status, headers, body = await setup.get("/", Accept="text/html")
    assert status == 401 and headers["Content-Type"].startswith("text/html")
    assert b"https://crews.example.com/" in body


@pytest.mark.parametrize("change", ["disabled", "unshared"])
async def test_a_member_who_lost_access_is_refused_on_the_next_request(
    setup: Setup, change: str
) -> None:
    store = setup.server.ctx.store
    cookie = await setup.cookie(setup.mate)
    if change == "disabled":
        store.set_member_role(setup.owner.id, "admin")
        store.set_member_status(setup.mate.id, "disabled")
        expected = 401  # disabling ends every viewer session at once
    else:
        (share,) = store.shares(setup.crew.id)
        store.remove_share(setup.crew.id, share.id)
        expected = 403
    status, _, _ = await setup.get("/api/sessions", Cookie=cookie)
    assert status == expected


async def test_an_unknown_crew_is_not_found(setup: Setup) -> None:
    status, _, _ = await setup.get("/", Host=f"{'b' * 26}.crews.example.com")
    assert status == 404


async def test_a_crew_with_no_host_connection_says_so(setup: Setup) -> None:
    cookie = await setup.cookie(setup.mate)
    status, _, body = await setup.get("/api/sessions", Cookie=cookie)
    assert status == 502 and json.loads(body)["error"]["code"] == "crew_not_connected"
    status, headers, _ = await setup.get("/", Cookie=cookie, Accept="text/html")
    assert status == 503 and headers["Retry-After"] == "5"


# -- what crosses -------------------------------------------------------------------------


async def test_an_unverified_email_never_reaches_the_crew(setup: Setup) -> None:
    """It is a label the member chose, so the Crew never attributes work by it."""
    setup.server.ctx.store.upsert_member(
        provider="okta",
        issuer="https://example.okta.com",
        subject="sub-mate",
        email="admin@example.com",
        email_verified=False,
        name="Mate",
        groups=("eng",),
        make_admin=False,
    )
    side = await connected(setup.server, setup.crew)
    cookie = await setup.cookie(setup.mate)
    pending = asyncio.ensure_future(setup.get("/api/sessions", Cookie=cookie))
    frame = await side.recv_type("request")
    await _answer(side, frame["id"])
    await await_until(pending)
    assert frame["user"] == relay_user(setup.mate)
    assert "userEmail" not in frame and frame["userName"] == "Mate"


async def test_the_request_names_the_person_and_drops_what_is_the_relays(setup: Setup) -> None:
    store = setup.server.ctx.store
    store.upsert_member(
        provider="okta",
        issuer="https://example.okta.com",
        subject="sub-mate",
        email="mate@example.com",
        email_verified=True,
        name="Mate‮Evil",
        groups=("eng",),
        make_admin=False,
    )
    side = await connected(setup.server, setup.crew, features=("flow-credit",))
    cookie = await setup.cookie(setup.mate)
    pending = asyncio.ensure_future(
        setup.get(
            "/api/sessions?limit=20",
            Cookie=f"theme=dark; {cookie}; kc_session=abc",
            Connection="keep-alive, X-Secret-Hop",
            X_Secret_Hop="1",
            X_Kiro_Relay_User="m-forged",
            X_Kiro_Relay_User_Email="admin@example.com",
            X_Forwarded_For="10.0.0.1",
            Traceparent="00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
        )
    )
    frame = await side.recv_type("request")
    await _answer(side, frame["id"])
    status, _, body = await await_until(pending)

    assert (status, body) == (200, b"ok")
    assert (frame["method"], frame["path"], frame["query"]) == ("GET", "/api/sessions", "limit=20")
    assert frame["user"] == relay_user(setup.mate)
    assert frame["userEmail"] == "mate@example.com"
    assert "userName" not in frame  # a bidi override is outside the display grammar

    headers = frame["headers"]
    assert headers["cookie"] == "theme=dark; kc_session=abc"
    assert headers["x-forwarded-host"] == setup.host
    assert headers["x-forwarded-proto"] == "https"
    assert headers["traceparent"].startswith("00-")
    for gone in ("x-secret-hop", "connection", "host", "x-kiro-relay-user", "x-forwarded-for"):
        assert gone not in headers
    assert not any(name.startswith("x-kiro-") for name in headers)
    claims = setup.server.ctx.signer.verify_access_token(frame["accessToken"])
    assert (claims.user, claims.endpoint_id) == (relay_user(setup.mate), setup.crew.endpoint_id)


async def test_the_reserved_path_never_reaches_the_crew(setup: Setup) -> None:
    side = await connected(setup.server, setup.crew)
    cookie = await setup.cookie(setup.mate)
    for path in ("/_kiro/relay/session", "/_kiro/relay", "/x/../_kiro/relay/session"):
        status, _, _ = await setup.get(path, Cookie=cookie)
        assert status == 404, path
    await side.send({"type": "ping", "nonce": "nothing-before-me"})
    assert (await side.recv())["nonce"] == "nothing-before-me"


async def test_a_write_must_come_from_the_crews_own_origin(setup: Setup) -> None:
    side = await connected(setup.server, setup.crew)
    cookie = await setup.cookie(setup.mate)

    status, _, _ = await setup.request("POST", "/api/x", data=b"{}", Cookie=cookie)
    assert status == 403
    status, _, _ = await setup.request(
        "POST", "/api/x", data=b"{}", Cookie=cookie, Origin="https://evil.example.com"
    )
    assert status == 403
    status, _, _ = await setup.get("/api/x", Cookie=cookie, Origin="https://evil.example.com")
    assert status == 403

    pending = asyncio.ensure_future(
        setup.request("POST", "/api/x", data=b'{"a":1}', Cookie=cookie, Origin=setup.origin)
    )
    frame = await side.recv_type("request")
    chunk = await side.recv_type("request-chunk")
    await side.recv_type("request-end")
    assert base64.b64decode(chunk["data"]) == b'{"a":1}'
    assert frame["headers"]["origin"] == setup.origin
    await _answer(side, frame["id"], status=201)
    assert (await await_until(pending))[0] == 201


async def test_a_machine_viewer_comes_in_with_an_access_token(setup: Setup) -> None:
    signer = setup.server.ctx.signer
    side = await connected(setup.server, setup.crew)
    token, _ = signer.mint_access_token(
        user=relay_user(setup.mate), endpoint_id=setup.crew.endpoint_id, kind="team"
    )
    pending = asyncio.ensure_future(
        setup.request("POST", "/api/x", data=b"{}", Kiro_Relay_Authorization=f"Bearer {token}")
    )
    frame = await side.recv_type("request")
    assert frame["user"] == relay_user(setup.mate)
    assert "kiro-relay-authorization" not in frame["headers"]
    await _answer(side, frame["id"])
    assert (await await_until(pending))[0] == 200

    other, _ = signer.mint_access_token(
        user=relay_user(setup.mate), endpoint_id="c" * 26, kind="team"
    )
    for bad in (other, "garbage"):
        status, _, _ = await setup.get("/", Kiro_Relay_Authorization=f"Bearer {bad}")
        assert status == 401
    stranger, _ = signer.mint_access_token(
        user=relay_user(setup.stranger), endpoint_id=setup.crew.endpoint_id, kind="team"
    )
    status, _, _ = await setup.get("/", Kiro_Relay_Authorization=f"Bearer {stranger}")
    assert status == 403


async def test_headers_over_the_limit_are_refused_431(setup: Setup) -> None:
    side = await connected(setup.server, setup.crew)
    cookie = await setup.cookie(setup.mate)
    status, _, body = await setup.get(
        "/", Cookie=cookie, **{f"X_Big_{n}": "v" * 2000 for n in range(9)}
    )
    assert status == 431, body
    assert side.ws.closed is False


async def test_the_crews_answer_reaches_the_viewer_with_its_cookies_filtered(
    setup: Setup,
) -> None:
    side = await connected(setup.server, setup.crew)
    cookie = await setup.cookie(setup.mate)
    pending = asyncio.ensure_future(setup.get("/stream", Cookie=cookie))
    frame = await side.recv_type("request")
    await side.send(
        {
            "type": "response",
            "id": frame["id"],
            "status": 200,
            "headers": {"content-type": "text/event-stream", "x-crew": "yes"},
            "setCookies": [
                "kc_session=abc; Path=/; HttpOnly",
                "__Host-pcs_crew=forged; Path=/; Secure",
                "wide=1; Domain=crews.example.com",
            ],
            "streaming": True,
        }
    )
    for part in (b"data: 1\n\n", b"data: 2\n\n"):
        await side.send(
            {
                "type": "response-chunk",
                "id": frame["id"],
                "data": base64.b64encode(part).decode(),
                "base64": True,
            }
        )
    await side.send({"type": "response-end", "id": frame["id"]})
    status, headers, body = await await_until(pending)

    assert (status, body) == (200, b"data: 1\n\ndata: 2\n\n")
    assert headers["x-crew"] == "yes"
    assert headers.getall("Set-Cookie") == ["kc_session=abc; Path=/; HttpOnly"]


@pytest.mark.parametrize("code, status", [("crew_unreachable", 502), ("crew_not_answering", 504)])
async def test_a_crew_error_is_a_typed_viewer_error(setup: Setup, code: str, status: int) -> None:
    side = await connected(setup.server, setup.crew)
    cookie = await setup.cookie(setup.mate)
    pending = asyncio.ensure_future(setup.get("/api/x", Cookie=cookie))
    frame = await side.recv_type("request")
    await side.send({"type": "error", "code": code, "id": frame["id"]})
    got, _, body = await await_until(pending)
    assert got == status
    assert json.loads(body)["error"]["code"] in ("crew_error", "crew_not_answering")


async def test_no_response_head_in_time_is_504_and_cancels_the_crews_request(
    tmp_path: Path, clock: Clock
) -> None:
    from kiro_crew.private_crews.relay.host_leg import HostLegTimings

    ctx = relay_context(tmp_path, clock)
    async with RelayServer(ctx, timings=HostLegTimings(response_head=0.05)) as server:
        setup = Setup(server)
        side = await connected(server, setup.crew)
        cookie = await setup.cookie(setup.mate)
        pending = asyncio.ensure_future(setup.get("/slow", Cookie=cookie))
        frame = await side.recv_type("request")
        await side.recv_type("request-end")
        assert await side.recv() == {"type": "request-cancel", "id": frame["id"]}
        assert (await await_until(pending))[0] == 504


async def test_a_websocket_is_relayed_both_ways(setup: Setup) -> None:
    side = await connected(setup.server, setup.crew)
    cookie = await setup.cookie(setup.mate)
    session = setup.server.session
    assert session is not None
    ws = await session.ws_connect(
        setup.server.base + "/ws?session=abc",
        headers={"Host": setup.host, "Cookie": cookie, "Origin": setup.origin},
        protocols=("kiro.v1", "other"),
    )
    upgrade = await side.recv_type("ws-upgrade")
    assert (upgrade["path"], upgrade["query"], upgrade["protocols"]) == (
        "/ws",
        "session=abc",
        "kiro.v1,other",
    )
    assert upgrade["user"] == relay_user(setup.mate)
    names = [name for name, _ in upgrade["headers"]]
    assert "origin" in names and not any(n.startswith("sec-websocket-") for n in names)
    assert ws.protocol == "kiro.v1"

    await ws.send_str("ping")
    assert await side.recv() == {"type": "ws-frame", "id": upgrade["id"], "data": "ping"}
    await side.send({"type": "ws-frame", "id": upgrade["id"], "data": "pong"})
    msg = await await_until(asyncio.ensure_future(ws.receive()))
    assert msg.data == "pong"
    await side.send({"type": "ws-frame", "id": upgrade["id"], "data": "AAE=", "binary": True})
    msg = await await_until(asyncio.ensure_future(ws.receive()))
    assert msg.type == aiohttp.WSMsgType.BINARY and msg.data == b"\x00\x01"

    await ws.close(code=4001, message=b"bye")
    assert await side.recv() == {"type": "ws-close", "id": upgrade["id"], "code": 4001}


async def test_a_cookie_websocket_from_another_origin_is_refused(setup: Setup) -> None:
    side = await connected(setup.server, setup.crew)
    cookie = await setup.cookie(setup.mate)
    session = setup.server.session
    assert session is not None
    with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
        await session.ws_connect(
            setup.server.base + "/ws",
            headers={"Host": setup.host, "Cookie": cookie, "Origin": "https://x.example.com"},
        )
    assert refused.value.status == 403
    assert side.ws.closed is False


async def test_the_crew_closing_a_websocket_closes_the_viewers(setup: Setup) -> None:
    side = await connected(setup.server, setup.crew)
    cookie = await setup.cookie(setup.mate)
    session = setup.server.session
    assert session is not None
    ws = await session.ws_connect(
        setup.server.base + "/ws",
        headers={"Host": setup.host, "Cookie": cookie, "Origin": setup.origin},
    )
    upgrade = await side.recv_type("ws-upgrade")
    await side.send(
        {"type": "ws-close", "id": upgrade["id"], "code": 4502, "reason": "Crew refused (403)"}
    )
    msg = await await_until(asyncio.ensure_future(ws.receive()))
    assert (msg.type, msg.data, msg.extra) == (
        aiohttp.WSMsgType.CLOSE,
        4502,
        "Crew refused (403)",
    )


async def test_a_relayed_request_records_activity_at_most_every_30_seconds(
    setup: Setup, clock: Clock
) -> None:
    store = setup.server.ctx.store
    side = await connected(setup.server, setup.crew)
    cookie = await setup.cookie(setup.mate)
    for n in range(2):
        clock.now += 1
        pending = asyncio.ensure_future(setup.get("/api/x", Cookie=cookie))
        frame = await side.recv_type("request")
        await side.recv_type("request-end")
        await _answer(side, frame["id"])
        await await_until(pending)
    # Noted per request, written together: nothing reaches the records until a flush.
    assert store.crew(setup.crew.id).last_activity_at == 0  # type: ignore[union-attr]
    await setup.server.hub.flush_touches()
    record = store.crew(setup.crew.id)
    assert record is not None and record.last_activity_at == clock.now - 1
