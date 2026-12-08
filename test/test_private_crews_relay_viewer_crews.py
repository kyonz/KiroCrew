"""The relay's own Crew switcher on a Crew host: ``/_kiro/relay/crews`` and ``/open``.

The relay answers both itself for the viewer session the browser carries: the list
holds only Crews that viewer may open, the open re-checks access and answers a
redirect to the target Crew's one-time link, and neither ever reaches the Crew.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import pytest_asyncio
from private_crews_relay_helpers import (
    ISSUER,
    Clock,
    RelayServer,
    add_member,
    connected,
    raw_config,
    relay_context,
    running_crew,
)

from kiro_crew.private_crews.config import parse_config
from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_crews.relay.viewer_crews import CREWS_PATH, OPEN_PATH
from kiro_crew.private_crews.relay.viewer_leg import MACHINE_AUTH_HEADER
from kiro_crew.private_crews.store import EmbedGrant, Store
from kiro_crew.private_crews.tokens import Signer
from kiro_crew.relay_client.protocol import ERR_INVALID_MESSAGE, FrameError, parse_inbound
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.asyncio

CONSOLE = "https://console.example.com"
FORM = "application/x-www-form-urlencoded"


def _context(home: Path, clock: Clock) -> ServerContext:
    raw = raw_config(ISSUER)
    raw["embedding"] = {"allowed_origins": [CONSOLE]}
    raw["branding"] = {"product_name": "Acme Crews"}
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
    """Ada owns a personal Crew and a team Crew shared with Grace; Lin owns one of
    her own that nobody shares; Grace's own personal Crew is hers alone."""

    def __init__(self, server: RelayServer) -> None:
        store = server.ctx.store
        self.server = server
        self.ada = add_member(store, "ada")
        self.grace = add_member(store, "grace", groups=("eng",))
        self.lin = add_member(store, "lin")
        self.ada_own = running_crew(store, self.ada, kind="personal", name="Ada's desk")
        self.team = running_crew(store, self.ada, kind="team", name="Design Review")
        store.add_share(self.team.id, "group", self.grace.group_keys[0], self.ada.id)
        self.grace_own = store.create_crew(
            name="Grace's lab",
            kind="personal",
            owner_id=self.grace.id,
            profile_id="std",
            max_per_owner=50,
        )
        self.lin_own = running_crew(store, self.lin, kind="team", name="Lin's secret")

    def host(self, crew: Any) -> str:
        return self.server.crew_host(crew)

    def origin(self, crew: Any) -> str:
        return f"https://{self.host(crew)}"

    async def request(self, method: str, crew: Any, path: str, *, data: Any = None, **headers: str):
        session = self.server.session
        assert session is not None
        headers.setdefault("Host", self.host(crew))
        async with session.request(
            method,
            self.server.base + path,
            data=data,
            headers={k.replace("_", "-"): v for k, v in headers.items()},
            allow_redirects=False,
        ) as response:
            return response.status, response.headers, await response.read()

    async def cookie(self, member: Any, crew: Any, embed: EmbedGrant | None = None) -> str:
        ticket = self.server.ctx.store.create_ticket(member.id, crew.id, "/", 60, embed)
        status, headers, _ = await self.request(
            "GET", crew, f"/_kiro/relay/redeem?ticket={ticket}"
        )
        assert status == 303, status
        # The name=value pair; an embedded cookie's Partitioned is past it.
        return headers["Set-Cookie"].split(";", 1)[0].strip()

    async def crews(self, member: Any, crew: Any, **headers: str) -> tuple[int, Any]:
        cookie = await self.cookie(member, crew)
        status, _, body = await self.request("GET", crew, CREWS_PATH, Cookie=cookie, **headers)
        return status, json.loads(body)

    async def open(self, cookie: str, crew: Any, target: str, **headers: str):
        headers.setdefault("Origin", self.origin(crew))
        headers.setdefault("Content_Type", FORM)
        return await self.request(
            "POST", crew, OPEN_PATH, data=f"crew={target}", Cookie=cookie, **headers
        )


@pytest_asyncio.fixture
async def world(server: RelayServer) -> World:
    return World(server)


# -- the list --------------------------------------------------------------------------


async def test_the_owner_sees_their_crews_and_where_they_are(world: World) -> None:
    status, body = await world.crews(world.ada, world.team)
    assert status == 200
    assert body["server"] == {"name": "Acme Crews", "portalUrl": f"{ISSUER}/crews"}
    names = {row["name"]: row for row in body["crews"]}
    assert set(names) == {"Ada's desk", "Design Review"}
    assert body["current"]["id"] == world.team.id
    assert body["current"]["role"] == "owner"
    assert body["current"]["kind"] == "team"
    assert "ownerName" not in body["current"]
    assert [row["current"] for row in body["crews"]].count(True) == 1


