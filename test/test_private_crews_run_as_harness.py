"""A service account carrying an agent harness's own model credential.

Claude Code reaches a team Crew only through an Anthropic API key a service
account carries: the launch delivers it in the secret half on a Crew that runs on
that account, never on a Crew that runs on its owner, and a profile cannot set it
for every Crew on it. The Crew's gateway then offers Claude Code with no sign-in
(``hosted_sign_in``). Time is the store's injected clock; nothing here waits on time.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from private_crews_helpers import Browser, Clock, add_member, make_ctx, raw_config, running

from kiro_crew import hosted_sign_in
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE
from kiro_crew.agent_sdk.host_auth import ANTHROPIC_API_KEY_ENV, KIRO_API_KEY_ENV
from kiro_crew.private_crews import run_as as rules
from kiro_crew.private_crews.config import IDENTITY_ENV_NAMES, ConfigError, parse_config
from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_crews.sandboxes import base
from kiro_crew.private_crews.sandboxes.base import LaunchSpec, SandboxReport
from kiro_crew.private_crews.sandboxes.orchestrator import SandboxOrchestrator
from kiro_crew.private_crews.secret_box import SecretBox
from kiro_crew.private_crews.settings import Settings, SettingsError
from kiro_crew.private_crews.store import Store

ADMIN = "boss@corp.example"
ANTHROPIC_KEY = "service-anthropic-key-value-7777"
KIRO_KEY = "service-kiro-key-value-0001"
OWNER_KEY = "owner-kiro-key-value-abcd"

CLAUDE_BOT = {
    "id": "claude-bot",
    "name": "Claude bot",
    "env": {ANTHROPIC_API_KEY_ENV: "env:PC_TEST_ANTHROPIC_KEY"},
}
BOTH_BOT = {
    "id": "both-bot",
    "name": "Both bot",
    "env": {
        KIRO_API_KEY_ENV: "env:PC_TEST_KIRO_KEY",
        ANTHROPIC_API_KEY_ENV: "env:PC_TEST_ANTHROPIC_KEY",
    },
}


@pytest.fixture(autouse=True)
def _keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PC_TEST_ANTHROPIC_KEY", ANTHROPIC_KEY)
    monkeypatch.setenv("PC_TEST_KIRO_KEY", KIRO_KEY)


def _section() -> dict[str, Any]:
    return {"service_accounts": [copy.deepcopy(CLAUDE_BOT), copy.deepcopy(BOTH_BOT)]}


# -- the config ---------------------------------------------------------------------------


def test_the_identity_names_are_the_harnesses_declared_credentials() -> None:
    assert KIRO_API_KEY_ENV in IDENTITY_ENV_NAMES
    assert ANTHROPIC_API_KEY_ENV in IDENTITY_ENV_NAMES


def test_a_service_account_may_carry_only_an_anthropic_key(tmp_path: Path) -> None:
    config = parse_config(raw_config(run_as=_section()), tmp_path)
    account = config.run_as.service("claude-bot")
    assert account is not None
    assert dict(account.env) == {ANTHROPIC_API_KEY_ENV: "env:PC_TEST_ANTHROPIC_KEY"}


def test_an_anthropic_key_must_be_a_reference(tmp_path: Path) -> None:
    section = {"service_accounts": [{**CLAUDE_BOT, "env": {ANTHROPIC_API_KEY_ENV: "sk-plain"}}]}
    with pytest.raises(ConfigError, match="reference"):
        parse_config(raw_config(run_as=section), tmp_path)


def test_a_profile_may_not_hand_every_crew_an_anthropic_key(tmp_path: Path) -> None:
    """A profile is shared by owner-run team Crews too, where it would be anyone's key."""
    raw = raw_config()
    raw["sandboxes"]["profiles"][0]["env"] = {ANTHROPIC_API_KEY_ENV: "env:PC_TEST_ANTHROPIC_KEY"}
    with pytest.raises(ConfigError, match="run_as.service_accounts"):
        parse_config(raw, tmp_path)


# -- the choices ---------------------------------------------------------------------------


