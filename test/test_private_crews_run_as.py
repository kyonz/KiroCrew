"""Whose Kiro identity a Crew runs on: the ``run_as`` config, who may choose, the
member's own key, the migration that adds them, the API, and what a launch hands
over through the reconciler (runner delivery is in test_private_crews_runners).

Time is the store's injected clock; nothing here waits on time.
"""

from __future__ import annotations

import copy
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from private_crews_helpers import (
    Browser,
    Clock,
    FakeOrchestrator,
    add_member,
    make_ctx,
    raw_config,
    running,
)

from kiro_crew.private_crews import run_as as rules
from kiro_crew.private_crews import store as store_module
from kiro_crew.private_crews.config import ConfigError, parse_config
from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_crews.sandboxes import base
from kiro_crew.private_crews.sandboxes.base import LaunchSpec, SandboxError, SandboxReport
from kiro_crew.private_crews.sandboxes.orchestrator import MAX_FAILURES, SandboxOrchestrator
from kiro_crew.private_crews.secret_box import SecretBox
from kiro_crew.private_crews.store import Store

ADMIN = "boss@corp.example"
SERVICE_KEY = "service-kiro-key-value-0001"
OWNER_KEY = "owner-kiro-key-value-abcd"

BOT = {
    "id": "eng-bot",
    "name": "Engineering bot",
    "description": "For the platform team",
    "env": {"KIRO_API_KEY": "env:PC_TEST_BOT_KEY"},
    "kinds": ["team"],
}
GROUPED = {
    "id": "infra",
    "name": "Infra bot",
    "env": {"KIRO_API_KEY": "env:PC_TEST_BOT_KEY"},
    "groups": ["infra"],
}


@pytest.fixture(autouse=True)
def _bot_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PC_TEST_BOT_KEY", SERVICE_KEY)


def run_as_raw(**over: Any) -> dict[str, Any]:
    section: dict[str, Any] = {"service_accounts": [copy.deepcopy(BOT), copy.deepcopy(GROUPED)]}
    section.update(over)
    return section


def parse(tmp_path: Path, section: Any) -> Any:
    return parse_config(raw_config(run_as=section), tmp_path)


# -- the config ---------------------------------------------------------------------------


def test_without_the_section_every_crew_runs_on_its_owner(tmp_path: Path) -> None:
    config = parse_config(raw_config(), tmp_path)
    assert config.run_as.owner_kinds == ("personal", "team")
    assert config.run_as.default_for("team") == "owner"
    assert config.run_as.service_accounts == ()


def test_a_section_reads_its_accounts_and_defaults(tmp_path: Path) -> None:
    config = parse(tmp_path, run_as_raw(defaults={"team": "service:eng-bot"}))
    bot = config.run_as.service("eng-bot")
    assert bot is not None and bot.kinds == ("team",) and bot.name == "Engineering bot"
    assert config.run_as.service("infra").kinds == ("personal", "team")
    assert config.run_as.defaults == {"personal": "owner", "team": "service:eng-bot"}
    assert SERVICE_KEY not in repr(config)


@pytest.mark.parametrize(
    "section, message",
    [
        (run_as_raw(service_accounts=[{**BOT, "env": {"KIRO_API_KEY": "plain"}}]), "reference"),
        (run_as_raw(service_accounts=[{**BOT, "env": {}}]), "at least one variable"),
        (
            run_as_raw(service_accounts=[{**BOT, "env": {"KIROCREW_HOME": "env:X"}}]),
            "set by the server",
        ),
        (run_as_raw(service_accounts=[{**BOT, "kinds": ["robot"]}]), "kinds"),
        (run_as_raw(service_accounts=[{**BOT, "kinds": []}]), "at least one kind"),
        (run_as_raw(service_accounts=[BOT, BOT]), "unique"),
        (run_as_raw(defaults={"team": "service:nobody"}), "names no service account"),
        (run_as_raw(defaults={"personal": "service:eng-bot"}), "may not use"),
        (run_as_raw(defaults={"team": "service:infra"}), "limited to groups"),
        (run_as_raw(defaults={"team": "bot"}), "owner or service"),
        (run_as_raw(owner={"kinds": ["personal"]}), "defaults.team is required"),
        (
            run_as_raw(owner={"kinds": ["personal"]}, defaults={"team": "owner"}),
            "may not run on their owner",
        ),
        (run_as_raw(extra=1), "unknown keys"),
    ],
)
def test_the_reader_refuses_what_it_must_not_run_with(
    tmp_path: Path, section: Any, message: str
) -> None:
    with pytest.raises(ConfigError, match=message):
        parse(tmp_path, section)