async def test_a_teammate_sees_their_own_and_shared_crews_and_nothing_else(world: World) -> None:
    status, body = await world.crews(world.grace, world.team)
    assert status == 200
    rows = {row["id"]: row for row in body["crews"]}
    # Grace's own stopped Crew and the one shared with her; never Ada's personal
    # Crew or Lin's team Crew, which nobody shared with her.
    assert set(rows) == {world.team.id, world.grace_own.id}
    shared = rows[world.team.id]
    assert shared["role"] == "teammate" and shared["ownerName"] == "Ada"
    assert "email" not in json.dumps(body)
    assert rows[world.grace_own.id]["role"] == "owner"
    assert rows[world.grace_own.id]["state"] == world.grace_own.state


async def test_the_list_says_which_crews_hold_a_host_connection(world: World) -> None:
    side = await connected(world.server, world.ada_own)
    try:
        _, body = await world.crews(world.ada, world.team)
        rows = {row["id"]: row["connected"] for row in body["crews"]}
        assert rows == {world.ada_own.id: True, world.team.id: False}
    finally:
        await side.ws.close()


async def test_a_share_removed_drops_the_crew_from_the_list(world: World) -> None:
    store = world.server.ctx.store
    cookie = await world.cookie(world.grace, world.grace_own)
    (share,) = store.shares(world.team.id)
    store.remove_share(world.team.id, share.id)
    status, _, body = await world.request("GET", world.grace_own, CREWS_PATH, Cookie=cookie)
    assert status == 200
    assert [row["id"] for row in json.loads(body)["crews"]] == [world.grace_own.id]


async def test_the_list_needs_a_viewer_session(world: World) -> None:
    status, _, body = await world.request("GET", world.team, CREWS_PATH)
    assert status == 401
    assert json.loads(body)["code"] == "not_signed_in"
    # A session on another Crew is not one on this Crew.
    other = await world.cookie(world.ada, world.ada_own)
    status, _, _ = await world.request("GET", world.team, CREWS_PATH, Cookie=other)
    assert status == 401


async def test_a_machine_viewer_and_an_embedded_session_are_refused(world: World) -> None:
    status, _, body = await world.request(
        "GET", world.team, CREWS_PATH, **{MACHINE_AUTH_HEADER: "Bearer x"}
    )
    assert (status, json.loads(body)["code"]) == (403, "viewer_session_required")
    embedded = await world.cookie(world.ada, world.team, EmbedGrant(CONSOLE, ("chat",)))
    status, _, body = await world.request("GET", world.team, CREWS_PATH, Cookie=embedded)
    assert (status, json.loads(body)["code"]) == (403, "embedded_session")


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
    ],
)
async def test_a_read_from_another_page_is_refused(world: World, headers: dict[str, str]) -> None:
    status, body = await world.crews(world.ada, world.team, **headers)
    assert (status, body["code"]) == (403, "origin_refused")


async def test_a_sibling_crews_origin_is_another_page(world: World) -> None:
    status, body = await world.crews(world.ada, world.team, Origin=world.origin(world.ada_own))
    assert (status, body["code"]) == (403, "origin_refused")


# -- the open --------------------------------------------------------------------------


def _link(body: bytes) -> str:
    match = re.search(rb'<a href="([^"]+)">', body)
    assert match is not None, body
    return html.unescape(match.group(1).decode())


async def test_open_hands_the_browser_to_the_targets_one_time_link(world: World) -> None:
    cookie = await world.cookie(world.grace, world.team)
    status, headers, body = await world.open(cookie, world.team, world.grace_own.id)
    assert status == 200
    assert "Location" not in headers
    # Sandboxed into an opaque origin and never framed: no page on the Crew's
    # origin can read the link.
    policy = headers["Content-Security-Policy"]
    assert policy.startswith("sandbox allow-scripts;")
    assert "allow-same-origin" not in policy
    assert "frame-ancestors 'none'" in policy
    nonce = re.search(r"'nonce-([^']+)'", policy)
    assert nonce is not None and f'nonce="{nonce.group(1)}"'.encode() in body
    location = urlsplit(_link(body))
    assert f"{location.scheme}://{location.netloc}" == world.origin(world.grace_own)
    assert location.path == "/_kiro/relay/redeem"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert headers["Cache-Control"] == "no-store"
    # The link is the target's own: redeeming it signs Grace in there.
    ticket = parse_qs(location.query)["ticket"][0]
    status, redeemed, _ = await world.request(
        "GET", world.grace_own, f"/_kiro/relay/redeem?ticket={ticket}"
    )
    assert status == 303 and redeemed["Location"] == "/"


