"""The lease service (``POST /cps``): the calls a hosted Crew and a relay viewer make.

Answers and refusals are checked against the relay protocol v1 backend fixtures,
and the viewer calls are also made with the Crew's own viewer client
(``relay_viewer.cps``), so a shape this service answers is one a Crew reads.
"""

from __future__ import annotations

import base64
import json
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from private_crews_relay_helpers import (
    INSTANCE,
    OTHER_INSTANCE,
    Clock,
    RelayServer,
    add_member,
    fixture,
    relay_context,
    relay_user,
    running_crew,
)

from kiro_crew.private_crews import lease_service
from kiro_crew.private_crews.lease_service import (
    LEASE_SECONDS,
    MINT_LIMIT,
    MINT_THRESHOLD_SECONDS,
)
from kiro_crew.private_crews.relay.hub import RelayHubImpl
from kiro_crew.relay_client import access_token as crew_access_token
from kiro_crew.relay_client.lease import parse_answer, refusal_of, takeover_wait
from kiro_crew.relay_viewer import cps as viewer_cps

pytestmark = pytest.mark.asyncio

KEY_HEADERS = "API_KEY"


def _claims(token: str) -> dict[str, Any]:
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def _renew_body(**over: Any) -> dict[str, Any]:
    body = dict(fixture("backend/renew-crew-lease.request")["examples"][0]["body"])
    body["crewInstanceId"] = INSTANCE
    body.update(over)
    return body


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest_asyncio.fixture
async def server(tmp_path: Path, clock: Clock):
    async with RelayServer(relay_context(tmp_path, clock)) as srv:
        yield srv


async def test_a_first_renewal_holds_the_lease_and_mints_a_host_token(
    server: RelayServer, clock: Clock
) -> None:
    store = server.ctx.store
    owner = add_member(store, "owner")
    crew = running_crew(store, owner)
    key = store.rotate_crew_key(crew.id)

    status, body, headers = await server.cps(
        "RenewCrewLease", _renew_body(), bearer=key, token_type=KEY_HEADERS
    )

    assert status == 200, body
    fields = set(fixture("backend/renew-crew-lease.response")["fields"])
    assert set(body) == fields
    assert body["endpointId"] == crew.endpoint_id
    assert body["hostUrl"] == "https://crews.example.com/_relay/host"
    assert body["crewUrl"] == f"https://{crew.endpoint_id}.crews.example.com"
    assert body["leaseExpiresAt"] == int(clock.now) + LEASE_SECONDS
    assert 54 <= body["renewInSeconds"] <= 60
    assert headers["Content-Type"].startswith("application/x-amz-json-1.0")
    assert parsedate_to_datetime(headers["Date"]).timestamp() == int(clock.now)
    # The Crew's own answer parser takes it, and the token is one this server admits.
    answer = parse_answer(body)
    assert answer.host_token == body["hostToken"]
    claims = server.ctx.signer.verify_host_token(body["hostToken"])
    assert (claims.endpoint_id, claims.instance_id) == (crew.endpoint_id, INSTANCE)
    assert _claims(body["hostToken"])["kind"] == "team"
    assert claims.subject == crew.id
    assert body["hostTokenExpiresAt"] == int(claims.expires_at)
    lease = store.lease(crew.id)
    assert lease is not None and lease.instance_id == INSTANCE
    assert [e.action for e in store.audit_entries()] == ["crew.lease.start"]


async def test_every_host_token_is_the_relays_team_kind_naming_the_crew(
    server: RelayServer,
) -> None:
    """Every Crew here can be shared, so none is bound as one person's Crew."""
    store = server.ctx.store
    owner = add_member(store, "owner")
    crew = running_crew(store, owner)
    key = store.rotate_crew_key(crew.id)

    _, body, _ = await server.cps("RenewCrewLease", _renew_body(), bearer=key, token_type="API_KEY")

    assert _claims(body["hostToken"])["sub"] == crew.id != relay_user(owner)
    assert _claims(body["hostToken"])["kind"] == "team"