def test_a_profile_may_no_longer_carry_the_identity(tmp_path: Path) -> None:
    raw = raw_config()
    raw["sandboxes"]["profiles"][0]["env"] = {"KIRO_API_KEY": "env:SOME_KEY"}
    with pytest.raises(ConfigError, match="run_as.service_accounts"):
        parse_config(raw, tmp_path)


# -- who may choose -----------------------------------------------------------------------


def test_owner_is_the_owners_own_choice_only(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock(), run_as=run_as_raw())
    owner = add_member(ctx, "ada@corp.example")
    admin = add_member(ctx, "boss@corp.example", admin=True)
    config = ctx.config.run_as
    assert rules.check_choice(config, owner, owner.id, "team", "owner") == "owner"
    with pytest.raises(rules.RunAsRefused) as refused:
        rules.check_choice(config, admin, owner.id, "team", "owner")
    assert refused.value.code == "run_as_owner_only" and refused.value.status == 403


def test_a_service_account_keeps_to_its_kinds_and_groups(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock(), run_as=run_as_raw())
    owner = add_member(ctx, "ada@corp.example")
    insider = add_member(ctx, "ian@corp.example", groups=("infra",))
    admin = add_member(ctx, "boss@corp.example", admin=True)
    config = ctx.config.run_as
    with pytest.raises(rules.RunAsRefused, match="not available for personal"):
        rules.check_choice(config, owner, owner.id, "personal", "service:eng-bot")
    assert rules.check_choice(config, owner, owner.id, "team", "service:eng-bot")
    with pytest.raises(rules.RunAsRefused, match="limited to groups"):
        rules.check_choice(config, owner, owner.id, "team", "service:infra")
    assert rules.check_choice(config, insider, insider.id, "team", "service:infra")
    # An admin is exempt from groups, also on someone else's Crew.
    assert rules.check_choice(config, admin, owner.id, "team", "service:infra")
    with pytest.raises(rules.RunAsRefused) as unknown:
        rules.check_choice(config, owner, owner.id, "team", "service:ghost")
    assert unknown.value.code == "unknown_service_account"


def test_owner_kinds_limit_the_owner_choice(tmp_path: Path) -> None:
    ctx = make_ctx(
        tmp_path,
        Clock(),
        run_as=run_as_raw(owner={"kinds": ["personal"]}, defaults={"team": "service:eng-bot"}),
    )
    owner = add_member(ctx, "ada@corp.example")
    with pytest.raises(rules.RunAsRefused, match="team Crews cannot run on their owner"):
        rules.check_choice(ctx.config.run_as, owner, owner.id, "team", "owner")
    names = [c.value for c in rules.choices_for(ctx.config.run_as, owner, "team")]
    assert names == ["service:eng-bot"]
    assert [c.value for c in rules.choices_for(ctx.config.run_as, owner, "personal")] == ["owner"]


# -- the schema ---------------------------------------------------------------------------


