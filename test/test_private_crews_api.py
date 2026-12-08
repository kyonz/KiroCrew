"""Private Shared Crews ``/api/v1``: Crews, permissions, shares, open links, tokens, admin.

Every call goes through the whole server (``build_app``) with a fake orchestrator
and relay hub, and people sign in through the developer sign-in the portal uses.
"""

from __future__ import annotations

import sqlite3
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import parse_qs, urlsplit

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from private_crews_helpers import (
    PUBLIC_URL,
    Browser,
    Clock,
    FakeHub,
    FakeOrchestrator,
    add_member,
    make_ctx,
    running,
)

from kiro_crew.crew_avatar_seed import default_icon_avatar
from kiro_crew.private_crews import api
from kiro_crew.private_crews.api_common import API_PREFIX, api_errors
from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_crews.store import (
    BUSY_SECONDS,
    DB_FILE,
    SERVING_BUSY_SECONDS,
    Member,
    Store,
    is_busy,
)

ADMIN_EMAIL = "boss@corp.example"


@dataclass
class Env:
    ctx: ServerContext
    client: TestClient
    orchestrator: FakeOrchestrator
    hub: FakeHub
    clock: Clock

    async def person(self, email: str) -> Browser:
        browser = Browser(self.client)
        await browser.dev_login(email)
        return browser

    def member(self, email: str) -> Member:
        found = self.ctx.store.members_by_email(email)
        assert len(found) == 1
        return found[0]

    async def session_for(self, member: Member) -> Browser:
        """A browser signed in as an existing member (one with groups, say)."""
        session_id, session = self.ctx.store.create_web_session(member.id, 3600)
        browser = Browser(self.client)
        browser.cookies["pcs_session"] = session_id
        browser.csrf = session.csrf
        return browser


@asynccontextmanager
async def env(tmp_path: Path, **over: Any) -> AsyncIterator[Env]:
    clock = Clock()
    ctx = make_ctx(tmp_path, clock, **over)
    orchestrator = FakeOrchestrator(ctx)
    hub = FakeHub()
    ctx.orchestrator = orchestrator
    async with running(ctx) as client:
        # The relay part installs its own hub; the API reads ctx.hub per request,
        # so the fake replaces it once the app is built.
        ctx.hub = hub
        yield Env(ctx, client, orchestrator, hub, clock)


async def make_crew(browser: Browser, name: str = "Team") -> dict[str, Any]:
    status, body, _ = await browser.post("/api/v1/crews", {"name": name})
    assert status == 201, body
    return dict(body["crew"])


# -- public and identity ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_info_is_public_and_names_the_providers(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        status, body, headers = await Browser(e.client).get("/api/v1/info")
    assert status == 200
    assert body["providers"] == [{"id": "corp", "name": "Corp SSO"}]
    assert body["dev_login"] is True and body["hosted_ui"] is True
    assert body["product_name"] == "Kiro Crew" and body["api_version"] == 1
    assert headers["Cache-Control"] == "no-store"


