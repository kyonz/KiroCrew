"""A hosted Crew owner's limited Claude Code login (``limited_token``).

The declaration names it, a hosted Crew offers it to its owner on personal and
team Crews but never on a service account's, the token is kept write-only in the
Crew's vault, handed to the harness at spawn, and a team Crew never starts the
harness on a stored full login. The mint command is driven on a pseudo-terminal;
here a fake command stands in for ``claude setup-token``.
"""

from __future__ import annotations

import json
import sys
import textwrap
from typing import Any

import pytest
from test_hosted_sign_in import OWNER, TEAMMATE, _host, _hosted_env, _relayed

from kiro_crew import hosted_limited_token, hosted_limited_token_flow, hosted_sign_in
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKENDS_KNOWN
from kiro_crew.agent_sdk.host_auth import (
    REMOTE_SIGN_IN_LIMITED_TOKEN,
    AgentAuthDeclaration,
    LimitedTokenSignIn,
    declaration_for,
)
from kiro_crew.dashboard.handlers import harness_limited_login as routes
from kiro_crew.secrets import SecretVault

#: Shaped like a token ``claude setup-token`` prints; not a credential.
FAKE_TOKEN = "sk-ant-oat01-" + "x" * 40 + "_fake-not-real"
SIGN_IN = declaration_for(ACP_BACKEND_CLAUDE).limited_token
assert SIGN_IN is not None


# -- the declaration ----------------------------------------------------------------


def test_claude_code_declares_its_limited_login() -> None:
    declaration = declaration_for(ACP_BACKEND_CLAUDE)
    assert REMOTE_SIGN_IN_LIMITED_TOKEN in declaration.remote_sign_in
    assert SIGN_IN.env == "CLAUDE_CODE_OAUTH_TOKEN"
    assert SIGN_IN.command == ("claude", "setup-token")
    # The variables that would outrank it are named, so the spawn never sets them.
    assert "ANTHROPIC_API_KEY" in SIGN_IN.outranked_by
    assert SIGN_IN.vault_name == "HARNESS_SIGN_IN_CLAUDE_CODE_OAUTH_TOKEN"


def test_only_claude_code_declares_a_limited_login_today() -> None:
    declaring = {b for b in ACP_BACKENDS_KNOWN if declaration_for(b).limited_token is not None}
    assert declaring == {ACP_BACKEND_CLAUDE}


def _declaration(**kw: Any) -> AgentAuthDeclaration:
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
    base.update(kw)
    return AgentAuthDeclaration(**base)


def test_a_limited_login_needs_its_declaration_and_back() -> None:
    with pytest.raises(ValueError, match="limited_token"):
        _declaration(remote_sign_in=(REMOTE_SIGN_IN_LIMITED_TOKEN,))
    with pytest.raises(ValueError, match="limited_token"):
        _declaration(limited_token=LimitedTokenSignIn("T", ("x", "mint"), "tok-"))
    with pytest.raises(ValueError, match="invalid"):
        _declaration(
            remote_sign_in=(REMOTE_SIGN_IN_LIMITED_TOKEN,),
            limited_token=LimitedTokenSignIn("not a name", ("x",), "tok-"),
        )


# -- who is offered it --------------------------------------------------------------


def test_the_owner_is_offered_it_on_personal_and_team_crews_but_not_a_service_account() -> None:
    assert hosted_limited_token.offered(ACP_BACKEND_CLAUDE, _host()) == SIGN_IN
    assert hosted_limited_token.offered(ACP_BACKEND_CLAUDE, _host(kind="personal")) == SIGN_IN
    service = _host(run_as="service:eng-bot", anthropic=True)
    assert hosted_limited_token.offered(ACP_BACKEND_CLAUDE, service) is None
    assert hosted_limited_token.offered(ACP_BACKEND_CLAUDE, None) is None


def test_a_token_is_told_from_another_credential() -> None:
    assert hosted_limited_token.well_formed(SIGN_IN, FAKE_TOKEN)
    for other in ("sk-ant-api03-abc", "", "sk-ant-oat01 with space", "sk-ant-oat01-\x1b[2J"):
        assert not hosted_limited_token.well_formed(SIGN_IN, other)