def test_a_version_two_database_gains_run_as_and_keeps_its_crews(tmp_path: Path) -> None:
    path = tmp_path / store_module.DB_FILE
    db = sqlite3.connect(str(path))
    db.executescript(store_module.MIGRATIONS[0] + store_module.MIGRATIONS[1])
    db.execute("INSERT INTO meta (key, value) VALUES ('schema', '2')")
    db.execute(
        "INSERT INTO members (id, provider, issuer, subject, created_at, last_seen_at)"
        " VALUES ('m-x', 'corp', 'i', 's', 1, 1)"
    )
    db.execute(
        "INSERT INTO crews (id, endpoint_id, name, kind, owner_id, profile_id, created_at,"
        " updated_at) VALUES ('c-aaaaaaaaaaaaaaaaaaaa', 'e', 'old', 'team', 'm-x', 'std', 1, 1)"
    )
    db.commit()
    db.close()
    store = Store.open(tmp_path)
    try:
        crew = store.crew("c-aaaaaaaaaaaaaaaaaaaa")
        assert crew is not None and crew.run_as == "owner"
        assert crew.to_public()["run_as"] == "owner"
        tables = {r["name"] for r in store._all("SELECT name FROM sqlite_master")}
        assert "member_credentials" in tables
        version = store._one("SELECT value FROM meta WHERE key = 'schema'")
        assert version["value"] == str(store_module.SCHEMA_VERSION) == "6"
    finally:
        store.close()


def test_the_credentials_step_is_its_own_third_step() -> None:
    assert "member_credentials" in store_module.MIGRATIONS[2]
    steps = store_module.MIGRATIONS[:2] + store_module.MIGRATIONS[3:]
    assert all("member_credentials" not in step for step in steps)


# -- the member's own key ---------------------------------------------------------------


def test_a_sealed_key_round_trips_and_is_bound_to_its_member(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock())
    ada = add_member(ctx, "ada@corp.example")
    bob = add_member(ctx, "bob@corp.example")
    view = rules.store_member_key(ctx, ada, OWNER_KEY)
    assert view == {"set": True, "hint": "abcd", "updated_at": ctx.clock()}
    stored = ctx.store.member_credential(ada.id, rules.KIRO_API_KEY_KIND)
    assert OWNER_KEY not in stored.sealed and OWNER_KEY not in repr(stored)
    box = rules.box_of(ctx)
    assert box.open(stored.sealed, rules.member_key_context(ada.id)) == OWNER_KEY
    # A copy moved onto another member's row does not open.
    ctx.store.set_member_credential(bob.id, rules.KIRO_API_KEY_KIND, stored.sealed, "")
    crew = ctx.store.create_crew(
        name="b", kind="personal", owner_id=bob.id, profile_id="std", max_per_owner=5
    )
    with pytest.raises(SandboxError, match="does not open"):
        rules.identity_env(ctx, crew)