@pytest.mark.asyncio
async def test_member_routes_need_a_sign_in(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        stranger = Browser(e.client)
        for method, path in [
            ("GET", "/api/v1/me"),
            ("GET", "/api/v1/crews"),
            ("POST", "/api/v1/crews"),
        ]:
            status, body, _ = await stranger.request(method, path)
            assert status == 401
            assert body == {
                "error": {"code": "unauthenticated", "message": "Sign in first."},
                "code": "unauthenticated",
            }


@pytest.mark.asyncio
async def test_unknown_paths_and_methods_answer_the_uniform_error(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        status, body, _ = await ada.get("/api/v1/nothing-here")
        assert status == 404 and body["error"]["code"] == "not_found"
        status, body, _ = await ada.request("PUT", "/api/v1/crews")
    assert status == 405 and body["error"]["code"] == "method_not_allowed"


@pytest.mark.asyncio
async def test_me_returns_the_csrf_value(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        status, body, _ = await ada.get("/api/v1/me")
    assert status == 200
    assert body["csrf"] == ada.csrf and body["auth"] == "session"
    assert body["member"]["role"] == "member" and body["member"]["provider"] == "dev"


@pytest.mark.asyncio
async def test_profiles_list_without_images_secrets_or_settings(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        status, body, _ = await (await e.person("ada@corp.example")).get("/api/v1/profiles")
    assert status == 200
    assert body["default_profile"] == "std"
    assert [p["id"] for p in body["profiles"]] == ["std", "local"]
    assert body["profiles"][0]["default"] is True
    assert all(set(p) >= {"id", "name", "backend"} and "env" not in p for p in body["profiles"])


# -- crews -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_read_rename_list_and_delete(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        crew = await make_crew(ada, "  Platform  ")
        assert crew["name"] == "Platform" and "kind" not in crew
        assert crew["access"] == "owner" and crew["can_open"] is True
        assert crew["profile_id"] == "std" and crew["share_count"] == 0
        assert crew["connected"] is False and crew["desired"] == "stopped"
        assert crew["url"] == f"http://{crew['endpoint_id']}.crews.localhost:8443"
        assert crew["owner"]["email"] == "ada@corp.example"
        seeded = default_icon_avatar("Platform")
        assert crew["look"] == {"pose": seeded["pose"], "bg": seeded["bg"]}
        path = f"/api/v1/crews/{crew['id']}"
        status, body, _ = await ada.request("PATCH", path, json_body={"name": "Renamed"})
        assert status == 200 and body["crew"]["name"] == "Renamed"
        status, body, _ = await ada.get("/api/v1/crews")
        assert [c["name"] for c in body["crews"]] == ["Renamed"]
        e.hub.connected.add(crew["endpoint_id"])
        status, body, _ = await ada.get(path)
        assert body["crew"]["connected"] is True
        status, _b, _h = await ada.request("DELETE", path)
        assert status == 204
        status, _b, _h = await ada.get(path)
        assert status == 404
    assert e.orchestrator.calls[-1][0] == "destroy"
    actions = [x.action for x in e.ctx.store.audit_entries()]
    assert {"crew.create", "crew.rename", "crew.delete"} <= set(actions)


@pytest.mark.asyncio
async def test_create_takes_a_chosen_profile(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        status, body, _ = await ada.post(
            "/api/v1/crews", {"name": "Mine", "profile_id": "local"}
        )
    assert status == 201 and body["crew"]["profile_id"] == "local"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body, code",
    [
        ({"name": ""}, "invalid_request"),
        ({"name": "   "}, "invalid_request"),
        ({"name": "x" * 65}, "invalid_request"),
        ({"name": "bad\nname"}, "invalid_request"),
        ({"name": "ok", "kind": "team"}, "invalid_request"),
        ({}, "invalid_request"),
        ({"name": "ok", "owner_id": "m-x"}, "invalid_request"),
        ({"name": 5}, "invalid_request"),
        (["name"], "invalid_request"),
        ({"name": "ok", "profile_id": "gpu"}, "invalid_profile"),
    ],
)
async def test_create_validates_its_body_strictly(tmp_path: Path, body: Any, code: str) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        status, answer, _ = await ada.post("/api/v1/crews", body)
    assert status == 400 and answer["error"]["code"] == code
    assert answer["error"]["message"]


@pytest.mark.asyncio
async def test_bodies_must_be_json_and_bounded(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        status, body, _ = await ada.request(
            "POST", "/api/v1/crews", data="name=x", headers={"Content-Type": "text/plain"}
        )
        assert status == 415 and body["error"]["code"] == "unsupported_media_type"
        status, body, _ = await ada.request(
            "POST", "/api/v1/crews", data="{nope", headers={"Content-Type": "application/json"}
        )
        assert status == 400 and body["error"]["code"] == "invalid_json"
        status, body, _ = await ada.request(
            "POST",
            "/api/v1/crews",
            data='{"name": "' + "x" * 70000 + '"}',
            headers={"Content-Type": "application/json"},
        )
    assert status == 413 and body["error"]["code"] == "body_too_large"


@pytest.mark.asyncio
async def test_each_member_owns_a_bounded_number_of_crews(tmp_path: Path) -> None:
    async with env(tmp_path, limits={"crews_per_member": 1}) as e:
        ada = await e.person("ada@corp.example")
        await make_crew(ada)
        status, body, _ = await ada.post("/api/v1/crews", {"name": "Two"})
    assert status == 409 and body["error"]["code"] == "crew_limit"


# -- the permission matrix -------------------------------------------------------------

_OPS = {
    "read": ("GET", "", None),
    "rename": ("PATCH", "", {"name": "New"}),
    "start": ("POST", "/start", None),
    "stop": ("POST", "/stop", None),
    "open": ("POST", "/open", {}),
    "shares": ("GET", "/shares", None),
    "share": ("POST", "/shares", {"group": "ops"}),
    "delete": ("DELETE", "", None),
}
_EXPECT = {
    "owner": {op: 200 for op in _OPS} | {"share": 201, "delete": 204},
    "teammate": {
        "read": 200,
        "rename": 403,
        "start": 200,
        "stop": 403,
        "open": 200,
        "shares": 403,
        "share": 403,
        "delete": 403,
    },
    "stranger": {op: 404 for op in _OPS},
    "admin": {op: 200 for op in _OPS} | {"open": 403, "share": 201, "delete": 204},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("who", sorted(_EXPECT))
@pytest.mark.parametrize("op", sorted(_OPS))
async def test_permission_matrix(tmp_path: Path, who: str, op: str) -> None:
    async with env(tmp_path) as e:
        owner = await e.person("ada@corp.example")
        teammate = await e.person("bob@corp.example")
        stranger = await e.person("cat@corp.example")
        admin = await e.person(ADMIN_EMAIL)
        crew = await make_crew(owner)
        status, _b, _h = await owner.post(
            f"/api/v1/crews/{crew['id']}/shares", {"email": "bob@corp.example"}
        )
        assert status == 201
        caller = {"owner": owner, "teammate": teammate, "stranger": stranger, "admin": admin}[who]
        method, suffix, body = _OPS[op]
        status, answer, _ = await caller.request(
            method, f"/api/v1/crews/{crew['id']}{suffix}", json_body=body
        )
    assert status == _EXPECT[who][op], answer
    if status == 200 and op in ("read", "start", "stop", "rename"):
        expected_access = "teammate" if who == "teammate" else who
        assert answer["crew"]["access"] == expected_access
        assert ("share_count" in answer["crew"]) is (who in ("owner", "admin"))


@pytest.mark.asyncio
async def test_listing_shows_owned_and_shared_and_admins_can_list_all(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        bob = await e.person("bob@corp.example")
        admin = await e.person(ADMIN_EMAIL)
        shared = await make_crew(ada, "Shared")
        await make_crew(ada, "Private")
        await ada.post(f"/api/v1/crews/{shared['id']}/shares", {"email": "bob@corp.example"})
        _s, body, _h = await bob.get("/api/v1/crews")
        assert [(c["name"], c["access"]) for c in body["crews"]] == [("Shared", "teammate")]
        status, _b, _h = await bob.get("/api/v1/crews", params={"scope": "all"})
        assert status == 403
        _s, body, _h = await admin.get("/api/v1/crews")
        assert body["crews"] == []
        _s, body, _h = await admin.get("/api/v1/crews", params={"scope": "all"})
        assert sorted(c["name"] for c in body["crews"]) == ["Private", "Shared"]
        assert {c["access"] for c in body["crews"]} == {"admin"}
        assert all(c["can_open"] is False for c in body["crews"])
        assert all(c["shared_with_you"] is False for c in body["crews"])


@pytest.mark.asyncio
async def test_a_crew_shared_with_an_admin_reads_as_shared_and_stays_managed(
    tmp_path: Path,
) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        bob = await e.person("bob@corp.example")
        admin = await e.person(ADMIN_EMAIL)
        crew = await make_crew(ada, "Research notebook")
        await ada.post(f"/api/v1/crews/{crew['id']}/shares", {"email": ADMIN_EMAIL})
        await ada.post(f"/api/v1/crews/{crew['id']}/shares", {"email": "bob@corp.example"})
        _s, mine, _h = await admin.get("/api/v1/crews")
        _s, everything, _h = await admin.get("/api/v1/crews", params={"scope": "all"})
        _s, as_teammate, _h = await bob.get("/api/v1/crews")
        _s, as_owner, _h = await ada.get("/api/v1/crews")
        status, renamed, _h = await admin.request(
            "PATCH", f"/api/v1/crews/{crew['id']}", json_body={"name": "Notebook"}
        )
    for listing in (mine, everything):
        [view] = listing["crews"]
        # Admin is what the caller may do; the share is why the Crew is theirs to open.
        assert (view["access"], view["shared_with_you"], view["can_open"]) == ("admin", True, True)
    assert as_teammate["crews"][0]["shared_with_you"] is True
    assert as_owner["crews"][0]["shared_with_you"] is False
    assert status == 200 and renamed["crew"]["shared_with_you"] is True


@pytest.mark.asyncio
async def test_a_malformed_crew_id_is_not_found(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        status, body, _ = await ada.get("/api/v1/crews/../../etc")
        assert status == 404
        status, body, _ = await ada.get("/api/v1/crews/c-notreal")
    assert status == 404 and body["error"]["code"] == "not_found"


@pytest.mark.asyncio
async def test_start_and_stop_go_through_the_orchestrator(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        crew = await make_crew(ada)
        _s, body, _h = await ada.post(f"/api/v1/crews/{crew['id']}/start")
        assert body["crew"]["desired"] == "running"
        _s, body, _h = await ada.post(f"/api/v1/crews/{crew['id']}/stop")
        assert body["crew"]["desired"] == "stopped"
    member = e.member("ada@corp.example")
    assert e.orchestrator.calls == [
        ("start", crew["id"], member.id),
        ("stop", crew["id"], member.id),
    ]


@pytest.mark.asyncio
async def test_without_an_orchestrator_desired_is_recorded_directly(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        e.ctx.orchestrator = None
        ada = await e.person("ada@corp.example")
        crew = await make_crew(ada)
        _s, body, _h = await ada.post(f"/api/v1/crews/{crew['id']}/start")
        assert body["crew"]["desired"] == "running"
        status, _b, _h = await ada.request("DELETE", f"/api/v1/crews/{crew['id']}")
    assert status == 204 and e.ctx.store.crew(crew["id"]) is None


# -- open ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_open_mints_a_one_time_ticket_and_starts_a_stopped_crew(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        crew = await make_crew(ada)
        status, body, _ = await ada.post(
            f"/api/v1/crews/{crew['id']}/open", {"path": "/chat/s-123?x=1"}
        )
    assert status == 200
    url = urlsplit(body["url"])
    assert f"{url.scheme}://{url.netloc}" == crew["url"]
    assert url.path == "/_kiro/relay/redeem"
    ticket = parse_qs(url.query)["ticket"][0]
    assert body["expires_in"] == 60 and body["crew"]["desired"] == "running"
    assert e.orchestrator.calls[0][0] == "start"
    redeemed = e.ctx.store.redeem_ticket(ticket, crew["id"])
    assert redeemed is not None and redeemed.path == "/chat/s-123?x=1"
    assert e.ctx.store.redeem_ticket(ticket, crew["id"]) is None


@pytest.mark.asyncio
async def test_open_does_not_restart_a_running_crew(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        crew = await make_crew(ada)
        await ada.post(f"/api/v1/crews/{crew['id']}/start")
        await ada.post(f"/api/v1/crews/{crew['id']}/open")
    assert [c[0] for c in e.orchestrator.calls] == ["start"]


@pytest.mark.asyncio
async def test_an_open_ticket_expires_after_a_minute(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        crew = await make_crew(ada)
        _s, body, _h = await ada.post(f"/api/v1/crews/{crew['id']}/open")
        ticket = parse_qs(urlsplit(body["url"]).query)["ticket"][0]
        e.clock.now += 61
    assert e.ctx.store.redeem_ticket(ticket, crew["id"]) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "chat",
        "//evil.test/",
        "/_kiro/relay/redeem",
        "/_KIRO/x",
        "/_kiro",
        "/a\\b",
        "/a\x01b",
        "/" + "a" * 2048,
    ],
)
async def test_open_refuses_paths_outside_the_crew(tmp_path: Path, path: str) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        crew = await make_crew(ada)
        status, body, _ = await ada.post(f"/api/v1/crews/{crew['id']}/open", {"path": path})
    assert status == 400 and body["error"]["code"] == "invalid_request"


# -- shares ----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sharing_by_email_id_and_group_and_listing_labels(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        await e.person("bob@corp.example")
        cat = add_member(e.ctx, "cat@corp.example", name="Cat Stevens")
        crew = await make_crew(ada)
        base = f"/api/v1/crews/{crew['id']}/shares"
        status, body, _ = await ada.post(base, {"email": "Bob@Corp.Example"})
        assert status == 201 and body["share"]["label"] == "bob"
        status, body, _ = await ada.post(base, {"member_id": cat.id})
        assert status == 201 and body["share"]["member"]["email"] == "cat@corp.example"
        # With one identity provider a bare group name is that provider's group.
        status, body, _ = await ada.post(base, {"group": "engineering"})
        assert status == 201 and body["share"]["label"] == "corp:engineering"
        status, again, _ = await ada.post(base, {"group": "corp:engineering"})
        assert again["share"]["id"] == body["share"]["id"]
        _s, listed, _h = await ada.get(base)
        labels = sorted(s["label"] for s in listed["shares"])
        assert labels == ["Cat Stevens", "bob", "corp:engineering"]
        _s, crew_now, _h = await ada.get(f"/api/v1/crews/{crew['id']}")
    assert crew_now["crew"]["share_count"] == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body, status, code",
    [
        ({}, 400, "invalid_request"),
        ({"email": "bob@corp.example", "group": "x"}, 400, "invalid_request"),
        ({"email": "not an email"}, 400, "invalid_email"),
        ({"member_id": "m-" + "a" * 26}, 404, "member_not_found"),
        ({"member_id": "not-an-id"}, 400, "invalid_request"),
        ({"email": "ada@corp.example"}, 400, "owner_share"),
        ({"group": ""}, 400, "invalid_request"),
    ],
)
async def test_share_refusals(tmp_path: Path, body: dict[str, Any], status: int, code: str) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        await e.person("bob@corp.example")
        crew = await make_crew(ada)
        got, answer, _ = await ada.post(f"/api/v1/crews/{crew['id']}/shares", body)
    assert (got, answer["error"]["code"]) == (status, code)


@pytest.mark.asyncio
async def test_an_email_share_waits_for_the_first_verified_sign_in(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        crew = await make_crew(ada)
        base = f"/api/v1/crews/{crew['id']}/shares"
        status, body, _ = await ada.post(base, {"email": "Nova@Corp.example"})
        assert status == 201
        assert body["share"]["grantee_type"] == "email"
        assert body["share"]["grantee"] == "nova@corp.example"
        # Pending, it admits nobody; another address's sign-in claims nothing.
        other = await e.session_for(add_member(e.ctx, "someone@corp.example"))
        status, _b, _h = await other.get(f"/api/v1/crews/{crew['id']}")
        assert status == 404
        nova = await e.person("nova@corp.example")
        status, seen, _ = await nova.get(f"/api/v1/crews/{crew['id']}")
        assert status == 200 and seen["crew"]["access"] == "teammate"
        _s, listed, _h = await ada.get(base)
    [share] = listed["shares"]
    assert share["grantee_type"] == "member"
    assert share["member"]["email"] == "nova@corp.example"
    assert [x.action for x in e.ctx.store.audit_entries(action_prefix="share.")] == [
        "share.claim",
        "share.add",
    ]


@pytest.mark.asyncio
async def test_a_pending_share_to_the_owner_is_dropped_when_claimed(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        crew = await make_crew(ada)
        owner = e.member("ada@corp.example")
        e.ctx.store.add_share(crew["id"], "email", "Ada@Corp.example", owner.id)
        assert e.ctx.store.claim_email_shares(owner.id, "ada@corp.example") == []
        assert e.ctx.store.shares(crew["id"]) == []


@pytest.mark.asyncio
async def test_any_crew_is_shared_and_unshared_with_no_kind_to_choose(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        await e.person("bob@corp.example")
        crew = await make_crew(ada)
        base = f"/api/v1/crews/{crew['id']}/shares"
        status, body, _ = await ada.post(base, {"email": "bob@corp.example"})
        assert status == 201
        status, _b, _h = await ada.request("DELETE", f"{base}/{body['share']['id']}")
        assert status == 204
        status, body, _ = await ada.post(base, {"email": "bob@corp.example"})
    assert status == 201


@pytest.mark.asyncio
async def test_sharing_a_crew_holding_the_owners_key_needs_a_confirmation(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        bob = await e.person("bob@corp.example")
        status, _b, _h = await ada.request(
            "PUT", "/api/v1/me/kiro-key", json_body={"key": "ksk_" + "x" * 24}
        )
        assert status == 200
        crew = await make_crew(ada)
        e.ctx.store.update_crew(
            crew["id"], credentials=("harness_login:claude", "ssh_keys"), credentials_at=5.0
        )
        base = f"/api/v1/crews/{crew['id']}"
        status, held, _ = await ada.get(base + "/credentials")
        assert status == 200
        assert held == {
            "credentials": [
                {"id": "owner_kiro_key"},
                {"id": "harness_login", "harness": "claude"},
                {"id": "ssh_keys"},
            ],
            "reported_at": 5.0,
        }
        status, refused, _ = await ada.post(base + "/shares", {"email": "bob@corp.example"})
        assert status == 409
        assert refused["error"]["code"] == "personal_credentials_unconfirmed"
        assert refused["error"]["credentials"] == held["credentials"]
        assert e.ctx.store.shares(crew["id"]) == []
        status, _b, _h = await ada.post(
            base + "/shares",
            {"email": "bob@corp.example", "confirm_personal_credentials": True},
        )
        assert status == 201
        # A teammate never reads what the owner holds.
        status, _b, _h = await bob.get(base + "/credentials")
        assert status == 403
    [row] = e.ctx.store.audit_entries(action_prefix="share.add")
    assert row.detail["credentials_confirmed"] is True


@pytest.mark.asyncio
async def test_a_crew_holding_nothing_of_its_owners_is_shared_without_asking(
    tmp_path: Path,
) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        await e.person("bob@corp.example")
        crew = await make_crew(ada)
        status, held, _ = await ada.get(f"/api/v1/crews/{crew['id']}/credentials")
        assert held == {"credentials": [], "reported_at": None}
        status, _b, _h = await ada.post(
            f"/api/v1/crews/{crew['id']}/shares", {"email": "bob@corp.example"}
        )
    assert status == 201


@pytest.mark.asyncio
async def test_two_members_with_one_email_must_be_shared_by_id(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        await e.person("twin@corp.example")
        add_member(e.ctx, "twin@corp.example")
        crew = await make_crew(ada)
        status, body, _ = await ada.post(
            f"/api/v1/crews/{crew['id']}/shares", {"email": "twin@corp.example"}
        )
    assert status == 409 and body["error"]["code"] == "ambiguous_email"


@pytest.mark.asyncio
async def test_an_unverified_email_is_never_matched_shown_or_found(tmp_path: Path) -> None:
    """A provider that does not verify ``email`` lets anyone claim a colleague's address."""
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        mallory = add_member(e.ctx, "victim@corp.example", name="Mallory", verified=False)
        assert not mallory.email_verified and mallory.to_public()["email_verified"] is False
        crew = await make_crew(ada)
        status, body, _ = await ada.post(
            f"/api/v1/crews/{crew['id']}/shares", {"email": "victim@corp.example"}
        )
        # Nobody verified holds the address, so the share waits for one who does.
        assert status == 201 and body["share"]["grantee_type"] == "email"
        assert all(s.grantee != mallory.id for s in e.ctx.store.shares(crew["id"]))
        _s, found, _h = await ada.get("/api/v1/directory", params={"q": "victim"})
        assert found["members"] == []
        _s, found, _h = await ada.get("/api/v1/directory", params={"q": "mallory"})
        assert found["members"] == [{"id": mallory.id, "name": "Mallory", "email": ""}]
        status, body, _ = await ada.post(
            f"/api/v1/crews/{crew['id']}/shares", {"member_id": mallory.id}
        )
        assert status == 201 and body["share"]["member"]["email"] == ""
        # The real owner of the address signs in with it verified and is matched.
        victim = add_member(e.ctx, "victim@corp.example", name="Victor")
        assert e.ctx.store.members_by_email("victim@corp.example") == [victim]


@pytest.mark.asyncio
async def test_a_group_share_admits_whoever_holds_the_group(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        dan = await e.session_for(add_member(e.ctx, "dan@corp.example", groups=("ops",)))
        crew = await make_crew(ada)
        await ada.post(f"/api/v1/crews/{crew['id']}/shares", {"group": "ops"})
        status, body, _ = await dan.post(f"/api/v1/crews/{crew['id']}/open")
    assert status == 200 and body["crew"]["access"] == "teammate"


@pytest.mark.asyncio
async def test_removing_a_share_ends_access_on_the_next_request(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        bob = await e.person("bob@corp.example")
        crew = await make_crew(ada)
        base = f"/api/v1/crews/{crew['id']}/shares"
        _s, body, _h = await ada.post(base, {"email": "bob@corp.example"})
        status, _b, _h = await bob.get(f"/api/v1/crews/{crew['id']}")
        assert status == 200
        status, _b, _h = await ada.request("DELETE", f"{base}/{body['share']['id']}")
        assert status == 204
        # The relay ends the open streams of whoever may not open the Crew now.
        assert e.hub.ended == [("", crew["id"])]
        status, _b, _h = await bob.get(f"/api/v1/crews/{crew['id']}")
        assert status == 404
        status, answer, _ = await ada.request("DELETE", f"{base}/{body['share']['id']}")
    assert status == 404 and answer["error"]["code"] == "not_found"


# -- directory -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_directory_finds_active_people_and_groups(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        add_member(e.ctx, "bob@corp.example", groups=("engineering",))
        gone = add_member(e.ctx, "bobby@corp.example")
        e.ctx.store.set_member_status(gone.id, "disabled")
        _s, body, _h = await ada.get("/api/v1/directory", params={"q": "bob"})
        assert [m["email"] for m in body["members"]] == ["bob@corp.example"]
        assert set(body["members"][0]) == {"id", "name", "email"}
        _s, body, _h = await ada.get("/api/v1/directory", params={"q": "eng"})
        assert body["groups"] == ["corp:engineering"]
        _s, body, _h = await ada.get("/api/v1/directory")
        assert "ada@corp.example" not in [m["email"] for m in body["members"]]
        status, _b, _h = await ada.get("/api/v1/directory", params={"limit": "0"})
    assert status == 400


# -- tokens and CSRF -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tokens_show_their_secret_once_and_work_without_csrf(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        status, body, _ = await ada.post("/api/v1/tokens", {"name": "ci", "expires_in_days": 30})
        assert status == 201 and body["secret"].startswith("pcs_pat_")
        secret, token_id = body["secret"], body["token"]["id"]
        _s, listed, _h = await ada.get("/api/v1/tokens")
        assert listed["tokens"][0]["id"] == token_id and "secret" not in listed["tokens"][0]
        robot = Browser(e.client, origin="")
        robot.token = secret
        status, me, _ = await robot.get("/api/v1/me")
        assert status == 200 and me["auth"] == "api_token" and me["csrf"] is None
        status, created, _ = await robot.post("/api/v1/crews", {"name": "Bot"})
        assert status == 201
        status, refused, _ = await robot.post("/api/v1/tokens", {"name": "more"})
        assert status == 403 and refused["error"]["code"] == "session_required"
        status, _b, _h = await ada.request("DELETE", f"/api/v1/tokens/{token_id}")
        assert status == 204
        status, gone, _ = await robot.get("/api/v1/me")
    assert status == 401 and gone["error"]["code"] == "invalid_token"


@pytest.mark.asyncio
async def test_an_expired_or_foreign_bearer_is_refused(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        _s, body, _h = await ada.post("/api/v1/tokens", {"name": "short", "expires_in_days": 1})
        robot = Browser(e.client)
        robot.token = body["secret"]
        e.clock.now += 86401
        status, refused, _ = await robot.get("/api/v1/crews")
        assert status == 401 and refused["error"]["code"] == "invalid_token"
        robot.token = "pck_not-a-member-token"
        status, refused, _ = await robot.get("/api/v1/crews")
    assert status == 401 and refused["error"]["code"] == "invalid_token"


@pytest.mark.asyncio
async def test_a_bad_bearer_is_not_rescued_by_a_good_cookie(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        ada.token = "pcs_pat_forged"
        status, body, _ = await ada.get("/api/v1/me")
    assert status == 401 and body["error"]["code"] == "invalid_token"


@pytest.mark.asyncio
async def test_token_deletion_is_scoped_to_its_owner(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        bob = await e.person("bob@corp.example")
        _s, body, _h = await ada.post("/api/v1/tokens", {"name": "mine"})
        status, answer, _ = await bob.request("DELETE", f"/api/v1/tokens/{body['token']['id']}")
    assert status == 404 and answer["error"]["code"] == "not_found"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "csrf, origin, code",
    [
        ("", PUBLIC_URL, "csrf_failed"),
        ("wrong", PUBLIC_URL, "csrf_failed"),
        (None, "https://evil.test", "origin_mismatch"),
        (None, "", "origin_mismatch"),
        (None, "http://127.0.0.1:9999", "origin_mismatch"),
    ],
)
async def test_session_writes_need_the_csrf_header_and_our_origin(
    tmp_path: Path, csrf: Any, origin: str, code: str
) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        if csrf is not None:
            ada.csrf = csrf
        ada.origin = origin
        status, body, _ = await ada.post("/api/v1/crews", {"name": "x"})
        assert status == 403 and body["error"]["code"] == code
        status, _b, _h = await ada.get("/api/v1/crews")
    assert status == 200
    assert e.ctx.store.all_crews() == []


@pytest.mark.asyncio
async def test_a_disabled_member_is_refused_everywhere(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        _s, body, _h = await ada.post("/api/v1/tokens", {"name": "ci"})
        robot = Browser(e.client)
        robot.token = body["secret"]
        e.ctx.store.set_member_status(e.member("ada@corp.example").id, "disabled")
        status, answer, _ = await robot.get("/api/v1/crews")
        assert status == 403 and answer["error"]["code"] == "member_disabled"
        status, answer, _ = await ada.get("/api/v1/crews")
        assert status == 401
        status, _b, _h = await robot.get("/api/v1/info")
    assert status == 200


# -- admin -----------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", "/api/v1/admin/members"),
        ("PATCH", "/api/v1/admin/members/m-" + "a" * 26),
        ("GET", "/api/v1/admin/runners"),
        ("DELETE", "/api/v1/admin/runners/r-" + "a" * 16),
        ("POST", "/api/v1/admin/runners/registration-tokens"),
        ("GET", "/api/v1/admin/audit"),
    ],
)
async def test_admin_routes_refuse_members(tmp_path: Path, method: str, path: str) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        status, body, _ = await ada.request(method, path, json_body={} if method != "GET" else None)
    assert status == 403 and body["error"]["code"] == "forbidden"


@pytest.mark.asyncio
async def test_admins_change_roles_and_status_but_keep_one_admin(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        admin = await e.person(ADMIN_EMAIL)
        await e.person("ada@corp.example")
        _s, body, _h = await admin.get("/api/v1/admin/members")
        assert {m["email"] for m in body["members"]} == {ADMIN_EMAIL, "ada@corp.example"}
        me = e.member(ADMIN_EMAIL)
        ada = e.member("ada@corp.example")
        status, body, _ = await admin.request(
            "PATCH", f"/api/v1/admin/members/{me.id}", json_body={"role": "member"}
        )
        assert status == 409 and body["error"]["code"] == "last_admin"
        status, body, _ = await admin.request(
            "PATCH", f"/api/v1/admin/members/{ada.id}", json_body={"role": "admin"}
        )
        assert status == 200 and body["member"]["role"] == "admin"
        status, body, _ = await admin.request(
            "PATCH", f"/api/v1/admin/members/{ada.id}", json_body={"status": "disabled"}
        )
        assert status == 200 and body["member"]["status"] == "disabled"
        assert e.hub.ended == [(ada.id, None)]
        status, body, _ = await admin.request(
            "PATCH", f"/api/v1/admin/members/{ada.id}", json_body={}
        )
        assert status == 400
        status, body, _ = await admin.request(
            "PATCH", f"/api/v1/admin/members/{ada.id}", json_body={"role": "owner"}
        )
        assert status == 400
        status, body, _ = await admin.request(
            "PATCH", "/api/v1/admin/members/m-" + "a" * 26, json_body={"role": "admin"}
        )
    assert status == 404
    actions = [(x.action, x.detail) for x in e.ctx.store.audit_entries()]
    assert ("member.status", {"status": "disabled"}) in actions
    assert ("member.role", {"role": "admin"}) in actions


@pytest.mark.asyncio
async def test_runner_registration_list_and_removal(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        admin = await e.person(ADMIN_EMAIL)
        status, body, _ = await admin.post(
            "/api/v1/admin/runners/registration-tokens",
            {"labels": ["gpu", "gpu", "eu-1"], "expires_in_hours": 2},
        )
        assert status == 201
        assert body["labels"] == ["eu-1", "gpu"]
        assert body["command"] == (
            f"kirocrew private-crews runner --server {PUBLIC_URL} --token {body['token']}"
            " --labels eu-1,gpu"
        )
        status, process, _ = await admin.post(
            "/api/v1/admin/runners/registration-tokens", {"isolation": "process"}
        )
        assert status == 201
        assert process["command"] == (
            f"kirocrew private-crews runner --server {PUBLIC_URL} --token {process['token']}"
            " --isolation process"
        )
        runner, _secret = e.ctx.store.register_runner(
            body["token"], name="box-1", labels=(), capacity=2, info={}
        )
        _s, listed, _h = await admin.get("/api/v1/admin/runners")
        assert listed["runners"][0]["labels"] == ["eu-1", "gpu"]
        assert listed["runners"][0]["online"] is True and listed["runners"][0]["load"] == 0
        e.clock.now += 121
        _s, listed, _h = await admin.get("/api/v1/admin/runners")
        assert listed["runners"][0]["online"] is False
        status, _b, _h = await admin.request("DELETE", f"/api/v1/admin/runners/{runner.id}")
        assert status == 204
        status, _b, _h = await admin.request("DELETE", f"/api/v1/admin/runners/{runner.id}")
        assert status == 404
        status, bad, _ = await admin.post(
            "/api/v1/admin/runners/registration-tokens", {"labels": ["Not A Label"]}
        )
    assert status == 400 and bad["error"]["code"] == "invalid_request"
    assert e.orchestrator.wakes == 1


@pytest.mark.asyncio
async def test_the_audit_log_pages_newest_first_with_labels(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        admin = await e.person(ADMIN_EMAIL)
        ada = await e.person("ada@corp.example")
        for n in range(3):
            await make_crew(ada, f"C{n}")
        _s, page, _h = await admin.get("/api/v1/admin/audit", params={"limit": "2"})
        assert [x["action"] for x in page["entries"]] == ["crew.create", "crew.create"]
        assert page["entries"][0]["actor_label"] == "ada"
        assert page["next_before"] == page["entries"][-1]["id"]
        _s, rest, _h = await admin.get(
            "/api/v1/admin/audit", params={"before": str(page["next_before"]), "limit": "500"}
        )
        assert rest["next_before"] is None
        assert all(x["id"] < page["next_before"] for x in rest["entries"])
        crew_id = page["entries"][0]["target"]
        _s, only, _h = await admin.get("/api/v1/admin/audit", params={"target": crew_id})
        assert [x["target"] for x in only["entries"]] == [crew_id]
        assert only["labels"][crew_id] == "C2"
        _s, by_ada, _h = await admin.get(
            "/api/v1/admin/audit", params={"actor": e.member("ada@corp.example").id}
        )
        assert {x["actor_label"] for x in by_ada["entries"]} == {"ada"}
        _s, crews, _h = await admin.get("/api/v1/admin/audit", params={"action": "crew."})
    assert [x["action"] for x in crews["entries"]] == ["crew.create"] * 3


# -- the OpenAPI document --------------------------------------------------------------


@pytest.mark.asyncio
async def test_openapi_matches_the_router_both_ways(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        status, doc, _ = await Browser(e.client).get("/api/v1/openapi.json")
        registered = {
            (route.method, route.resource.canonical)
            for route in e.client.app.router.routes()
            if route.resource is not None
            and route.resource.canonical.startswith(API_PREFIX + "/")
            and route.method != "HEAD"
        }
    assert status == 200 and doc["openapi"].startswith("3.1")
    documented = {
        (method.upper(), API_PREFIX + path) for path, ops in doc["paths"].items() for method in ops
    }
    assert documented == registered
    ids = [op["operationId"] for ops in doc["paths"].values() for op in ops.values()]
    assert len(ids) == len(set(ids)) == len(api.ROUTES)
    assert doc["servers"] == [{"url": PUBLIC_URL + API_PREFIX}]
    assert doc["components"]["securitySchemes"]["session"]["name"] == "pcs_session"


def test_every_documented_reference_resolves(tmp_path: Path) -> None:
    from private_crews_helpers import raw_config

    from kiro_crew.private_crews.api_openapi import COMPONENTS, document
    from kiro_crew.private_crews.config import parse_config

    doc = document(parse_config(raw_config(), tmp_path), api.ROUTES)

    def refs(node: Any) -> list[str]:
        if isinstance(node, dict):
            found = [node["$ref"]] if "$ref" in node else []
            return found + [r for v in node.values() for r in refs(v)]
        if isinstance(node, list):
            return [r for v in node for r in refs(v)]
        return []

    names = {r.rsplit("/", 1)[1] for r in refs(doc)}
    assert names <= set(COMPONENTS)
    assert "x-trim" not in str(doc)


def test_every_body_schema_rejects_unknown_fields() -> None:
    for route in api.ROUTES:
        if route.body is not None:
            assert route.body["type"] == "object"
            assert route.body.get("additionalProperties") is False, route.operation_id


# -- failures the handlers did not expect ------------------------------------------------


async def _answer_of(handler: Any) -> tuple[int, Any]:
    app = web.Application(middlewares=[api_errors])
    app.router.add_get(API_PREFIX + "/probe", handler)
    async with TestClient(TestServer(app)) as http:
        resp = await http.get(API_PREFIX + "/probe")
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_an_unexpected_failure_answers_the_uniform_error_body() -> None:
    async def broken(request: Any) -> Any:
        raise RuntimeError("boom")

    status, body = await _answer_of(broken)
    assert status == 500
    assert body == {
        "error": {"code": "internal_error", "message": "Something went wrong on the server."},
        "code": "internal_error",
    }


@pytest.mark.asyncio
async def test_a_write_another_connection_holds_up_answers_busy(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock())
    other = sqlite3.connect(str(tmp_path / DB_FILE), isolation_level=None)
    try:
        assert ctx.store._db.execute("PRAGMA busy_timeout").fetchone()[0] == int(
            SERVING_BUSY_SECONDS * 1000
        )
        other.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError) as caught:
            ctx.store.audit("test", "probe")
        assert is_busy(caught.value)

        async def writes(request: Any) -> Any:
            ctx.store.audit("test", "probe")

        status, body = await _answer_of(writes)
        assert status == 503 and body["code"] == "busy"
    finally:
        other.close()
        ctx.store.close()


def test_an_admin_connection_keeps_the_patient_wait(tmp_path: Path) -> None:
    store = Store.open(tmp_path)
    try:
        assert store._db.execute("PRAGMA busy_timeout").fetchone()[0] == int(BUSY_SECONDS * 1000)
    finally:
        store.close()