def test_a_choice_names_the_harnesses_its_account_signs_in(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock(), run_as=_section())
    ada = add_member(ctx, "ada@corp.example")
    choices = rules.choices_for(ctx.config.run_as, ada)
    by_value = {c.value: c for c in choices}
    assert by_value["owner"].harnesses == ()
    assert by_value["service:claude-bot"].harnesses == ("claude",)
    assert by_value["service:both-bot"].harnesses == ("kiro", "kas", "claude")
    assert rules.harness_credentials() == [
        {"env": KIRO_API_KEY_ENV, "harnesses": ["kiro", "kas"]},
        {"env": ANTHROPIC_API_KEY_ENV, "harnesses": ["claude"]},
    ]


@pytest.mark.asyncio
async def test_the_run_as_api_lists_the_harness_credentials(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock(), run_as=_section())
    async with running(ctx) as client:
        browser = Browser(client)
        await browser.dev_login("ada@corp.example", "Ada")
        status, body, _ = await browser.get("/api/v1/run-as")
    assert status == 200
    choices = {c["value"]: c for c in body["choices"]}
    assert choices["service:claude-bot"]["harnesses"] == ["claude"]
    assert body["harness_credentials"][1] == {
        "env": ANTHROPIC_API_KEY_ENV,
        "harnesses": ["claude"],
    }
    assert ANTHROPIC_KEY not in str(body)


# -- the launch ----------------------------------------------------------------------------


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
    ctx = make_ctx(tmp_path, Clock(), run_as=_section())
    backend = RecordingBackend()
    return ctx, SandboxOrchestrator(ctx, {"kubernetes": backend}), backend


async def _launch(ctx: ServerContext, orch: SandboxOrchestrator, crew: Any) -> Any:
    await orch.start(crew, actor="test")
    await orch.reconcile_once()
    return ctx.store.crew(crew.id)


def _gateway_env(launch: LaunchSpec, secrets: dict[str, str]) -> dict[str, str]:
    """What the Crew's gateway sees: both halves of the launch, as ``join`` merges them."""
    return {**dict(launch.env), **secrets}


@pytest.mark.asyncio
async def test_a_service_account_team_crew_gets_the_anthropic_key_in_its_secrets(
    tmp_path: Path,
) -> None:
    ctx, orch, backend = _launching(tmp_path)
    ada = add_member(ctx, "ada@corp.example")
    crew = ctx.store.create_crew(
        name="t",
        owner_id=ada.id,
        profile_id="std",
        max_per_owner=5,
        run_as="service:claude-bot",
    )
    crew = await _launch(ctx, orch, crew)
    assert crew.state == "starting"
    [launch] = backend.launches
    assert backend.secrets[0][ANTHROPIC_API_KEY_ENV] == ANTHROPIC_KEY
    assert ANTHROPIC_API_KEY_ENV not in launch.env
    assert ANTHROPIC_KEY not in str(dict(launch.env)) and ANTHROPIC_KEY not in repr(launch)
    # The Crew's gateway then offers Claude Code on the delivered key, and the
    # Terminal for the owner to sign in another way.
    host = hosted_sign_in.hosting(_gateway_env(launch, backend.secrets[0]))
    assert host is not None and host.service_account
    row = hosted_sign_in.remote_sign_in(ACP_BACKEND_CLAUDE, host, terminal_on=True)
    assert row["supported"] and row["methods"] == ["server_key", "terminal"]


@pytest.mark.asyncio
async def test_an_owner_run_crew_gets_the_owners_kiro_key_and_no_anthropic_key(
    tmp_path: Path,
) -> None:
    ctx, orch, backend = _launching(tmp_path)
    ada = add_member(ctx, "ada@corp.example")
    rules.store_member_key(ctx, ada, OWNER_KEY)
    crew = ctx.store.create_crew(
        name="t", owner_id=ada.id, profile_id="std", max_per_owner=5
    )
    assert crew.run_as == "owner"
    crew = await _launch(ctx, orch, crew)
    [launch] = backend.launches
    secrets = backend.secrets[0]
    # The server delivers only the owner's own Kiro key; Claude Code is signed in
    # by the owner inside the Crew.
    assert set(IDENTITY_ENV_NAMES) & set(secrets) == {KIRO_API_KEY_ENV}
    assert secrets[KIRO_API_KEY_ENV] == OWNER_KEY and ANTHROPIC_KEY not in str(secrets)
    assert not set(IDENTITY_ENV_NAMES) & set(launch.env)
    host = hosted_sign_in.hosting(_gateway_env(launch, secrets))
    assert host is not None
    row = hosted_sign_in.remote_sign_in(ACP_BACKEND_CLAUDE, host, terminal_on=True)
    # The owner's limited login or a full /login in the owner's Terminal.
    assert row["methods"] == ["limited_token", "terminal"]
    off = hosted_sign_in.remote_sign_in(ACP_BACKEND_CLAUDE, host, terminal_on=False)
    assert off["methods"] == ["limited_token"]