@pytest.mark.asyncio
async def test_the_key_api_is_write_only_and_audited(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        browser = Browser(client)
        await browser.dev_login("ada@corp.example")
        status, body, _ = await browser.get("/api/v1/me/kiro-key")
        assert (status, body["set"]) == (200, False)
        status, body, _ = await browser.request(
            "PUT", "/api/v1/me/kiro-key", json_body={"key": f"  {OWNER_KEY}  "}
        )
        assert status == 200 and body["set"] is True and body["hint"] == "abcd"
        status, body, _ = await browser.get("/api/v1/me/kiro-key")
        assert OWNER_KEY not in str(body)
        status, body, _ = await browser.get("/api/v1/run-as")
        assert body["kiro_key"]["set"] is True and OWNER_KEY not in str(body)
        status, body, _ = await browser.request(
            "PUT", "/api/v1/me/kiro-key", json_body={"key": "short"}
        )
        assert status == 400
        status, _, _ = await browser.request("DELETE", "/api/v1/me/kiro-key")
        assert status == 204
        status, body, _ = await browser.get("/api/v1/me/kiro-key")
        assert body["set"] is False
    actions = [e.action for e in ctx.store.audit_entries(limit=50)]
    assert "member.kiro_key_set" in actions and "member.kiro_key_removed" in actions
    assert all(OWNER_KEY not in str(e.detail) for e in ctx.store.audit_entries(limit=50))
    ctx.store._db.execute("PRAGMA wal_checkpoint(FULL)")
    raw = b"".join(p.read_bytes() for p in tmp_path.glob("state.db*"))
    assert OWNER_KEY.encode() not in raw


@pytest.mark.asyncio
async def test_an_api_token_cannot_set_the_key(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        browser = Browser(client)
        await browser.dev_login("ada@corp.example")
        status, made, _ = await browser.post("/api/v1/tokens", {"name": "cli"})
        assert status == 201
        program = Browser(client, origin="")
        program.token = made["secret"]
        status, body, _ = await program.request(
            "PUT", "/api/v1/me/kiro-key", json_body={"key": OWNER_KEY}
        )
        assert (status, body["code"]) == (403, "session_required")
        status, body, _ = await program.get("/api/v1/me/kiro-key")
        assert status == 200 and body["set"] is False


# -- the API ------------------------------------------------------------------------------


def _ctx_with_accounts(tmp_path: Path, **over: Any) -> ServerContext:
    ctx = make_ctx(tmp_path, Clock(), run_as=run_as_raw(**over))
    ctx.orchestrator = FakeOrchestrator(ctx)
    return ctx


@pytest.mark.asyncio
async def test_choices_list_what_the_caller_may_pick_per_kind(tmp_path: Path) -> None:
    ctx = _ctx_with_accounts(tmp_path, defaults={"team": "service:eng-bot"})
    async with running(ctx) as client:
        browser = Browser(client)
        await browser.dev_login("ada@corp.example", "Ada")
        status, body, _ = await browser.get("/api/v1/run-as")
    assert status == 200
    team = body["kinds"]["team"]
    assert team["default"] == "service:eng-bot"
    assert [c["value"] for c in team["choices"]] == ["owner", "service:eng-bot"]
    assert team["choices"][0] == {
        "value": "owner",
        "mode": "owner",
        "name": "Ada",
        "description": "",
    }
    assert team["choices"][1]["description"] == "For the platform team"
    assert [c["value"] for c in body["kinds"]["personal"]["choices"]] == ["owner"]
    assert body["kinds"]["personal"]["owner_key_delivered"] is True
    assert team["owner_key_delivered"] is False


@pytest.mark.asyncio
async def test_create_takes_the_default_and_the_view_names_it(tmp_path: Path) -> None:
    ctx = _ctx_with_accounts(tmp_path, defaults={"team": "service:eng-bot"})
    async with running(ctx) as client:
        browser = Browser(client)
        await browser.dev_login("ada@corp.example", "Ada")
        status, body, _ = await browser.post("/api/v1/crews", {"name": "T", "kind": "team"})
        assert status == 201
        crew = body["crew"]
        assert crew["run_as"] == "service:eng-bot" and crew["run_as_label"] == "Engineering bot"
        status, body, _ = await browser.post("/api/v1/crews", {"name": "P", "kind": "personal"})
        assert body["crew"]["run_as"] == "owner" and body["crew"]["run_as_label"] == "Ada"
        status, body, _ = await browser.post(
            "/api/v1/crews", {"name": "X", "kind": "personal", "run_as": "service:eng-bot"}
        )
        assert (status, body["code"]) == (400, "run_as_not_allowed")
        status, body, _ = await browser.post(
            "/api/v1/crews", {"name": "X", "kind": "team", "run_as": "service:infra"}
        )
        assert (status, body["code"]) == (403, "run_as_not_allowed")
        status, body, _ = await browser.post(
            "/api/v1/crews", {"name": "X", "kind": "team", "run_as": "nobody"}
        )
        assert status == 400
    create = [e for e in ctx.store.audit_entries(limit=50) if e.action == "crew.create"]
    assert {e.detail["run_as"] for e in create} == {"owner", "service:eng-bot"}


@pytest.mark.asyncio
async def test_the_owner_and_admins_change_it_and_only_the_owner_picks_owner(
    tmp_path: Path,
) -> None:
    ctx = _ctx_with_accounts(tmp_path)
    async with running(ctx) as client:
        owner = Browser(client)
        await owner.dev_login("ada@corp.example", "Ada")
        _, body, _ = await owner.post("/api/v1/crews", {"name": "T", "kind": "team"})
        crew_id = body["crew"]["id"]
        path = f"/api/v1/crews/{crew_id}"

        status, body, _ = await owner.request(
            "PATCH", path, json_body={"run_as": "service:eng-bot"}
        )
        assert status == 200 and body["crew"]["run_as"] == "service:eng-bot"
        assert body["restart_needed"] is False

        admin = Browser(client)
        await admin.dev_login(ADMIN)
        status, body, _ = await admin.request("PATCH", path, json_body={"run_as": "owner"})
        assert (status, body["code"]) == (403, "run_as_owner_only")
        status, body, _ = await admin.request("PATCH", path, json_body={"run_as": "service:infra"})
        assert status == 200 and body["crew"]["run_as_label"] == "Infra bot"

        stranger = Browser(client)
        await stranger.dev_login("eve@corp.example")
        status, _, _ = await stranger.request("PATCH", path, json_body={"run_as": "owner"})
        assert status == 404

        # Up and running: the answer says a restart applies it, and restart does.
        ctx.store.update_crew(crew_id, desired="running", state="running")
        status, body, _ = await owner.request("PATCH", path, json_body={"run_as": "owner"})
        assert status == 200 and body["restart_needed"] is True
        status, body, _ = await owner.request("PATCH", path, json_body={})
        assert status == 400
        status, body, _ = await owner.post(path + "/restart")
        assert status == 200 and body["crew"]["desired"] == "running"
    assert ("restart", crew_id, ctx.store.crew(crew_id).owner_id) in ctx.orchestrator.calls
    changes = [e.detail for e in ctx.store.audit_entries(limit=50) if e.action == "crew.run_as"]
    assert {"before": "service:infra", "after": "owner"} in changes
    assert len(changes) == 3


@pytest.mark.asyncio
async def test_the_openapi_document_describes_the_new_operations(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        status, doc, _ = await Browser(client).get("/api/v1/openapi.json")
    assert status == 200
    paths = doc["paths"]
    assert {"get", "put", "delete"} <= set(paths["/me/kiro-key"])
    assert paths["/me/kiro-key"]["put"]["security"] == [{"session": []}]
    assert "get" in paths["/run-as"]
    assert "post" in paths["/crews/{crew_id}/restart"]
    patch = paths["/crews/{crew_id}"]["patch"]["requestBody"]["content"]["application/json"]
    assert set(patch["schema"]["properties"]) == {"name", "run_as"}
    schemas = doc["components"]["schemas"]
    assert {"run_as", "run_as_label"} <= set(schemas["Crew"]["properties"])
    assert {"RunAsChoice", "KiroKey"} <= set(schemas)


# -- launching through the reconciler ------------------------------------------------------


class RecordingBackend:
    name = "kubernetes"

    def __init__(self) -> None:
        self.state = base.SANDBOX_MISSING
        self.launches: list[LaunchSpec] = []
        self.secrets: list[dict[str, str]] = []

    async def ensure_running(self, crew, profile, launch):  # type: ignore[no-untyped-def]
        self.launches.append(launch)
        self.secrets.append(await launch.secrets())
        self.state = base.SANDBOX_STARTING
        return SandboxReport(base.SANDBOX_STARTING)

    async def ensure_stopped(self, crew, profile):  # type: ignore[no-untyped-def]
        self.state = base.SANDBOX_STOPPED
        return SandboxReport(base.SANDBOX_STOPPED)

    async def destroy(self, crew, profile) -> None:  # type: ignore[no-untyped-def]
        self.state = base.SANDBOX_MISSING

    async def status(self, crew, profile):  # type: ignore[no-untyped-def]
        return SandboxReport(self.state)


def _launching(tmp_path: Path) -> tuple[ServerContext, SandboxOrchestrator, RecordingBackend]:
    ctx = make_ctx(tmp_path, Clock(), run_as=run_as_raw())
    backend = RecordingBackend()
    return ctx, SandboxOrchestrator(ctx, {"kubernetes": backend}), backend


async def _launch(ctx: ServerContext, orch: SandboxOrchestrator, crew: Any) -> Any:
    await orch.start(crew, actor="test")
    await orch.reconcile_once()
    return ctx.store.crew(crew.id)


@pytest.mark.asyncio
async def test_an_owner_crew_carries_the_owners_key_in_the_secrets_only(tmp_path: Path) -> None:
    ctx, orch, backend = _launching(tmp_path)
    ada = add_member(ctx, "ada@corp.example")
    rules.store_member_key(ctx, ada, OWNER_KEY)
    crew = ctx.store.create_crew(
        name="p", kind="personal", owner_id=ada.id, profile_id="std", max_per_owner=5
    )
    await _launch(ctx, orch, crew)
    [launch] = backend.launches
    assert launch.env[base.ENV_RUN_AS] == f"owner:{ada.id}"
    assert "KIRO_API_KEY" not in launch.env and OWNER_KEY not in str(dict(launch.env))
    assert backend.secrets[0]["KIRO_API_KEY"] == OWNER_KEY
    assert OWNER_KEY not in repr(launch)


@pytest.mark.asyncio
async def test_a_team_crew_on_its_owner_never_carries_the_owners_key(tmp_path: Path) -> None:
    """Every teammate's agent could read the key in a team Crew's environment."""
    ctx, orch, backend = _launching(tmp_path)
    ada = add_member(ctx, "ada@corp.example")
    rules.store_member_key(ctx, ada, OWNER_KEY)
    crew = ctx.store.create_crew(
        name="t", kind="team", owner_id=ada.id, profile_id="std", max_per_owner=5
    )
    assert crew.run_as == "owner"
    crew = await _launch(ctx, orch, crew)
    assert crew.state == "starting"
    [launch] = backend.launches
    assert launch.env[base.ENV_RUN_AS] == f"owner:{ada.id}"
    assert "KIRO_API_KEY" not in backend.secrets[0]
    assert OWNER_KEY not in str(backend.secrets) and OWNER_KEY not in repr(launch)
    assert rules.identity_env(ctx, crew) == {}
    assert rules.launch_problem(ctx, crew) == ""


@pytest.mark.asyncio
async def test_an_owner_crew_without_a_key_starts_for_an_interactive_sign_in(
    tmp_path: Path,
) -> None:
    ctx, orch, backend = _launching(tmp_path)
    ada = add_member(ctx, "ada@corp.example")
    crew = ctx.store.create_crew(
        name="p", kind="personal", owner_id=ada.id, profile_id="std", max_per_owner=5
    )
    crew = await _launch(ctx, orch, crew)
    assert crew.state == "starting"
    assert "KIRO_API_KEY" not in backend.secrets[0]


@pytest.mark.asyncio
async def test_a_service_crew_carries_the_accounts_env_over_the_profiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, orch, backend = _launching(tmp_path)
    ada = add_member(ctx, "ada@corp.example")
    rules.store_member_key(ctx, ada, OWNER_KEY)
    crew = ctx.store.create_crew(
        name="t",
        kind="team",
        owner_id=ada.id,
        profile_id="std",
        max_per_owner=5,
        run_as="service:eng-bot",
    )
    await _launch(ctx, orch, crew)
    [launch] = backend.launches
    assert launch.env[base.ENV_RUN_AS] == "service:eng-bot"
    # The owner is named whoever the Crew runs on: only they sign its harness in.
    assert launch.env[base.ENV_OWNER] == ada.id
    assert backend.secrets[0]["KIRO_API_KEY"] == SERVICE_KEY
    assert OWNER_KEY not in backend.secrets[0].values()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case, detail",
    [
        ("disabled", "owner's account, which is disabled"),
        ("gone", "'eng-bot' no longer exists"),
        ("kind", "no longer allows team Crews"),
        ("sealed", "does not open"),
    ],
)
async def test_an_identity_that_cannot_be_used_fails_the_crew_at_once(
    tmp_path: Path, case: str, detail: str
) -> None:
    ctx, orch, backend = _launching(tmp_path)
    ada = add_member(ctx, "ada@corp.example")
    run_as = "owner"
    if case == "disabled":
        add_member(ctx, ADMIN, admin=True)
        ctx.store.set_member_status(ada.id, "disabled")
    elif case in ("gone", "kind"):
        run_as = "service:eng-bot"
        accounts = [] if case == "gone" else [{**BOT, "kinds": ["personal"]}]
        ctx.apply_config(parse(tmp_path, {"service_accounts": accounts}))
    else:
        rules.store_member_key(ctx, ada, OWNER_KEY)
        other = SecretBox(bytes(32))
        ctx.store.set_member_credential(
            ada.id,
            rules.KIRO_API_KEY_KIND,
            other.seal(OWNER_KEY, rules.member_key_context(ada.id)),
            "",
        )
    # The owner's stored key reaches only a personal Crew, so a key that does not
    # open fails one of those.
    kind = "personal" if case == "sealed" else "team"
    crew = ctx.store.create_crew(
        name="t", kind=kind, owner_id=ada.id, profile_id="std", max_per_owner=5, run_as=run_as
    )
    crew = await _launch(ctx, orch, crew)
    assert crew.state == "failed" and detail in crew.state_detail
    assert crew.failures == MAX_FAILURES
    assert backend.launches == []
    assert ctx.store._one("SELECT 1 FROM crew_keys WHERE crew_id = ?", (crew.id,)) is None
    # Nothing retries a Crew no pass can help until someone starts it again.
    await orch.reconcile_once()
    assert backend.launches == []


@pytest.mark.asyncio
async def test_a_restart_stops_the_sandbox_and_launches_with_the_new_choice(
    tmp_path: Path,
) -> None:
    ctx, orch, backend = _launching(tmp_path)
    ada = add_member(ctx, "ada@corp.example")
    crew = ctx.store.create_crew(
        name="t", kind="team", owner_id=ada.id, profile_id="std", max_per_owner=5
    )
    crew = await _launch(ctx, orch, crew)
    assert backend.launches[-1].env[base.ENV_RUN_AS] == f"owner:{ada.id}"
    crew = ctx.store.update_crew(crew.id, run_as="service:eng-bot")
    crew = await orch.restart(crew, actor=ada.id)
    assert crew.desired == "running" and crew.state == "stopped"
    await orch.reconcile_once()
    assert len(backend.launches) == 2
    assert backend.launches[-1].env[base.ENV_RUN_AS] == "service:eng-bot"
    assert backend.secrets[-1]["KIRO_API_KEY"] == SERVICE_KEY


# -- the settings section ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_settings_section_seals_a_service_accounts_key(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock())
    typed = "typed-service-key-9876"
    section = {
        "service_accounts": [{**BOT, "env": {"KIRO_API_KEY": {"set": typed}}}],
        "defaults": {"team": "service:eng-bot"},
    }
    async with running(ctx) as client:
        admin = Browser(client)
        await admin.dev_login(ADMIN)
        status, saved, _ = await admin.request(
            "PUT", "/api/v1/admin/settings/run_as", json_body={"settings": section}
        )
        assert status == 200, saved
        ref = saved["settings"]["service_accounts"][0]["env"]["KIRO_API_KEY"]
        assert ref == "vault:run_as.service_accounts.eng-bot.env.KIRO_API_KEY"
        assert typed not in str(saved)
        assert saved["secrets"][ref[6:]]["hint"] == "9876"
        bad = {"service_accounts": [{**BOT, "env": {"KIRO_API_KEY": "literal"}}]}
        status, body, _ = await admin.request(
            "PUT", "/api/v1/admin/settings/run_as", json_body={"settings": bad}
        )
        assert (status, body["code"]) == (400, "invalid_settings")
    ada = add_member(ctx, "ada@corp.example")
    crew = ctx.store.create_crew(
        name="t",
        kind="team",
        owner_id=ada.id,
        profile_id="std",
        max_per_owner=5,
        run_as="service:eng-bot",
    )
    assert rules.identity_env(ctx, crew) == {"KIRO_API_KEY": typed}