async def test_a_crew_reports_its_credential_labels_with_its_key(
    server: RelayServer, clock: Clock
) -> None:
    store = server.ctx.store
    crew = running_crew(store, add_member(store, "owner"))
    key = store.rotate_crew_key(crew.id)
    labels = ["ssh_keys", "harness_login:codex", "kiro_sign_in"]

    status, body, _ = await server.cps(
        "ReportCrewCredentials", {"credentials": labels}, bearer=key, token_type="API_KEY"
    )

    assert (status, body) == (200, {})
    held = store.crew(crew.id)
    assert held is not None
    assert held.credentials == ("harness_login:codex", "kiro_sign_in", "ssh_keys")
    assert held.credentials_at == clock.now


@pytest.mark.parametrize(
    "credentials", [["a secret value"], "ssh_keys", ["harness_login:Bad Id"], ["x"] * 40]
)
async def test_a_report_of_anything_but_known_labels_is_refused(
    server: RelayServer, credentials: object
) -> None:
    store = server.ctx.store
    crew = running_crew(store, add_member(store, "owner"))
    key = store.rotate_crew_key(crew.id)

    status, body, _ = await server.cps(
        "ReportCrewCredentials", {"credentials": credentials}, bearer=key, token_type="API_KEY"
    )

    assert status == 400 and body["__type"] == "ValidationException"
    held = store.crew(crew.id)
    assert held is not None and held.credentials == ()


async def test_a_report_needs_the_crews_own_key(server: RelayServer) -> None:
    store = server.ctx.store
    crew = running_crew(store, add_member(store, "owner"))
    _, token = store.create_api_token(crew.owner_id, "cli")

    status, _body, _ = await server.cps(
        "ReportCrewCredentials", {"credentials": ["ssh_keys"]}, bearer=token
    )

    assert status == 401
    held = store.crew(crew.id)
    assert held is not None and held.credentials == ()


async def test_a_crew_reports_when_its_next_cron_job_runs(
    server: RelayServer, clock: Clock
) -> None:
    store = server.ctx.store
    crew = running_crew(store, add_member(store, "owner"))
    key = store.rotate_crew_key(crew.id)
    run_at = int(clock.now) + 3600

    status, body, _ = await server.cps(
        "ReportCrewSchedule", {"nextWakeAt": run_at}, bearer=key, token_type="API_KEY"
    )
    assert (status, body) == (200, {})
    held = store.crew(crew.id)
    assert held is not None and held.next_wake_at == run_at

    # No job left: null clears it.
    status, _, _ = await server.cps(
        "ReportCrewSchedule", {"nextWakeAt": None}, bearer=key, token_type="API_KEY"
    )
    assert status == 200
    held = store.crew(crew.id)
    assert held is not None and held.next_wake_at == 0


@pytest.mark.parametrize("value", ["soon", True, -1, 10**12])
async def test_a_schedule_report_out_of_range_is_refused(
    server: RelayServer, value: object
) -> None:
    store = server.ctx.store
    crew = running_crew(store, add_member(store, "owner"))
    key = store.rotate_crew_key(crew.id)

    status, body, _ = await server.cps(
        "ReportCrewSchedule", {"nextWakeAt": value}, bearer=key, token_type="API_KEY"
    )

    assert status == 400 and body["__type"] == "ValidationException"
    held = store.crew(crew.id)
    assert held is not None and held.next_wake_at == 0


async def test_a_renewal_mints_again_only_near_the_tokens_end(
    server: RelayServer, clock: Clock
) -> None:
    store = server.ctx.store
    crew = running_crew(store, add_member(store, "owner"))
    key = store.rotate_crew_key(crew.id)
    _, first, _ = await server.cps(
        "RenewCrewLease", _renew_body(), bearer=key, token_type="API_KEY"
    )

    clock.now += 60
    _, second, _ = await server.cps(
        "RenewCrewLease",
        _renew_body(leaseVersion=first["leaseVersion"]),
        bearer=key,
        token_type="API_KEY",
    )
    assert "hostToken" not in second
    assert second["leaseExpiresAt"] == int(clock.now) + LEASE_SECONDS

    clock.now = first["hostTokenExpiresAt"] - MINT_THRESHOLD_SECONDS + 1
    _, third, _ = await server.cps(
        "RenewCrewLease",
        _renew_body(leaseVersion=first["leaseVersion"]),
        bearer=key,
        token_type="API_KEY",
    )
    assert third["hostToken"] != first["hostToken"]
    # Only the start is an audit row, never a renewal.
    assert [e.action for e in store.audit_entries()] == ["crew.lease.start"]