@pytest.mark.asyncio
async def test_a_crew_on_its_owner_carries_only_the_owners_kiro_key(tmp_path: Path) -> None:
    ctx, orch, backend = _launching(tmp_path)
    ada = add_member(ctx, "ada@corp.example")
    rules.store_member_key(ctx, ada, OWNER_KEY)
    crew = ctx.store.create_crew(
        name="p", owner_id=ada.id, profile_id="std", max_per_owner=5
    )
    await _launch(ctx, orch, crew)
    secrets = backend.secrets[0]
    assert secrets[KIRO_API_KEY_ENV] == OWNER_KEY
    assert ANTHROPIC_API_KEY_ENV not in secrets


@pytest.mark.asyncio
async def test_a_crew_moved_off_the_account_loses_the_key_at_its_next_start(
    tmp_path: Path,
) -> None:
    ctx, orch, backend = _launching(tmp_path)
    ada = add_member(ctx, "ada@corp.example")
    crew = ctx.store.create_crew(
        name="t",
        owner_id=ada.id,
        profile_id="std",
        max_per_owner=5,
        run_as="service:both-bot",
    )
    crew = await _launch(ctx, orch, crew)
    assert backend.secrets[-1][ANTHROPIC_API_KEY_ENV] == ANTHROPIC_KEY
    assert backend.secrets[-1][KIRO_API_KEY_ENV] == KIRO_KEY
    crew = ctx.store.update_crew(crew.id, run_as="owner")
    await orch.restart(crew, actor=ada.id)
    await orch.reconcile_once()
    assert len(backend.secrets) == 2
    assert not set(IDENTITY_ENV_NAMES) & set(backend.secrets[-1])


# -- the settings section ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_portal_seals_a_typed_anthropic_key(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock())
    typed = "typed-anthropic-key-5432"
    section = {
        "service_accounts": [{**CLAUDE_BOT, "env": {ANTHROPIC_API_KEY_ENV: {"set": typed}}}],
    }
    async with running(ctx) as client:
        admin = Browser(client)
        await admin.dev_login(ADMIN)
        status, saved, _ = await admin.request(
            "PUT", "/api/v1/admin/settings/run_as", json_body={"settings": section}
        )
        assert status == 200, saved
        ref = saved["settings"]["service_accounts"][0]["env"][ANTHROPIC_API_KEY_ENV]
        assert ref == "vault:run_as.service_accounts.claude-bot.env.ANTHROPIC_API_KEY"
        assert typed not in str(saved)
        assert saved["secrets"][ref[6:]]["hint"] == "5432"
        assert saved["secrets"][ref[6:]]["updated_at"]
    ada = add_member(ctx, "ada@corp.example")
    crew = ctx.store.create_crew(
        name="t",
        owner_id=ada.id,
        profile_id="std",
        max_per_owner=5,
        run_as="service:claude-bot",
    )
    assert rules.identity_env(ctx, crew) == {ANTHROPIC_API_KEY_ENV: typed}


@pytest.mark.parametrize(
    "reference, code",
    [
        ("env:PC_TEST_ANTHROPIC_KEY", "secret_reference"),
        ("file:/etc/shadow", "secret_reference"),
        ("sk-ant-literal", "invalid_settings"),
    ],
)
def test_the_portal_refuses_an_anthropic_key_only_the_operator_may_name(
    tmp_path: Path, reference: str, code: str
) -> None:
    """The reference rules every portal secret keeps hold for this one too."""
    store = Store.open(tmp_path, clock=Clock())
    try:
        settings = Settings(
            parse_config(raw_config(), tmp_path), store, SecretBox.for_home(tmp_path)
        )
        section = {"service_accounts": [{**CLAUDE_BOT, "env": {ANTHROPIC_API_KEY_ENV: reference}}]}
        with pytest.raises(SettingsError) as refused:
            settings.save("run_as", section, "m-admin")
        assert refused.value.code == code
        assert store.saved_sections() == {} and store.vault_entries() == {}
    finally:
        store.close()