# -- the vault and the spawn ----------------------------------------------------------


@pytest.fixture
def vault(tmp_path, monkeypatch) -> SecretVault:
    store = SecretVault(str(tmp_path))
    monkeypatch.setattr(hosted_limited_token, "_vault", lambda: store)
    return store


def test_the_stored_token_reaches_the_harness_at_spawn(monkeypatch, vault) -> None:
    _hosted_env(monkeypatch)
    env: dict[str, str] = {"CLAUDE_CODE_OAUTH_TOKEN": "inherited"}
    hosted_limited_token.apply_spawn_env(ACP_BACKEND_CLAUDE, env)
    assert env == {"CLAUDE_CODE_OAUTH_TOKEN": "inherited"}
    hosted_limited_token.store(SIGN_IN, FAKE_TOKEN)
    hosted_limited_token.apply_spawn_env(ACP_BACKEND_CLAUDE, env)
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == FAKE_TOKEN
    # Nothing that outranks it in Claude Code's own precedence is set.
    assert not set(SIGN_IN.outranked_by) & set(env)


def test_no_token_is_handed_out_on_a_service_account_crew(monkeypatch, vault) -> None:
    hosted_limited_token.store(SIGN_IN, FAKE_TOKEN)
    _hosted_env(monkeypatch, run_as="service:eng-bot", anthropic=True)
    env: dict[str, str] = {}
    hosted_limited_token.apply_spawn_env(ACP_BACKEND_CLAUDE, env)
    assert env == {}


def test_a_team_crew_never_starts_claude_code_on_a_stored_full_login(monkeypatch, vault) -> None:
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    _hosted_env(monkeypatch)
    refusal = hosted_limited_token.spawn_refusal(ACP_BACKEND_CLAUDE, {})
    assert refusal == hosted_limited_token.TEAM_SPAWN_REFUSAL
    # A credential the Crew hands it lets it start: Claude Code puts each ahead of /login.
    assert (
        hosted_limited_token.spawn_refusal(ACP_BACKEND_CLAUDE, {"ANTHROPIC_API_KEY": "k"}) is None
    )
    hosted_limited_token.store(SIGN_IN, FAKE_TOKEN)
    assert hosted_limited_token.spawn_refusal(ACP_BACKEND_CLAUDE, {}) is None


def test_a_personal_crew_may_still_use_its_terminal_login(monkeypatch, vault) -> None:
    _hosted_env(monkeypatch, kind="personal")
    assert hosted_limited_token.spawn_refusal(ACP_BACKEND_CLAUDE, {}) is None


def test_a_service_account_team_crew_starts_on_its_key(monkeypatch, vault) -> None:
    _hosted_env(monkeypatch, run_as="service:eng-bot", anthropic=True)
    assert hosted_limited_token.spawn_refusal(ACP_BACKEND_CLAUDE, {}) is None


def test_a_crew_that_is_not_hosted_is_not_asked(monkeypatch, vault) -> None:
    monkeypatch.delenv(hosted_sign_in.ENV_SERVER_URL, raising=False)
    assert hosted_limited_token.spawn_refusal(ACP_BACKEND_CLAUDE, {}) is None


@pytest.mark.asyncio
async def test_the_claude_launch_refuses_an_unsigned_team_crew(monkeypatch, vault) -> None:
    from kiro_crew.acp.harness import claude
    from kiro_crew.acp.transport_errors import AcpError

    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    _hosted_env(monkeypatch)
    with pytest.raises(AcpError, match="limited login"):
        await claude._refuse_unsigned_team_crew(ACP_BACKEND_CLAUDE, {})


# -- reading the mint command's screen ------------------------------------------------


def test_the_authorization_address_is_read_from_the_hyperlink() -> None:
    url = "https://claude.ai/oauth/authorize?code=true&state=abc"
    screen = (
        b"\x1b[2GBrowser\x1b[10Gdidn't open?\r\n"
        + b"\x1b]8;id=1;"
        + url.encode()
        + b"\x07\x1b[38;5;246m"
        + url.encode()
        + b"\x1b[39m\x1b]8;;\x07\r\n"
    )
    assert hosted_limited_token_flow.find_authorize_url(screen) == url
    # Plain text works too, and a non-https address is never offered.
    assert hosted_limited_token_flow.find_authorize_url(b"open " + url.encode() + b"\r\n") == url
    assert hosted_limited_token_flow.find_authorize_url(b"http://evil.example/x") == ""


