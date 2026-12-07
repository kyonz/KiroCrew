"""Access that ends ends the viewer's open streams on the relay at once.

Removing a share, disabling a member and resetting or changing a password end the
stores' sessions; :func:`~kiro_crew.private_crews.context.end_viewer_access` ends
the WebSockets and requests the viewer already has open through the hub, which
otherwise kept relaying until they closed on their own. The Crew's side is a
scripted host leg, so each test reads the frames the relay sent.
"""

from __future__ import annotations

import asyncio
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any

import aiohttp
import pytest
import pytest_asyncio
from private_crews_relay_helpers import (
    Clock,
    RelayServer,
    add_member,
    connected,
    relay_context,
    running_crew,
)

from kiro_crew.private_crews.context import end_viewer_access
from kiro_crew.private_crews.relay.host_leg import WS_CLOSE_ACCESS_REVOKED
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def server(tmp_path: Path):
    async with RelayServer(relay_context(tmp_path, Clock())) as srv:
        yield srv


class Viewer:
    """One member's WebSocket to the Crew, and the ``ws-upgrade`` the Crew saw."""

    def __init__(self, ws: aiohttp.ClientWebSocketResponse, upgrade: dict[str, Any]) -> None:
        self.ws = ws
        self.upgrade = upgrade


async def _open(server: RelayServer, side: Any, crew: Any, member: Any) -> Viewer:
    store = server.ctx.store
    host = server.crew_host(crew)
    ticket = store.create_ticket(member.id, crew.id, "/", 60)
    session = server.session
    assert session is not None
    async with session.get(
        server.base + f"/_kiro/relay/redeem?ticket={ticket}",
        headers={"Host": host},
        allow_redirects=False,
    ) as redeemed:
        assert redeemed.status == 303
        jar: SimpleCookie = SimpleCookie()
        jar.load(redeemed.headers["Set-Cookie"])
    (name,) = jar.keys()
    ws = await session.ws_connect(
        server.base + "/ws",
        headers={
            "Host": host,
            "Cookie": f"{name}={jar[name].value}",
            "Origin": f"https://{host}",
        },
    )
    return Viewer(ws, await side.recv_type("ws-upgrade"))


async def _closed_with(viewer: Viewer) -> Any:
    msg = await await_until(asyncio.ensure_future(viewer.ws.receive()))
    assert msg.type == aiohttp.WSMsgType.CLOSE
    return msg.data


async def test_removing_a_share_closes_the_viewers_it_admitted(server: RelayServer) -> None:
    store = server.ctx.store
    owner = add_member(store, "owner")
    mate = add_member(store, "mate", groups=("eng",))
    named = add_member(store, "named", groups=("eng",))
    crew = running_crew(store, owner, kind="team")
    group_share = store.add_share(crew.id, "group", mate.group_keys[0], owner.id)
    store.add_share(crew.id, "member", named.id, owner.id)
    side = await connected(server, crew)
    mates = await _open(server, side, crew, mate)
    nameds = await _open(server, side, crew, named)
    owners = await _open(server, side, crew, owner)

    store.remove_share(crew.id, group_share.id)
    await end_viewer_access(server.ctx, crew_id=crew.id)

    assert await _closed_with(mates) == WS_CLOSE_ACCESS_REVOKED
    # The Crew is told the viewer left.
    assert await side.recv() == {
        "type": "ws-close",
        "id": mates.upgrade["id"],
        "reason": "access revoked",
    }
    # Another share still admits one; the owner always may.
    for kept in (nameds, owners):
        await kept.ws.send_str("still here")
        frame = await side.recv()
        assert frame == {"type": "ws-frame", "id": kept.upgrade["id"], "data": "still here"}


async def test_a_disabled_member_is_closed_out_of_every_crew(server: RelayServer) -> None:
    store = server.ctx.store
    owner = add_member(store, "owner")
    admin = add_member(store, "admin")
    store.set_member_role(admin.id, "admin")
    mate = add_member(store, "mate", groups=("eng",))
    crew = running_crew(store, owner, kind="team")
    store.add_share(crew.id, "group", mate.group_keys[0], owner.id)
    side = await connected(server, crew)
    viewer = await _open(server, side, crew, mate)

    store.set_member_status(mate.id, "disabled")
    await end_viewer_access(server.ctx, mate.id)

    assert await _closed_with(viewer) == WS_CLOSE_ACCESS_REVOKED
    assert await side.recv() == {
        "type": "ws-close",
        "id": viewer.upgrade["id"],
        "reason": "access revoked",
    }
    assert server.ctx.hub is not None
    assert server.ctx.hub.connected_people(crew.endpoint_id) == 0
