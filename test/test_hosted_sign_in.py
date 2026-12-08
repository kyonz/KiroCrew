"""Signing a hosted Crew's agent harness in from a browser on another machine.

A Crew a Private Shared Crews server hosts is reached only through the relay, so:

* each harness is supported there only through a sign-in that finishes remotely,
  and which of its declared ways this Crew offers follows from how it is hosted
  (``hosted_sign_in.remote_sign_in``);
* the Kiro sign-in card always runs the device flow for a relayed browser and never
  the loopback one;
* only the Crew's owner signs in (the relay ingress binds the launch's owner as
  owner on the launching server's connection), and nobody signs in to Kiro on a
  Crew that runs on the server's service account;
* a harness key typed into its card reaches the vault through the relay;
* picking a harness the Crew cannot sign in is refused, with a code.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import hosted_sign_in
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_ANTIGRAVITY,
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_MIMOCODE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
    ACP_BACKEND_STRANDS,
    ACP_BACKENDS_KNOWN,
)
from kiro_crew.agent_sdk.host_auth import (
    ANTHROPIC_API_KEY_ENV,
    KIRO_API_KEY_ENV,
    REMOTE_SIGN_IN_METHODS,
    AgentAuthDeclaration,
    declaration_for,
)
from kiro_crew.dashboard.kiro_relay.caller import RELAY_CALLER_KEY, RelayCaller, RelayCallerKind

OWNER = "m-" + "a" * 26
TEAMMATE = "m-" + "b" * 26
SERVER = "https://crews.example.com"

#: Harnesses whose only remote sign-in is the Terminal.
TERMINAL_HARNESSES = (
    ACP_BACKEND_CODEX,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_MIMOCODE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
)


def _env(run_as: str = f"owner:{OWNER}", key: bool = False, anthropic: bool = False) -> dict:
    env = {
        hosted_sign_in.ENV_SERVER_URL: SERVER,
        hosted_sign_in.ENV_RUN_AS: run_as,
        hosted_sign_in.ENV_OWNER: OWNER,
    }
    if key:
        env[KIRO_API_KEY_ENV] = "test-key-not-real"
    if anthropic:
        env[ANTHROPIC_API_KEY_ENV] = "test-anthropic-key-not-real"
    return env


def _host(**kw: Any) -> hosted_sign_in.Hosting:
    host = hosted_sign_in.hosting(_env(**kw))
    assert host is not None
    return host


def _hosted_env(monkeypatch: pytest.MonkeyPatch, **kw: Any) -> None:
    for name, value in _env(**kw).items():
        monkeypatch.setenv(name, value)


# -- the matrix ---------------------------------------------------------------------


def test_a_gateway_without_the_launch_contract_is_not_hosted() -> None:
    assert hosted_sign_in.hosting({}) is None
    assert hosted_sign_in.selection_refusal(ACP_BACKEND_ANTIGRAVITY, None, terminal_on=True) is None


def test_every_known_harness_declares_only_known_remote_methods() -> None:
    for backend in ACP_BACKENDS_KNOWN:
        assert set(declaration_for(backend).remote_sign_in) <= REMOTE_SIGN_IN_METHODS


def test_an_unknown_method_is_refused_at_declaration() -> None:
    with pytest.raises(ValueError, match="remote sign-in"):
        AgentAuthDeclaration(
            backend="x",
            credential_leaves=(),
            home_override_env_vars=(),
            adapter_own_leaves=(),
            sign_in_remedy="Sign in.",
            signed_out_message="Signed out.",
            host_logout_retires_children=False,
            entitlement_source="own_credential_file",
            remote_sign_in=("carrier_pigeon",),
        )


def test_kas_signs_in_with_the_device_code_on_an_owner_crew() -> None:
    row = hosted_sign_in.remote_sign_in(ACP_BACKEND_KAS, _host(), terminal_on=False)
    assert row == {
        "supported": True,
        "methods": ["kiro_device"],
        "reason": "",
        "server_credential": KIRO_API_KEY_ENV,
    }


def test_kas_on_a_service_account_needs_the_server_key() -> None:
    without = _host(run_as="service:eng-bot")
    assert hosted_sign_in.remote_sign_in(ACP_BACKEND_KAS, without, terminal_on=True) == {
        "supported": False,
        "methods": [],
        "reason": hosted_sign_in.REASON_SERVICE_ACCOUNT_LACKS_KEY,
        "server_credential": KIRO_API_KEY_ENV,
    }
    # Another harness's key signs no Kiro harness in.
    anthropic_only = _host(run_as="service:eng-bot", anthropic=True)
    assert not hosted_sign_in.remote_sign_in(ACP_BACKEND_KAS, anthropic_only, terminal_on=True)[
        "supported"
    ]
    with_key = _host(run_as="service:eng-bot", key=True)
    row = hosted_sign_in.remote_sign_in(ACP_BACKEND_KAS, with_key, terminal_on=True)
    assert row["supported"] and row["methods"] == ["server_key"]


def test_kiro_cli_runs_on_the_server_key_or_the_terminal() -> None:
    keyed = hosted_sign_in.remote_sign_in(ACP_BACKEND_KIRO, _host(key=True), terminal_on=False)
    assert keyed["methods"] == ["server_key"]
    terminal = hosted_sign_in.remote_sign_in(ACP_BACKEND_KIRO, _host(), terminal_on=True)
    assert terminal["methods"] == ["terminal"]
    # With neither, the owner is pointed at the Terminal they can turn on.
    off = hosted_sign_in.remote_sign_in(ACP_BACKEND_KIRO, _host(), terminal_on=False)
    assert off["reason"] == hosted_sign_in.REASON_NO_TERMINAL


@pytest.mark.parametrize("backend", (ACP_BACKEND_STRANDS, ACP_BACKEND_DEEPSEEK))
def test_a_harness_key_card_works_on_every_hosted_crew(backend: str) -> None:
    for host in (_host(), _host(key=True), _host(run_as="service:eng-bot")):
        row = hosted_sign_in.remote_sign_in(backend, host, terminal_on=False)
        assert row["methods"] == ["harness_key"]


@pytest.mark.parametrize("backend", TERMINAL_HARNESSES)
def test_a_terminal_sign_in_needs_the_terminal_on(backend: str) -> None:
    for host in (_host(), _host(run_as="service:eng-bot")):
        row = hosted_sign_in.remote_sign_in(backend, host, terminal_on=True)
        assert row["supported"] and row["methods"] == ["terminal"]
    off = hosted_sign_in.remote_sign_in(backend, _host(), terminal_on=False)
    assert off == {
        "supported": False,
        "methods": [],
        "reason": hosted_sign_in.REASON_NO_TERMINAL,
        "server_credential": "",
    }
    # A key some other harness reads signs this one in nowhere.
    keyed = _host(run_as="service:eng-bot", key=True, anthropic=True)
    assert not hosted_sign_in.remote_sign_in(backend, keyed, terminal_on=False)["supported"]


# -- Claude Code on each way a hosted Crew runs ---------------------------------------


def test_claude_code_on_an_owner_run_crew_takes_a_limited_login_or_the_terminal() -> None:
    # Shared or not: the owner's full login through the Terminal is offered too.
    on = hosted_sign_in.remote_sign_in(ACP_BACKEND_CLAUDE, _host(), terminal_on=True)
    assert on == {
        "supported": True,
        "methods": ["limited_token", "terminal"],
        "reason": "",
        "server_credential": ANTHROPIC_API_KEY_ENV,
    }
    off = hosted_sign_in.remote_sign_in(ACP_BACKEND_CLAUDE, _host(), terminal_on=False)
    assert off["supported"] and off["methods"] == ["limited_token"]
    assert hosted_sign_in.selection_refusal(ACP_BACKEND_CLAUDE, _host(), terminal_on=True) is None


def test_claude_code_on_a_service_account_crew_runs_on_its_anthropic_key() -> None:
    keyed = _host(run_as="service:eng-bot", anthropic=True)
    row = hosted_sign_in.remote_sign_in(ACP_BACKEND_CLAUDE, keyed, terminal_on=False)
    # The organization's key, never a token of one person's account.
    assert row["supported"] and row["methods"] == ["server_key"]
    assert hosted_sign_in.selection_refusal(ACP_BACKEND_CLAUDE, keyed, terminal_on=False) is None
    # A Kiro key alone is not Claude Code's.
    kiro_only = _host(run_as="service:eng-bot", key=True)
    row = hosted_sign_in.remote_sign_in(ACP_BACKEND_CLAUDE, kiro_only, terminal_on=False)
    assert row["reason"] == hosted_sign_in.REASON_SERVICE_ACCOUNT_LACKS_KEY


def test_claude_code_on_a_service_account_crew_also_offers_the_terminal() -> None:
    host = _host(run_as="service:eng-bot", anthropic=True)
    row = hosted_sign_in.remote_sign_in(ACP_BACKEND_CLAUDE, host, terminal_on=True)
    assert row["methods"] == ["server_key", "terminal"]


def test_only_declared_credentials_are_read_from_the_launch() -> None:
    env = _env(run_as="service:eng-bot", anthropic=True)
    env["OPENAI_API_KEY"] = "not-a-declared-credential"
    host = hosted_sign_in.hosting(env)
    assert host is not None and host.server_credentials == frozenset({ANTHROPIC_API_KEY_ENV})


def test_a_server_key_sign_in_needs_its_credential_variable_and_back() -> None:
    base: dict[str, Any] = dict(
        backend="x",
        credential_leaves=(),
        home_override_env_vars=(),
        adapter_own_leaves=(),
        sign_in_remedy="Sign in.",
        signed_out_message="Signed out.",
        host_logout_retires_children=False,
        entitlement_source="own_credential_file",
    )
    with pytest.raises(ValueError, match="server_credential_env"):
        AgentAuthDeclaration(**base, remote_sign_in=("server_key",))
    with pytest.raises(ValueError, match="server_credential_env"):
        AgentAuthDeclaration(**base, server_credential_env=("X_KEY",))
    with pytest.raises(ValueError, match="invalid server credential"):
        AgentAuthDeclaration(**base, remote_sign_in=("server_key",), server_credential_env=("1X",))


def test_antigravity_is_never_available_on_a_hosted_crew() -> None:
    for host in (_host(), _host(key=True)):
        row = hosted_sign_in.remote_sign_in(ACP_BACKEND_ANTIGRAVITY, host, terminal_on=True)
        assert row["reason"] == hosted_sign_in.REASON_LOCAL_BROWSER_ONLY
    refusal = hosted_sign_in.selection_refusal(ACP_BACKEND_ANTIGRAVITY, _host(), terminal_on=True)
    assert refusal is not None
    assert (refusal.status, refusal.code) == (409, hosted_sign_in.CODE_HARNESS_UNAVAILABLE)


def test_without_the_owner_variable_nobody_is_the_owner() -> None:
    env = _env()
    del env[hosted_sign_in.ENV_OWNER]
    host = hosted_sign_in.hosting(env)
    assert host is not None and host.owner_user_id == ""


def test_the_server_name_prefers_the_branded_product_name() -> None:
    assert hosted_sign_in.server_name(_host()) == "crews.example.com"
    assert hosted_sign_in.server_name(_host(), "Acme Crews") == "Acme Crews"


# -- who may sign in ----------------------------------------------------------------


class _Request(dict):
    """A request-shaped mapping: the claims, the app and a JSON body."""

    def __init__(self, caller: RelayCaller | None, *, user: str = "", body: Any = None) -> None:
        super().__init__(app="", user=user or "local-app", is_dashboard_user=True)
        if caller is not None:
            self[RELAY_CALLER_KEY] = caller
        state = MagicMock()
        state.owner_id = ""
        self.app = {"state": state}
        self.path = "/api/test"
        self._body = body

    async def json(self) -> Any:
        if self._body is None:
            raise ValueError("no body")
        return self._body


def _relayed(user_id: str, *, owner: bool = False, body: Any = None) -> _Request:
    """A request the relay delivered, with the claims token auth and the ingress publish."""
    from kiro_crew.shared_crew.contracts import (
        ACTOR_REQUEST_KEY,
        ActorContext,
        DisplaySnapshot,
        Principal,
        PrincipalKind,
        Provenance,
        Transport,
        principal_id_for,
    )
    from kiro_crew.shared_crew.identity import KIRO_ISSUER, PROVIDER_KIRO

    kind = RelayCallerKind.OWNER if owner else RelayCallerKind.TEAMMATE
    caller = RelayCaller(kiro_user_id=user_id, kind=kind)
    request = _Request(caller, user="local-app" if owner else f"relay:{user_id}", body=body)
    request[ACTOR_REQUEST_KEY] = ActorContext(
        principal=Principal(
            id=principal_id_for(PROVIDER_KIRO, KIRO_ISSUER, user_id),
            kind=PrincipalKind.HUMAN,
            provider=PROVIDER_KIRO,
            issuer=KIRO_ISSUER,
            subject=user_id,
            provenance=Provenance.KIRO_RELAY,
            display=DisplaySnapshot(name="Ana", login=""),
        ),
        request_id="req",
        transport=Transport.HTTP,
    )
    return request


def test_the_crew_owner_may_sign_in_and_a_teammate_may_not(monkeypatch) -> None:
    _hosted_env(monkeypatch)
    assert hosted_sign_in.sign_in_refusal(_relayed(OWNER, owner=True), kiro_identity=True) is None
    refusal = hosted_sign_in.sign_in_refusal(_relayed(TEAMMATE), kiro_identity=True)
    assert refusal is not None and (refusal.status, refusal.code) == (
        403,
        hosted_sign_in.CODE_OWNER_ONLY,
    )


def test_the_binding_not_the_id_decides_who_owns_the_crew(monkeypatch) -> None:
    # The owner's id bound as a teammate (a Kiro relay connection) signs nothing in:
    # only the ingress decides who the owner is.
    _hosted_env(monkeypatch)
    refusal = hosted_sign_in.sign_in_refusal(_relayed(OWNER), kiro_identity=True)
    assert refusal is not None and refusal.code == hosted_sign_in.CODE_OWNER_ONLY


def test_the_owner_is_bound_only_on_the_launching_servers_connection(monkeypatch) -> None:
    env = _env()
    assert hosted_sign_in.hosted_relay_owner(SERVER, env) == OWNER
    assert hosted_sign_in.hosted_relay_owner("HTTPS://Crews.Example.com/", env) == OWNER
    for issuer in ("", "https://relay.kiro.dev", "https://crews.example.com:8443", None):
        assert hosted_sign_in.hosted_relay_owner(issuer, env) == ""  # type: ignore[arg-type]
    assert hosted_sign_in.hosted_relay_owner(SERVER, {}) == ""
    no_owner = dict(env)
    no_owner[hosted_sign_in.ENV_OWNER] = "not a relay id"
    assert hosted_sign_in.hosted_relay_owner(SERVER, no_owner) == ""


def test_nobody_signs_in_to_kiro_on_a_service_account_crew(monkeypatch) -> None:
    _hosted_env(monkeypatch, run_as="service:eng-bot")
    refusal = hosted_sign_in.sign_in_refusal(_relayed(OWNER, owner=True), kiro_identity=True)
    assert refusal is not None and refusal.code == hosted_sign_in.CODE_SERVER_MANAGED
    # A harness key is not a Kiro identity: its owner still stores one.
    assert hosted_sign_in.sign_in_refusal(_relayed(OWNER, owner=True)) is None


def test_a_crew_that_is_not_hosted_leaves_the_decision_to_the_route(monkeypatch) -> None:
    monkeypatch.delenv(hosted_sign_in.ENV_SERVER_URL, raising=False)
    assert hosted_sign_in.sign_in_refusal(_relayed(TEAMMATE), kiro_identity=True) is None


# -- the Kiro sign-in card through the relay ---------------------------------------


class _StubService:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def status(self) -> dict:
        return {"authenticated": False, "transport": "loopback"}

    async def begin_device(self, provider, *, start_url="", region="", replaces="") -> dict:
        self.calls.append("device")
        return {"login_id": "lid", "user_code": "ABCD-EFGH", "verification_uri_complete": "u"}

    async def begin_loopback(self, provider, *, replaces="") -> dict:
        self.calls.append("loopback")
        return {"login_id": "lid", "url": "http://127.0.0.1:1/x"}

    async def logout(self, identity) -> None:
        self.calls.append("logout")


@pytest.fixture
def stub_kas(monkeypatch):
    from kiro_crew.auth.service import KasLoginService
    from kiro_crew.dashboard.handlers import kas_login

    service = _StubService()
    monkeypatch.setattr(kas_login, "_service", lambda request: service)
    monkeypatch.setattr(kas_login, "_company_sign_in", lambda: {"start_url": "", "region": ""})
    monkeypatch.setattr(kas_login, "_local_agent_off_start_urls", lambda: [])
    monkeypatch.setattr(kas_login, "_audit", _no_audit)
    assert KasLoginService  # the real class the stub stands in for
    return service


async def _no_audit(*args: Any, **kwargs: Any) -> None:
    return None


@pytest.mark.asyncio
async def test_a_relayed_browser_is_told_to_use_the_device_flow(monkeypatch, stub_kas) -> None:
    from kiro_crew.dashboard.handlers.kas_login import api_kas_login_status

    _hosted_env(monkeypatch)
    resp = await api_kas_login_status(_relayed(OWNER, owner=True))
    assert json.loads(resp.body)["transport"] == "device"
    local = await api_kas_login_status(_Request(None))
    assert json.loads(local.body)["transport"] == "loopback"


@pytest.mark.asyncio
async def test_a_relayed_loopback_begin_falls_back_to_the_device_flow(
    monkeypatch, stub_kas
) -> None:
    from kiro_crew.dashboard.handlers.kas_login import api_kas_login_begin_loopback

    _hosted_env(monkeypatch)
    resp = await api_kas_login_begin_loopback(
        _relayed(OWNER, owner=True, body={"provider": "github"})
    )
    assert resp.status == 409
    assert json.loads(resp.body)["code"] == "loopback_unavailable"
    assert stub_kas.calls == []


@pytest.mark.asyncio
async def test_the_owner_starts_a_device_sign_in_through_the_relay(monkeypatch, stub_kas) -> None:
    from kiro_crew.dashboard.handlers.kas_login import api_kas_login_begin_device

    _hosted_env(monkeypatch)
    resp = await api_kas_login_begin_device(
        _relayed(OWNER, owner=True, body={"provider": "builder_id"})
    )
    assert resp.status == 200
    assert json.loads(resp.body)["user_code"] == "ABCD-EFGH"
    assert stub_kas.calls == ["device"]


@pytest.mark.asyncio
async def test_a_teammate_cannot_sign_the_crew_in_or_out(monkeypatch, stub_kas) -> None:
    from kiro_crew.dashboard.handlers.kas_login import (
        api_kas_login_begin_device,
        api_kas_login_logout,
    )

    _hosted_env(monkeypatch)
    begin = await api_kas_login_begin_device(_relayed(TEAMMATE, body={"provider": "builder_id"}))
    out = await api_kas_login_logout(_relayed(TEAMMATE, body={"identity": "builder_id"}))
    for resp in (begin, out):
        assert resp.status == 403
        assert json.loads(resp.body)["code"] == hosted_sign_in.CODE_OWNER_ONLY
    assert stub_kas.calls == []


@pytest.mark.asyncio
async def test_a_service_account_crew_refuses_the_kiro_sign_in(monkeypatch, stub_kas) -> None:
    from kiro_crew.dashboard.handlers.kas_login import api_kas_login_begin_device

    _hosted_env(monkeypatch, run_as="service:eng-bot")
    resp = await api_kas_login_begin_device(_relayed(OWNER, body={"provider": "builder_id"}))
    assert resp.status == 409
    assert json.loads(resp.body)["code"] == hosted_sign_in.CODE_SERVER_MANAGED


# -- harness keys through the relay ---------------------------------------------------


@pytest.fixture
def vault_home(tmp_path, monkeypatch):
    from kiro_crew.dashboard.handlers import harness_keys

    monkeypatch.setattr(harness_keys, "config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(harness_keys, "_referenced_names", lambda: {"MY_OWN_KEY"})
    monkeypatch.setattr(harness_keys, "audit_request", _no_audit)
    return tmp_path


@pytest.mark.asyncio
async def test_the_crew_owner_stores_a_harness_key_through_the_relay(
    monkeypatch, vault_home
) -> None:
    from kiro_crew.dashboard.handlers.harness_keys import (
        api_harness_keys_list,
        api_harness_keys_set,
    )
    from kiro_crew.secrets import SecretVault

    _hosted_env(monkeypatch)
    body = {"name": "DEEPSEEK_HARNESS_API_KEY", "value": "sk-test-not-real"}
    resp = await api_harness_keys_set(_relayed(OWNER, owner=True, body=body))
    assert resp.status == 200
    assert "sk-test" not in resp.text
    vault = SecretVault(str(vault_home))
    vault.set_sync("MY_OWN_KEY", "x")
    vault.set_sync("SOMETHING_ELSE", "y")
    listed = await api_harness_keys_list(_relayed(OWNER, owner=True))
    assert json.loads(listed.body) == {"names": ["DEEPSEEK_HARNESS_API_KEY", "MY_OWN_KEY"]}


@pytest.mark.asyncio
async def test_a_teammate_cannot_store_a_harness_key(monkeypatch, vault_home) -> None:
    from kiro_crew.dashboard.handlers.harness_keys import api_harness_keys_set

    _hosted_env(monkeypatch)
    body = {"name": "STRANDS_OPENAI_API_KEY", "value": "sk-test-not-real"}
    resp = await api_harness_keys_set(_relayed(TEAMMATE, body=body))
    assert resp.status == 403
    assert json.loads(resp.body)["code"] == "harness_key_not_allowed"


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ("OPENAI_API_KEY", "STRANDS_lower", "private-crews-crew-key", ""))
async def test_only_a_harness_owned_name_is_stored(monkeypatch, vault_home, name) -> None:
    from kiro_crew.dashboard.handlers.harness_keys import api_harness_keys_set

    _hosted_env(monkeypatch)
    resp = await api_harness_keys_set(
        _relayed(OWNER, owner=True, body={"name": name, "value": "v"})
    )
    assert resp.status == 400
    assert json.loads(resp.body)["code"] == "invalid_harness_key_name"


# -- picking a harness ------------------------------------------------------------------


@web.middleware
async def _owner_identity(request, handler):
    request["user"] = "local-app"
    request["app"] = ""
    return await handler(request)


async def _pick(value: str) -> tuple[int, dict]:
    from kiro_crew.dashboard.handlers import api_kirocrew_config_patch

    app = web.Application(middlewares=[_owner_identity])
    state = MagicMock()
    state.owner_id = ""
    app["state"] = state
    app.router.add_patch("/api/config/kirocrew", api_kirocrew_config_patch)
    async with TestClient(TestServer(app)) as client:
        resp = await client.patch(
            "/api/config/kirocrew", json={"path": "agent.acp_backend", "value": value}
        )
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_a_hosted_crew_refuses_a_harness_nobody_can_sign_in(monkeypatch, tmp_path) -> None:
    _hosted_env(monkeypatch)
    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    with (
        patch("kiro_crew.config.loader.config_path", return_value=cfg),
        patch("kiro_crew.hosted_sign_in.terminal_on", return_value=True),
    ):
        status, body = await _pick("antigravity")
        assert (status, body["code"]) == (409, hosted_sign_in.CODE_HARNESS_UNAVAILABLE)
        assert json.loads(cfg.read_text(encoding="utf-8")) == {}
        status, _ = await _pick("deepseek")
        assert status != 409


# -- the panel's answer -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_backend_rows_say_which_harnesses_a_hosted_crew_can_sign_in(
    monkeypatch,
) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard.handlers import acp_backend_status as handler

    _hosted_env(monkeypatch)
    monkeypatch.setattr(hosted_sign_in, "terminal_on", lambda: True)
    monkeypatch.setattr(hosted_sign_in, "product_name", lambda: "Acme Crews")
    hosted = handler._hosted()
    assert hosted is not None

    def _state(backend: str) -> Any:
        return SimpleNamespace(
            backend=backend,
            policy_id=backend or "kiro",
            installed="installed",
            missing_components=(),
            install_command="",
            install_instructions="",
            found_version="",
            restart_required=False,
        )

    with patch.object(handler, "_sandbox_refusal", return_value=""):
        kas = handler._row(_state(ACP_BACKEND_KAS), {ACP_BACKEND_KAS}, hosted)
        codex = handler._row(_state(ACP_BACKEND_CODEX), {ACP_BACKEND_CODEX}, hosted)
        gravity = handler._row(_state(ACP_BACKEND_ANTIGRAVITY), {ACP_BACKEND_ANTIGRAVITY}, hosted)
        local = handler._row(_state(ACP_BACKEND_CODEX), {ACP_BACKEND_CODEX}, None)
    assert kas["remote_sign_in"]["supported"] is True
    assert codex["remote_sign_in"]["methods"] == ["terminal"]
    assert gravity["remote_sign_in"] == {
        "supported": False,
        "methods": [],
        "reason": hosted_sign_in.REASON_LOCAL_BROWSER_ONLY,
        "server_credential": "",
        "server_name": "Acme Crews",
    }
    assert "remote_sign_in" not in local

    monkeypatch.setattr(handler, "_is_dashboard_owner", lambda _request: True)
    monkeypatch.setattr(handler, "_snapshot", lambda: [])
    monkeypatch.setattr(handler, "_crewmate_harness", lambda: None)
    monkeypatch.setattr(handler, "_kiro_selection_runs_on_kas", lambda: False)
    monkeypatch.setattr(handler, "_kiro_cli_runs_on_kas", lambda: False)
    resp = await handler.api_acp_backend_status(_relayed(TEAMMATE))
    assert json.loads(resp.body)["hosted"] == {
        "server_name": "Acme Crews",
        "service_account": False,
        "may_sign_in": False,
    }