def test_the_token_and_a_refusal_are_read_from_the_screen() -> None:
    printed = b"\x1b[2GYour\x1b[7GOAuth\x1b[13Gtoken:\r\n\r\n" + FAKE_TOKEN.encode() + b"\r\n"
    assert hosted_limited_token_flow.find_token(printed, "sk-ant-oat") == FAKE_TOKEN
    refused = (
        b"\x1b[38;5;211m\xe2\x9c\x98\x1b[4GOAuth error: That code wasn't accepted."
        b"\x1b[39m\r\r\n\x1b[2GPress\x1b[8GEnter to retry"
    )
    assert hosted_limited_token_flow.find_failure(refused) == (
        "OAuth error: That code wasn't accepted."
    )
    assert hosted_limited_token_flow.find_token(refused, "sk-ant-oat") == ""


@pytest.mark.parametrize("code", ("", " x", "a\nb", "a\x1b[2J", "x" * 5000))
def test_a_code_a_terminal_would_act_on_is_refused(code: str) -> None:
    assert not hosted_limited_token_flow.valid_code(code)


# -- the routes, with a fake mint command ---------------------------------------------

_FAKE_COMMAND = textwrap.dedent("""
    import sys
    url = "https://claude.ai/oauth/authorize?state=fake"
    sys.stdout.write("\\x1b]8;id=1;" + url + "\\x07" + url + "\\x1b]8;;\\x07\\r\\n")
    sys.stdout.write("Paste code here if prompted\\r\\n")
    sys.stdout.flush()
    code = sys.stdin.readline().replace("\\x1b[200~", "").replace("\\x1b[201~", "").strip()
    if code == "good#state":
        sys.stdout.write("Your OAuth token (valid for 1 year):\\r\\n\\r\\n" + sys.argv[1] + "\\r\\n")
    else:
        sys.stdout.write("\\u2718 OAuth error: That code wasn't accepted.\\r\\n")
    sys.stdout.flush()
    """)


@pytest.fixture
def fake_command(tmp_path, monkeypatch) -> None:
    if not hosted_limited_token_flow.supported():
        pytest.skip("no pseudo-terminal on this platform")
    script = tmp_path / "fake_setup_token.py"
    script.write_text(_FAKE_COMMAND, encoding="utf-8")
    argv = [sys.executable, str(script), FAKE_TOKEN]
    monkeypatch.setattr(hosted_limited_token_flow, "resolve_command", lambda sign_in: argv)
    monkeypatch.setattr(routes, "audit_request", _no_audit)


async def _no_audit(*args: Any, **kwargs: Any) -> None:
    return None


def _request(user: str, *, owner: bool = False, body: Any = None, backend: str = "claude"):
    request = _relayed(user, owner=owner, body=body)
    request.app[routes.FLOWS_KEY] = _FLOWS
    request.match_info = {"backend": backend}
    return request


_FLOWS: routes.Flows = {}


@pytest.fixture(autouse=True)
def _fresh_flows():
    _FLOWS.clear()
    yield
    assert not _FLOWS, "a test left a mint command running"


async def _call(handler, request) -> tuple[int, dict]:
    resp = await handler(request)
    return resp.status, json.loads(resp.body)


@pytest.mark.asyncio
async def test_the_team_crew_owner_signs_in_through_the_card(
    monkeypatch, vault, fake_command
) -> None:
    _hosted_env(monkeypatch)
    status, body = await _call(routes.api_limited_login_start, _request(OWNER, body={}))
    assert (status, body["code"]) == (400, routes.CODE_TEAM_UNCONFIRMED)

    status, body = await _call(
        routes.api_limited_login_start, _request(OWNER, body={"confirm_team": True})
    )
    assert status == 200 and body["url"] == "https://claude.ai/oauth/authorize?state=fake"
    _, seen = await _call(routes.api_limited_login_status, _request(OWNER))
    assert seen["flow"] == {"state": "awaiting_code", "url": body["url"]}
    assert seen["team"] and seen["may_sign_in"] and not seen["stored"]

    status, body = await _call(
        routes.api_limited_login_code, _request(OWNER, body={"code": "good#state"})
    )
    assert (status, body) == (200, {"ok": True, "stored": True})
    assert vault.get(SIGN_IN.vault_name).reveal() == FAKE_TOKEN
    _, seen = await _call(routes.api_limited_login_status, _request(OWNER))
    assert seen["stored"] and "flow" not in seen and FAKE_TOKEN not in json.dumps(seen)


