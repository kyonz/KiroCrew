"""Embed token claims, the mint rules and the owner-admin refusal table.

Spec: ``docs/system-specs/modules/embedding.md``.
"""

from __future__ import annotations

import json

import pytest
from token_auth_helpers import clear_nonces  # noqa: F401 -- the autouse fixture registers by import

from kiro_crew.config.sections_embedding import EmbeddingConfig
from kiro_crew.dashboard.token_auth import generate_token, validate_token
from kiro_crew.embedding import claims as ec
from kiro_crew.embedding import mint, scope
from kiro_crew.embedding.hosts import HostRecord

ORIGIN = "https://console.acme.test"
#: Token lifetimes, in seconds. These size a signed token, never a wait.
_DEFAULT_TTL = 3600
_CAPPED_TTL = 900
_LINK_TTL = 600


def _cfg(**over) -> EmbeddingConfig:
    base = dict(
        enabled=True,
        allowed_origins=[ORIGIN],
        components=[],
        token_ttl_seconds=_DEFAULT_TTL,  # flake-ok: a token lifetime, not a wait
    )
    base.update(over)
    return EmbeddingConfig(**base)


def _host(origins=(ORIGIN,)) -> HostRecord:
    return HostRecord("abcdef012345", "Acme", tuple(origins), "kce_abcdef012345_abcd", 0, None)


# -- claims --


def test_claims_round_trip_through_a_signed_token() -> None:
    extra = ec.build_embed_claims(
        ORIGIN, ("sessions", "chat"), {"subject": "u-1", "email": "a@b.test"}, "abcdef012345"
    )
    token = generate_token(
        "owner", ttl_seconds=_LINK_TTL, extra=extra
    )  # flake-ok: a token lifetime, not a wait
    assert validate_token(token)[0]
    parsed = ec.parse_embed_claims(ec.payload_of(token))
    assert parsed is not None
    assert parsed.origin == ORIGIN
    assert parsed.components == ("sessions", "chat")
    assert parsed.first_component == "sessions"
    assert parsed.principal == {"subject": "u-1", "email": "a@b.test"}
    assert parsed.host == "abcdef012345"
    assert parsed.session_exp is not None
    assert ec.carried_embed_claims(ec.payload_of(token)) == extra


def test_a_token_without_embed_claims_is_ordinary() -> None:
    data = ec.payload_of(generate_token("owner"))
    assert not ec.has_embed_claims(data)
    assert ec.parse_embed_claims(data) is None
    assert ec.carried_embed_claims(data) == {}
    assert ec.refresh_ceiling(data) is None


@pytest.mark.parametrize(
    "data",
    [
        {"embed_origin": ORIGIN},
        {"embed_origin": "HTTPS://CONSOLE.ACME.TEST", "embed_components": "chat"},
        {"embed_origin": "https://*.acme.test", "embed_components": "chat"},
        {"embed_origin": ORIGIN, "embed_components": ""},
        {"embed_origin": ORIGIN, "embed_components": "chat,terminal"},
        {"embed_origin": ORIGIN, "embed_components": "chat,chat"},
        {"embed_origin": ORIGIN, "embed_components": "chat", "embed_principal": "{"},
        {"embed_origin": ORIGIN, "embed_components": "chat", "embed_principal": '{"x":1}'},
        {"embed_origin": ORIGIN, "embed_components": "chat", "embed_host": "../x"},
        {"embed_principal": '{"subject":"u"}'},
    ],
)
def test_malformed_embed_claims_parse_to_nothing_but_still_mark_the_token(data) -> None:
    assert ec.has_embed_claims(data)
    assert ec.parse_embed_claims(data) is None


@pytest.mark.parametrize(
    "value",
    [
        "u",
        [],
        {},
        {"display_name": "x"},
        {"subject": ""},
        {"subject": "x" * 129},
        {"subject": "a\x00b"},
        {"subject": "u", "role": "admin"},
        {"subject": "u", "email": 5},
    ],
)
def test_a_bad_principal_is_refused(value) -> None:
    with pytest.raises(ec.PrincipalError):
        ec.validate_principal(value)


def test_a_principal_is_carried_untouched() -> None:
    principal = {"subject": "u-1", "display_name": "Ada Lovelace", "email": "ada@x.test"}
    assert ec.validate_principal(principal) == principal
    assert ec.validate_principal(None) is None


def test_an_embedded_refresh_chain_is_capped_at_its_session() -> None:
    carried = {"embed_origin": ORIGIN, "embed_components": "chat"}
    assert ec.embed_refresh_kwargs(carried, session_exp=1600.0, now=1000.0) == {
        "extra_claims": carried,
        "ttl_seconds": 600,
    }
    assert ec.embed_refresh_kwargs({}, session_exp=1600.0, now=1000.0) == {}
    assert ec.refresh_ceiling({**carried, "session_exp": 1600.0}) == 1600.0
    assert ec.refresh_ceiling({**carried}) == 0.0


# -- mint --


def test_a_mint_defaults_to_every_enabled_component_and_the_config_ttl() -> None:
    req = mint.parse_mint_body({"origin": ORIGIN}, _cfg(components=["sessions", "chat"]))
    assert req.components == ("chat", "sessions")
    assert req.ttl_seconds == 3600
    assert req.session == "" and req.principal is None


