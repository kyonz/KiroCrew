"""Group shares and service-account groups are tied to the provider that sends the group.

Two identity providers can each send a group named ``eng``; a share or a
service account limited to one provider's ``eng`` must not admit the other's.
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
    FakeHub,
    FakeOrchestrator,
    make_ctx,
    raw_config,
    running,
)

from kiro_crew.private_crews import ids
from kiro_crew.private_crews import run_as as rules
from kiro_crew.private_crews import store as store_module
from kiro_crew.private_crews.config import ConfigError, parse_config
from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_crews.store import Member, Store

PARTNER = {"id": "partner", "name": "Partner", "issuer": "https://partner.test", "client_id": "x"}


def _two_providers() -> dict[str, Any]:
    auth = copy.deepcopy(raw_config()["auth"])
    auth["providers"].append(dict(PARTNER))
    return auth


def _member(store: Store, provider: str, subject: str, groups: tuple[str, ...]) -> Member:
    return store.upsert_member(
        provider=provider,
        issuer=f"https://{provider}.test",
        subject=subject,
        email=f"{subject}@{provider}.example",
        email_verified=True,
        name=subject.title(),
        groups=groups,
        make_admin=False,
    )


def test_a_group_share_admits_only_its_providers_group(tmp_path: Path) -> None:
    store = Store.open(tmp_path, clock=Clock())
    try:
        owner = _member(store, "corp", "owner", ())
        mate = _member(store, "corp", "mate", ("eng",))
        outsider = _member(store, "partner", "outsider", ("eng",))
        crew = store.create_crew(
            name="Team", kind="team", owner_id=owner.id, profile_id="std", max_per_owner=5
        )
        store.add_share(crew.id, "group", "corp:eng", owner.id)
        assert store.can_open(mate, crew)
        assert not store.can_open(outsider, crew)
        assert store.crews_visible_to(outsider) == []
        assert store.groups() == ["corp:eng", "partner:eng"]
    finally:
        store.close()


def test_a_service_account_group_names_its_provider(tmp_path: Path) -> None:
    account = {
        "id": "eng-bot",
        "env": {"KIRO_API_KEY": "env:PC_TEST_BOT_KEY"},
        "kinds": ["team"],
        "groups": ["eng"],
    }
    # With one provider a bare name is that provider's group.
    one = parse_config(raw_config(run_as={"service_accounts": [account]}), tmp_path)
    assert one.run_as.service_accounts[0].groups == ("corp:eng",)
    # With two, a bare name is refused: it could mean either provider's group.
    with pytest.raises(ConfigError, match="<provider>:<group>"):
        parse_config(
            raw_config(auth=_two_providers(), run_as={"service_accounts": [account]}), tmp_path
        )
    account["groups"] = ["corp:eng"]
    two = parse_config(
        raw_config(auth=_two_providers(), run_as={"service_accounts": [account]}), tmp_path
    )
    store = Store.open(tmp_path, clock=Clock())
    try:
        mate = _member(store, "corp", "mate", ("eng",))
        outsider = _member(store, "partner", "outsider", ("eng",))
        names = [c.value for c in rules.choices_for(two.run_as, mate, "team")]
        assert "service:eng-bot" in names
        names = [c.value for c in rules.choices_for(two.run_as, outsider, "team")]
        assert "service:eng-bot" not in names
    finally:
        store.close()


@pytest.mark.asyncio
async def test_with_two_providers_a_share_must_name_the_groups_provider(tmp_path: Path) -> None:
    ctx: ServerContext = make_ctx(tmp_path, Clock(), auth=_two_providers())
    ctx.orchestrator = FakeOrchestrator(ctx)
    async with running(ctx) as client:
        ctx.hub = FakeHub()
        ada = Browser(client)
        await ada.dev_login("ada@corp.example")
        status, created, _ = await ada.post("/api/v1/crews", {"name": "Team", "kind": "team"})
        assert status == 201, created
        base = f"/api/v1/crews/{created['crew']['id']}/shares"
        status, body, _ = await ada.post(base, {"group": "eng"})
        assert status == 400 and body["error"]["code"] == "group_needs_provider"
        status, body, _ = await ada.post(base, {"group": "partner:eng"})
        assert status == 201 and body["share"]["grantee"] == "partner:eng"