async def test_another_instance_waits_for_the_takeover_time(
    server: RelayServer, clock: Clock
) -> None:
    store = server.ctx.store
    crew = running_crew(store, add_member(store, "owner"))
    key = store.rotate_crew_key(crew.id)
    await server.cps("RenewCrewLease", _renew_body(), bearer=key, token_type="API_KEY")

    clock.now += 100
    status, body, headers = await server.cps(
        "RenewCrewLease",
        _renew_body(crewInstanceId=OTHER_INSTANCE),
        bearer=key,
        token_type="API_KEY",
    )

    assert status == 409
    assert refusal_of(body, headers.get("X-Amzn-ErrorType")) == ("IdentityInUseException", None)
    assert body["takeoverAfter"] == int(clock.now) - 100 + LEASE_SECONDS
    # The Crew's own wait rule reads the same Date: 200 s, clamped to its ceiling.
    assert takeover_wait(body, headers["Date"]) == 120.0

    clock.now += LEASE_SECONDS
    status, body, _ = await server.cps(
        "RenewCrewLease",
        _renew_body(crewInstanceId=OTHER_INSTANCE),
        bearer=key,
        token_type="API_KEY",
    )
    assert status == 200 and "hostToken" in body
    assert [e.action for e in store.audit_entries()].count("crew.lease.start") == 2


@pytest.mark.parametrize("why", ["stopped", "deleted", "rotated", "owner_disabled"])
async def test_a_crew_that_may_not_run_is_refused_access(server: RelayServer, why: str) -> None:
    store = server.ctx.store
    owner = add_member(store, "owner")
    add_member(store, "admin")
    store.set_member_role(store.members(query="admin")[0].id, "admin")
    crew = running_crew(store, owner)
    key = store.rotate_crew_key(crew.id)
    if why == "stopped":
        store.update_crew(crew.id, desired="stopped")
    elif why == "deleted":
        store.delete_crew(crew.id)
    elif why == "rotated":
        store.rotate_crew_key(crew.id)
    else:
        store.set_member_status(owner.id, "disabled")

    status, body, headers = await server.cps(
        "RenewCrewLease", _renew_body(), bearer=key, token_type="API_KEY"
    )

    assert status == 403
    assert body["__type"] == headers["X-Amzn-ErrorType"] == "AccessDeniedException"
    assert body["reason"] == "CREW_ACCESS_NOT_GRANTED"
    assert store.lease(crew.id) is None


@pytest.mark.parametrize(
    "token_type, bearer",
    [("", "key"), ("api_key", "key"), ("EXTERNAL_IDP", "key"), ("API_KEY", "")],
)
async def test_a_crew_call_without_its_key_as_an_api_key_is_a_sign_in_failure(
    server: RelayServer, token_type: str, bearer: str
) -> None:
    store = server.ctx.store
    crew = running_crew(store, add_member(store, "owner"))
    key = store.rotate_crew_key(crew.id) if bearer else ""

    status, body, _ = await server.cps(
        "RenewCrewLease", _renew_body(), bearer=key, token_type=token_type
    )

    assert status == 401 and "__type" not in body


@pytest.mark.parametrize(
    "over",
    [
        {"crewInstanceId": ""},
        {"crewInstanceId": "has space"},
        {"leaseVersion": "7"},
        {"relay": {"endpointId": "a" * 26, "connectionStatus": "CONNECTED"}},
        {"protocolVersion": "0"},
    ],
)
async def test_a_malformed_renewal_is_a_validation_refusal(
    server: RelayServer, over: dict[str, Any]
) -> None:
    store = server.ctx.store
    crew = running_crew(store, add_member(store, "owner"))
    key = store.rotate_crew_key(crew.id)

    status, body, _ = await server.cps(
        "RenewCrewLease", _renew_body(**over), bearer=key, token_type="API_KEY"
    )

    assert status == 400 and body["__type"] == "ValidationException"


async def test_a_release_ends_the_lease_at_once(server: RelayServer) -> None:
    store = server.ctx.store
    crew = running_crew(store, add_member(store, "owner"))
    key = store.rotate_crew_key(crew.id)
    await server.cps("RenewCrewLease", _renew_body(), bearer=key, token_type="API_KEY")
    body = fixture("backend/release-crew-instance-lease.request")["examples"][0]["body"]

    status, answer, _ = await server.cps(
        "ReleaseCrewInstanceLease", body, bearer=key, token_type="API_KEY"
    )

    assert (status, answer) == (200, {})
    assert store.lease(crew.id) is None
    status, _, _ = await server.cps(
        "RenewCrewLease",
        _renew_body(crewInstanceId=OTHER_INSTANCE),
        bearer=key,
        token_type="API_KEY",
    )
    assert status == 200
    assert "crew.lease.release" in [e.action for e in store.audit_entries()]