def test_a_mint_keeps_the_asked_order_and_caps_the_ttl() -> None:
    req = mint.parse_mint_body(
        {"origin": ORIGIN, "components": ["sessions", "chat"], "ttl_seconds": 86400},
        _cfg(token_ttl_seconds=_CAPPED_TTL),  # flake-ok: a token lifetime, not a wait
    )
    assert req.components == ("sessions", "chat")
    assert req.ttl_seconds == _CAPPED_TTL


@pytest.mark.parametrize(
    ("body", "cfg", "status", "code", "field"),
    [
        ({"origin": ORIGIN}, _cfg(enabled=False), 409, "embedding_disabled", ""),
        ([], _cfg(), 400, "invalid_body", ""),
        ({"origin": ORIGIN, "x": 1}, _cfg(), 400, "unknown_field", "x"),
        ({"origin": "nope"}, _cfg(), 400, "invalid_origin", "origin"),
        ({"origin": "https://other.test"}, _cfg(), 403, "origin_not_allowed", "origin"),
        (
            {"origin": ORIGIN, "components": ["term"]},
            _cfg(),
            400,
            "invalid_component",
            "components",
        ),
        ({"origin": ORIGIN, "components": "chat"}, _cfg(), 400, "invalid_component", "components"),
        (
            {"origin": ORIGIN, "components": ["settings"]},
            _cfg(components=["chat"]),
            403,
            "component_not_allowed",
            "components",
        ),
        ({"origin": ORIGIN, "ttl_seconds": 10}, _cfg(), 400, "invalid_ttl", "ttl_seconds"),
        ({"origin": ORIGIN, "ttl_seconds": "60"}, _cfg(), 400, "invalid_ttl", "ttl_seconds"),
        ({"origin": ORIGIN, "session": "a/b"}, _cfg(), 400, "invalid_session", "session"),
        (
            {"origin": ORIGIN, "components": ["sessions"], "session": "s1"},
            _cfg(),
            400,
            "invalid_session",
            "session",
        ),
        ({"origin": ORIGIN, "principal": {"x": 1}}, _cfg(), 400, "invalid_principal", "principal"),
    ],
)
def test_a_bad_mint_is_refused_with_a_code_and_field(body, cfg, status, code, field) -> None:
    with pytest.raises(mint.MintError) as info:
        mint.parse_mint_body(body, cfg)
    assert (info.value.status, info.value.code, info.value.field) == (status, code, field)
    assert info.value.code == code


def test_a_host_mint_is_limited_to_the_hosts_own_origins() -> None:
    cfg = _cfg(allowed_origins=[ORIGIN, "https://other.test"])
    assert mint.parse_mint_body({"origin": ORIGIN}, cfg, _host()).origin == ORIGIN
    with pytest.raises(mint.MintError) as info:
        mint.parse_mint_body({"origin": "https://other.test"}, cfg, _host())
    assert info.value.code == "origin_not_allowed"


def test_a_minted_token_is_a_link_carrying_the_claims() -> None:
    req = mint.parse_mint_body(
        {"origin": ORIGIN, "session": "abc-1", "principal": {"subject": "u-1"}}, _cfg()
    )
    token, expires_at = mint.mint_token("owner", req, "abcdef012345")
    ok, sub, _ = validate_token(token)
    assert ok and sub == "owner"
    data = ec.payload_of(token)
    assert data.get("kind") != "session"
    assert data["embed_origin"] == ORIGIN
    assert json.loads(data["embed_principal"]) == {"subject": "u-1"}
    assert data["embed_host"] == "abcdef012345"
    assert expires_at == int(data["session_exp"])
    url = mint.embed_url("https://crew.acme.test/", req, token)
    assert url.startswith("https://crew.acme.test/embed/chat/abc-1?token=")


# -- scope --


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("PUT", "/api/config/theme"),
        ("PATCH", "/api/config/kirocrew"),
        ("GET", "/api/embedding"),
        ("PUT", "/api/embedding"),
        ("GET", "/api/embed/hosts"),
        ("DELETE", "/api/embed/hosts/abc"),
        ("POST", "/api/embed/tokens"),
        ("GET", "/api/white-label"),
        ("PUT", "/api/white-label/assets/logo"),
        ("GET", "/api/token/local"),
        ("POST", "/api/auth/mobile-link"),
        ("POST", "/api/instances/x/embed-token"),
        ("GET", "/api/secrets"),
        ("PUT", "/api/security/denied-commands/user"),
        ("POST", "/api/governance/policy"),
        ("GET", "/v1/crew/owner/anything"),
    ],
)
def test_owner_admin_actions_are_refused(method: str, path: str) -> None:
    assert scope.is_refused(method, path)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/config/kirocrew"),
        ("GET", "/api/config/theme"),
        ("GET", "/api/security/posture"),
        ("GET", "/api/white-label/assets/logo"),
        ("GET", "/api/embed/catalog"),
        ("GET", "/api/embed/context"),
        ("POST", "/api/chat"),
        ("GET", "/api/sessions"),
        ("POST", "/api/auth/refresh"),
        ("GET", "/api/embeddingsx"),
    ],
)
def test_ordinary_use_is_not_refused(method: str, path: str) -> None:
    assert not scope.is_refused(method, path)


def test_a_labelled_admin_route_is_refused_by_its_action_name(monkeypatch) -> None:
    from kiro_crew.dashboard.route_access import UNSTABLE, RouteAccess

    monkeypatch.setitem(
        scope.ROUTES, ("POST", "/api/odd/place"), RouteAccess("config.odd.write", UNSTABLE)
    )
    assert scope.is_refused("POST", "/api/odd/place", "/api/odd/place")
    assert not scope.is_refused("POST", "/api/odd/place")