async def test_open_starts_a_stopped_crew_and_records_it(world: World) -> None:
    store = world.server.ctx.store
    assert store.crew(world.grace_own.id).desired != "running"
    cookie = await world.cookie(world.grace, world.team)
    status, _, _ = await world.open(cookie, world.team, world.grace_own.id)
    assert status == 200
    assert store.crew(world.grace_own.id).desired == "running"
    (entry,) = store.audit_entries(action_prefix="crew.open")
    assert entry.target == world.grace_own.id
    assert entry.detail.get("from_crew") == world.team.id


@pytest.mark.parametrize("who", ["stranger_crew", "missing"])
async def test_open_rechecks_access(world: World, who: str) -> None:
    cookie = await world.cookie(world.grace, world.team)
    target = world.lin_own.id if who == "stranger_crew" else "crew_" + "a" * 26
    status, headers, body = await world.open(cookie, world.team, target)
    assert status == 404
    assert b"redeem" not in body
    assert world.server.ctx.store.crew(world.lin_own.id).desired == "running"


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": ""},
        {"Origin": "null"},
        {"Sec-Fetch-Site": "cross-site"},
    ],
)
async def test_open_needs_this_crews_own_origin(world: World, headers: dict[str, str]) -> None:
    cookie = await world.cookie(world.grace, world.team)
    status, out, body = await world.open(cookie, world.team, world.grace_own.id, **headers)
    assert (status, json.loads(body)["code"]) == (403, "origin_refused")
    assert "Location" not in out


async def test_open_without_an_origin_is_refused(world: World) -> None:
    cookie = await world.cookie(world.grace, world.team)
    status, _, body = await world.request(
        "POST",
        world.team,
        OPEN_PATH,
        data=f"crew={world.grace_own.id}",
        Cookie=cookie,
        Content_Type=FORM,
    )
    assert (status, json.loads(body)["code"]) == (403, "origin_refused")


@pytest.mark.parametrize(
    "content_type, data",
    [
        ("application/json", "crew=x"),
        (FORM, "crew=a&crew=b"),
        (FORM, "nothing=1"),
        (FORM, "crew=" + "a" * 400),
    ],
)
async def test_open_takes_one_crew_in_a_small_form(
    world: World, content_type: str, data: str
) -> None:
    cookie = await world.cookie(world.grace, world.team)
    status, _, body = await world.request(
        "POST",
        world.team,
        OPEN_PATH,
        data=data,
        Cookie=cookie,
        Origin=world.origin(world.team),
        Content_Type=content_type,
    )
    assert (status, json.loads(body)["code"]) == (400, "invalid_request")


async def test_open_is_a_post_and_the_list_a_get(world: World) -> None:
    cookie = await world.cookie(world.ada, world.team)
    status, _, _ = await world.request("GET", world.team, OPEN_PATH, Cookie=cookie)
    assert status == 405
    status, _, _ = await world.request(
        "POST", world.team, CREWS_PATH, Cookie=cookie, Origin=world.origin(world.team)
    )
    assert status == 405


# -- never the Crew's ------------------------------------------------------------------


async def test_the_switcher_paths_never_reach_the_crew(world: World) -> None:
    side = await connected(world.server, world.team)
    try:
        cookie = await world.cookie(world.ada, world.team)
        status, _, _ = await world.request("GET", world.team, CREWS_PATH, Cookie=cookie)
        assert status == 200
        status, _, _ = await world.open(cookie, world.team, world.ada_own.id)
        assert status == 200
        # The next frame the Crew gets is the ordinary request after them.
        pending = asyncio.ensure_future(
            world.request("GET", world.team, "/after", Cookie=cookie)
        )
        frame = await side.recv_type("request")
        assert frame["path"] == "/after"
        await side.send(
            {"type": "response", "id": frame["id"], "status": 204, "headers": {}, "body": ""}
        )
        status, _, _ = await await_until(pending, what="the relayed request")
        assert status == 204
    finally:
        await side.ws.close()


async def test_a_crew_cannot_be_sent_or_answer_the_switcher_paths() -> None:
    for path in (CREWS_PATH, OPEN_PATH):
        frame = {"type": "request", "id": 1, "method": "GET", "path": path, "query": ""}
        frame.update(headers={}, user="u")
        with pytest.raises(FrameError) as caught:
            parse_inbound(json.dumps(frame))
        assert caught.value.code == ERR_INVALID_MESSAGE


async def test_a_crew_cookie_cannot_pose_as_the_viewer_session(world: World) -> None:
    status, _, _ = await world.request("GET", world.team, CREWS_PATH, Cookie="pcs_crew=forged")
    assert status == 401