async def test_an_unknown_operation_is_refused(server: RelayServer) -> None:
    status, body, _ = await server.cps("DeleteEverything", {})
    assert status == 400 and body["__type"] == "UnknownOperationException"


# -- the viewer's calls ---------------------------------------------------------------------


def _connect(server: RelayServer, *crews: Any) -> None:
    """Mark *crews* connected in the hub, as a live host leg would."""
    hub = server.hub
    assert isinstance(hub, RelayHubImpl)

    class _Live:
        closing = False

        async def close(self, code: int, reason: str = "") -> None:
            self.closing = True

    for crew in crews:
        hub._connections[crew.endpoint_id] = _Live()  # type: ignore[assignment]


async def test_the_list_names_the_crews_a_member_can_open_shared_first(
    server: RelayServer,
) -> None:
    store = server.ctx.store
    me = add_member(store, "me", groups=("eng",))
    other = add_member(store, "other")
    mine = running_crew(store, me, name="Desk Crew")
    shared = running_crew(store, other, name="Build team Crew")
    store.add_share(shared.id, "group", me.group_keys[0], other.id)
    running_crew(store, other, name="Not shared")
    running_crew(store, other, name="Their own")
    _connect(server, shared)
    _, token = store.create_api_token(me.id, "cli")

    status, body, _ = await server.cps("ListCrewEndpoints", {}, bearer=token)

    assert status == 200, body
    assert body["remoteAccessAllowed"] is True and "nextToken" not in body
    theirs, own = body["crewEndpoints"]
    assert (theirs["endpointId"], theirs["crewType"], theirs["presence"]) == (
        shared.endpoint_id,
        "TEAM",
        "CONNECTED",
    )
    assert (own["endpointId"], own["crewType"], own["presence"]) == (
        mine.endpoint_id,
        "TEAM",
        "NEVER_CONNECTED",
    )
    assert own["relayConnectionStatus"] == "NOT_CONNECTED"
    # The Crew's own viewer client keeps every entry.
    listed = await viewer_cps.list_crew_endpoints(server.base + "/cps", token)
    assert {c.endpoint_id for c in listed} == {shared.endpoint_id, mine.endpoint_id}


async def test_the_list_pages_and_refuses_a_foreign_next_token(
    server: RelayServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lease_service, "LIST_PAGE_SIZE", 1)
    store = server.ctx.store
    me = add_member(store, "me")
    for n in range(3):
        running_crew(store, me, name=f"Crew {n}")
    _, token = store.create_api_token(me.id, "cli")

    _, page, _ = await server.cps("ListCrewEndpoints", {}, bearer=token)
    assert len(page["crewEndpoints"]) == 1 and page["nextToken"]
    listed = await viewer_cps.list_crew_endpoints(server.base + "/cps", token)
    assert len(listed) == 3
    status, body, _ = await server.cps(
        "ListCrewEndpoints", {"nextToken": "somebody-elses"}, bearer=token
    )
    assert status == 400 and body["__type"] == "ValidationException"


@pytest.mark.parametrize("token_type", ["API_KEY", "EXTERNAL_IDP"])
async def test_a_viewer_call_with_a_token_type_is_a_sign_in_failure(
    server: RelayServer, token_type: str
) -> None:
    store = server.ctx.store
    _, token = store.create_api_token(add_member(store, "me").id, "cli")
    status, _, _ = await server.cps("ListCrewEndpoints", {}, bearer=token, token_type=token_type)
    assert status == 401


async def test_a_disabled_member_is_refused_without_a_reason(server: RelayServer) -> None:
    store = server.ctx.store
    admin = add_member(store, "admin")
    store.set_member_role(admin.id, "admin")
    me = add_member(store, "me")
    _, token = store.create_api_token(me.id, "cli")
    store.set_member_status(me.id, "disabled")

    status, body, _ = await server.cps("ListCrewEndpoints", {}, bearer=token)

    assert status == 403 and body["__type"] == "AccessDeniedException" and "reason" not in body