@pytest.mark.asyncio
async def test_a_refused_code_is_reported_in_its_own_words(
    monkeypatch, vault, fake_command
) -> None:
    _hosted_env(monkeypatch, kind="personal")
    owner = dict(owner=True)
    status, _ = await _call(routes.api_limited_login_start, _request(OWNER, body={}, **owner))
    assert status == 200
    status, body = await _call(
        routes.api_limited_login_code, _request(OWNER, body={"code": "bad#state"}, **owner)
    )
    assert status == 502 and body["error"] == "OAuth error: That code wasn't accepted."
    assert SIGN_IN.vault_name not in vault.list_names()


@pytest.mark.asyncio
async def test_a_teammate_reads_the_status_and_is_refused_the_rest(monkeypatch, vault) -> None:
    _hosted_env(monkeypatch)
    hosted_limited_token.store(SIGN_IN, FAKE_TOKEN)
    monkeypatch.setattr(routes, "audit_request", _no_audit)
    _, seen = await _call(routes.api_limited_login_status, _request(TEAMMATE))
    assert seen["stored"] and not seen["may_sign_in"] and "flow" not in seen
    for handler, body in (
        (routes.api_limited_login_start, {"confirm_team": True}),
        (routes.api_limited_login_code, {"code": "good#state"}),
        (routes.api_limited_login_token, {"token": FAKE_TOKEN, "confirm_team": True}),
        (routes.api_limited_login_sign_out, None),
    ):
        status, out = await _call(handler, _request(TEAMMATE, body=body))
        assert (status, out["code"]) == (403, hosted_sign_in.CODE_OWNER_ONLY)
    assert vault.get(SIGN_IN.vault_name).reveal() == FAKE_TOKEN


@pytest.mark.asyncio
async def test_a_service_account_crew_does_not_offer_it(monkeypatch, vault) -> None:
    _hosted_env(monkeypatch, run_as="service:eng-bot", anthropic=True)
    _, seen = await _call(routes.api_limited_login_status, _request(OWNER))
    assert seen == {"available": False}
    status, body = await _call(
        routes.api_limited_login_token,
        _request(OWNER, body={"token": FAKE_TOKEN, "confirm_team": True}),
    )
    assert (status, body["code"]) == (404, routes.CODE_UNAVAILABLE)


@pytest.mark.asyncio
async def test_a_pasted_token_is_kept_write_only_and_signed_out(monkeypatch, vault) -> None:
    _hosted_env(monkeypatch)
    monkeypatch.setattr(routes, "audit_request", _no_audit)
    status, body = await _call(
        routes.api_limited_login_token,
        _request(OWNER, body={"token": "sk-ant-api03-full-key", "confirm_team": True}),
    )
    assert (status, body["code"]) == (400, routes.CODE_INVALID_TOKEN)
    status, body = await _call(
        routes.api_limited_login_token, _request(OWNER, body={"token": FAKE_TOKEN})
    )
    assert (status, body["code"]) == (400, routes.CODE_TEAM_UNCONFIRMED)
    status, body = await _call(
        routes.api_limited_login_token,
        _request(OWNER, body={"token": f" {FAKE_TOKEN}\n", "confirm_team": True}),
    )
    assert (status, body) == (200, {"ok": True, "stored": True})
    assert FAKE_TOKEN not in json.dumps(body)
    status, body = await _call(routes.api_limited_login_sign_out, _request(OWNER))
    assert (status, body) == (200, {"ok": True, "stored": False})
    assert SIGN_IN.vault_name not in vault.list_names()