async def test_an_access_token_is_minted_for_an_openable_connected_crew(
    server: RelayServer, clock: Clock
) -> None:
    store = server.ctx.store
    me = add_member(store, "me")
    crew = running_crew(store, add_member(store, "owner"))
    store.add_share(crew.id, "member", me.id, crew.owner_id)
    _connect(server, crew)
    _, token = store.create_api_token(me.id, "cli")

    status, body, _ = await server.cps(
        "CreateCrewAccessToken", {"endpointId": crew.endpoint_id}, bearer=token
    )

    assert status == 200, body
    assert set(body) == set(fixture("backend/create-crew-access-token.response")["fields"])
    assert body["expiresAt"] == int(clock.now) + 300
    assert 225 <= body["renewInSeconds"] <= 240
    # What the Crew checks it with: its own verifier, against this server's key set.
    key_set = json.dumps(server.ctx.signer.key_set()).encode()

    async def fetch(url: str) -> bytes:
        assert url == "https://crews.example.com/.well-known/jwks.json"
        return key_set

    verifier = crew_access_token.AccessTokenVerifier(fetch=fetch, clock=clock)
    scope = crew_access_token.AccessScope(
        issuer=server.ctx.signer.issuer,
        region=server.ctx.signer.region,
        endpoint_id=crew.endpoint_id,
        crew_kind="team",
    )
    assert await verifier.verify(body["accessToken"], scope=scope, user=relay_user(me)) == (
        relay_user(me)
    )
    minted = await viewer_cps.create_crew_access_token(
        server.base + "/cps", token, crew.endpoint_id
    )
    assert minted.access_token and minted.expires_at == int(clock.now) + 300


async def test_an_access_token_is_refused_by_the_fixture_reasons(server: RelayServer) -> None:
    store = server.ctx.store
    me = add_member(store, "me")
    owner = add_member(store, "owner")
    not_shared = running_crew(store, owner)
    offline = running_crew(store, me)
    stopped = running_crew(store, me)
    store.update_crew(stopped.id, desired="stopped")
    _connect(server, not_shared, stopped)
    _, token = store.create_api_token(me.id, "cli")
    expected = {
        r["exception"]: r["httpStatus"]
        for r in fixture("backend/create-crew-access-token.refusals")["refusals"]
        if r["exception"]
    }

    for endpoint, kind in [
        (not_shared.endpoint_id, "AccessDeniedException"),
        (stopped.endpoint_id, "AccessDeniedException"),
        ("b" * 26, "AccessDeniedException"),
        (offline.endpoint_id, "CrewOfflineException"),
        ("Short", "ValidationException"),
    ]:
        status, body, _ = await server.cps(
            "CreateCrewAccessToken", {"endpointId": endpoint}, bearer=token
        )
        assert (status, body["__type"]) == (expected[kind], kind), endpoint
        if kind == "AccessDeniedException":
            assert body["reason"] == "CREW_ACCESS_NOT_GRANTED"


async def test_access_token_mints_are_rate_limited_per_member(
    server: RelayServer, clock: Clock
) -> None:
    store = server.ctx.store
    me = add_member(store, "me")
    crew = running_crew(store, me)
    _connect(server, crew)
    _, token = store.create_api_token(me.id, "cli")
    body = {"endpointId": crew.endpoint_id}
    for _ in range(MINT_LIMIT):
        status, _, _ = await server.cps("CreateCrewAccessToken", body, bearer=token)
        assert status == 200

    status, refusal, headers = await server.cps("CreateCrewAccessToken", body, bearer=token)
    assert (status, refusal["__type"]) == (429, "ThrottlingException")
    assert 1 <= int(headers["Retry-After"]) <= 60

    clock.now += 60
    status, _, _ = await server.cps("CreateCrewAccessToken", body, bearer=token)
    assert status == 200


async def test_no_credential_reaches_the_audit_log(server: RelayServer) -> None:
    store = server.ctx.store
    crew = running_crew(store, add_member(store, "owner"))
    key = store.rotate_crew_key(crew.id)
    _, body, _ = await server.cps("RenewCrewLease", _renew_body(), bearer=key, token_type="API_KEY")

    rows = json.dumps([e.to_public() for e in store.audit_entries()])
    assert key not in rows and body["hostToken"] not in rows
