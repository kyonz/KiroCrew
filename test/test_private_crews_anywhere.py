"""Private Shared Crews with Crew Anywhere: the organization's branding and embedding.

The server's ``branding`` carries the white-label fields every hosted Crew is seeded
with, checked by the Crew's own rule; ``embedding.allowed_origins`` names the
consoles that may frame the portal and open a Crew component. Covers the config
reader, the public ``/api/v1/info`` (cosmetic fields only), the portal's
``frame-ancestors``, an embedded ``open`` (accepted and refused), and the launch
contract variable that carries the origins to a sandbox.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import parse_qs, urlsplit

import pytest
from aiohttp.test_utils import TestClient
from private_crews_helpers import (
    Browser,
    Clock,
    FakeHub,
    FakeOrchestrator,
    add_member,
    make_ctx,
    raw_config,
    running,
)

from kiro_crew.private_crews.config import ConfigError, parse_config
from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_crews.sandboxes.base import ENV_EMBED_ORIGINS, public_launch_env
from kiro_crew.private_crews.server import content_security_policy, frame_ancestors
from kiro_crew.private_crews.store import EmbedGrant

CONSOLE = "https://console.example.com"
BRANDING = {
    "product_name": "Acme Agent",
    "accent_color": "#AA0011",
    "logo_url": "/static/acme.png",
    "short_name": "Acme",
    "brand_accent": False,
    "lock_theme": True,
    "hidden_surfaces": ["apps", "memory"],
    "support_url": "https://help.acme.example/kb",
    "show_powered_by": False,
    "mascot": False,
}


# -- config ------------------------------------------------------------------------------


def test_branding_takes_the_white_label_fields(tmp_path: Path) -> None:
    config = parse_config(raw_config(branding=BRANDING), tmp_path)
    branding = config.branding
    assert branding.short_name == "Acme" and branding.lock_theme is True
    assert branding.hidden_surfaces == ("apps", "memory")
    assert branding.support_url == "https://help.acme.example/kb"
    assert branding.show_powered_by is False and branding.brand_accent is False
    assert branding.accent_color == "#AA0011"
    assert branding.mascot is False


def test_a_branding_without_the_new_fields_reads_as_before(tmp_path: Path) -> None:
    branding = parse_config(raw_config(branding={"product_name": "Acme"}), tmp_path).branding
    assert (branding.short_name, branding.lock_theme, branding.hidden_surfaces) == ("", False, ())
    assert (branding.support_url, branding.show_powered_by) == ("", True)
    assert branding.mascot is True
    assert branding.brand_accent is True


@pytest.mark.parametrize(
    "change, field",
    [
        ({"short_name": "x" * 17}, "branding.short_name"),
        ({"support_url": "http://help.example.com"}, "branding.support_url"),
        ({"hidden_surfaces": ["Not An Id"]}, "branding.hidden_surfaces"),
        ({"lock_theme": "yes"}, "branding.lock_theme"),
        ({"mascot": "no"}, "branding.mascot"),
        ({"brand_accent": "yes"}, "branding.brand_accent"),
        ({"logo_url": "//evil.example.com/x.png"}, "branding.logo_url"),
        # The logo host becomes a CSP source: no directive may ride in on it.
        ({"logo_url": "https://x.com;frame-ancestors *;img-src x.com/l.png"}, "branding.logo_url"),
        ({"logo_url": "https://x.com frame-ancestors/l.png"}, "branding.logo_url"),
        ({"logo_url": "https://x.com,y.com/l.png"}, "branding.logo_url"),
        ({"logo_url": "https://user@x.com/l.png"}, "branding.logo_url"),
        ({"logo_url": "https://x_y/l.png"}, "branding.logo_url"),
        ({"logo_url": "https://x.com:port/l.png"}, "branding.logo_url"),
        ({"favicon": "x"}, "branding has unknown keys"),
    ],
)
def test_a_branding_field_the_crew_would_refuse_is_refused(
    tmp_path: Path, change: dict, field: str
) -> None:
    with pytest.raises(ConfigError, match=field):
        parse_config(raw_config(branding=change), tmp_path)


def test_the_logo_adds_only_its_origin_to_the_policy(tmp_path: Path) -> None:
    config = parse_config(
        raw_config(branding={"logo_url": "https://CDN.example.com:8443/a/logo.png?v=1"}), tmp_path
    )
    assert config.branding.logo_origin == "https://cdn.example.com:8443"
    local = parse_config(raw_config(branding={"logo_url": "/static/acme.png"}), tmp_path)
    assert local.branding.logo_origin == ""


def test_embedding_origins_follow_the_crews_origin_rule(tmp_path: Path) -> None:
    config = parse_config(
        raw_config(embedding={"allowed_origins": ["HTTPS://Console.Example.com:443/", CONSOLE]}),
        tmp_path,
    )
    assert config.embedding.allowed_origins == (CONSOLE,)
    for bad in ("https://*.example.com", "http://console.example.com", "https://c.example.com/x"):
        with pytest.raises(ConfigError, match="embedding.allowed_origins"):
            parse_config(raw_config(embedding={"allowed_origins": [bad]}), tmp_path)
    with pytest.raises(ConfigError, match="embedding has unknown keys"):
        parse_config(raw_config(embedding={"origins": []}), tmp_path)


def test_allowed_consoles_may_frame_the_portal(tmp_path: Path) -> None:
    plain = parse_config(raw_config(), tmp_path)
    assert frame_ancestors(plain) == "'self'"
    config = parse_config(raw_config(embedding={"allowed_origins": [CONSOLE]}), tmp_path)
    assert frame_ancestors(config) == f"'self' {CONSOLE}"
    assert content_security_policy(config).endswith(f"frame-ancestors 'self' {CONSOLE}")


def test_the_launch_contract_carries_the_origins_and_only_them(tmp_path: Path) -> None:
    for index, (origins, want) in enumerate(
        (([], ""), ([CONSOLE, "https://b.example.com"], f"{CONSOLE} https://b.example.com"))
    ):
        ctx = make_ctx(tmp_path / str(index), embedding={"allowed_origins": origins})
        owner = add_member(ctx, "ada@corp.example")
        crew = ctx.store.create_crew(
            name="c", kind="personal", owner_id=owner.id, profile_id="std", max_per_owner=5
        )
        env = public_launch_env(ctx.config, crew, ctx.config.profiles[0], data_home="/data")
        ctx.store.close()
        assert env[ENV_EMBED_ORIGINS] == want


# -- the API ----------------------------------------------------------------------------


@asynccontextmanager
async def env(tmp_path: Path, **over: Any) -> AsyncIterator[tuple[ServerContext, TestClient]]:
    ctx = make_ctx(tmp_path, Clock(), **over)
    ctx.orchestrator = FakeOrchestrator(ctx)
    async with running(ctx) as client:
        ctx.hub = FakeHub()
        yield ctx, client


@pytest.mark.asyncio
async def test_info_carries_the_cosmetic_fields_and_never_the_origins(tmp_path: Path) -> None:
    async with env(tmp_path, branding=BRANDING, embedding={"allowed_origins": [CONSOLE]}) as (
        _ctx,
        client,
    ):
        status, body, headers = await Browser(client).get("/api/v1/info")
    assert status == 200
    assert body["product_name"] == "Acme Agent" and body["accent_color"] == "#AA0011"
    assert body["logo_url"] == "/static/acme.png" and body["short_name"] == "Acme"
    assert body["lock_theme"] is True and body["hidden_surfaces"] == ["apps", "memory"]
    assert body["support_url"] == "https://help.acme.example/kb"
    assert body["show_powered_by"] is False and body["mascot"] is False
    assert body["brand_accent"] is False
    assert CONSOLE not in str(body) and "embedding" not in body
    assert f"frame-ancestors 'self' {CONSOLE}" in headers["Content-Security-Policy"]


@pytest.mark.asyncio
async def test_info_of_an_unbranded_server_names_the_stock_look(tmp_path: Path) -> None:
    async with env(tmp_path) as (_ctx, client):
        _s, body, _h = await Browser(client).get("/api/v1/info")
    assert body["short_name"] is None and body["support_url"] is None
    assert body["lock_theme"] is False and body["hidden_surfaces"] == []
    assert body["show_powered_by"] is True and body["brand_accent"] is True


async def _crew(client: TestClient) -> tuple[Browser, dict[str, Any]]:
    ada = Browser(client)
    await ada.dev_login("ada@corp.example")
    status, body, _ = await ada.post("/api/v1/crews", {"name": "Team", "kind": "team"})
    assert status == 201
    return ada, dict(body["crew"])


@pytest.mark.asyncio
async def test_an_embedded_open_lands_on_the_component_with_its_grant(tmp_path: Path) -> None:
    async with env(tmp_path, embedding={"allowed_origins": [CONSOLE]}) as (ctx, client):
        ada, crew = await _crew(client)
        status, body, _ = await ada.post(
            f"/api/v1/crews/{crew['id']}/open",
            {
                "embed_origin": "HTTPS://console.example.com",
                "component": "sessions",
                "components": ["chat", "sessions"],
            },
        )
        assert status == 200
        ticket = parse_qs(urlsplit(body["url"]).query)["ticket"][0]
        spent = ctx.store.redeem_ticket(ticket, crew["id"])
        entry = ctx.store.audit_entries(limit=1)[0]
    assert spent is not None and spent.path == "/embed/sessions"
    assert spent.embed == EmbedGrant(CONSOLE, ("sessions", "chat"))
    assert entry.action == "crew.open" and entry.detail["embed_origin"] == CONSOLE


@pytest.mark.asyncio
async def test_an_embedded_open_defaults_to_chat(tmp_path: Path) -> None:
    async with env(tmp_path, embedding={"allowed_origins": [CONSOLE]}) as (ctx, client):
        ada, crew = await _crew(client)
        _s, body, _ = await ada.post(f"/api/v1/crews/{crew['id']}/open", {"embed_origin": CONSOLE})
        ticket = parse_qs(urlsplit(body["url"]).query)["ticket"][0]
        spent = ctx.store.redeem_ticket(ticket, crew["id"])
    assert spent is not None and spent.path == "/embed/chat"
    assert spent.embed == EmbedGrant(CONSOLE, ("chat",))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body, status, code",
    [
        ({"embed_origin": "https://other.example.com"}, 403, "origin_not_allowed"),
        ({"embed_origin": "https://*.example.com"}, 400, "invalid_origin"),
        ({"component": "chat"}, 400, "invalid_request"),
        ({"components": ["chat"]}, 400, "invalid_request"),
        ({"embed_origin": CONSOLE, "path": "/chat"}, 400, "invalid_request"),
        ({"embed_origin": CONSOLE, "component": "admin"}, 400, "invalid_request"),
    ],
)
async def test_an_embedded_open_is_refused_outside_the_rules(
    tmp_path: Path, body: dict, status: int, code: str
) -> None:
    async with env(tmp_path, embedding={"allowed_origins": [CONSOLE]}) as (ctx, client):
        ada, crew = await _crew(client)
        answer_status, answer, _ = await ada.post(f"/api/v1/crews/{crew['id']}/open", body)
    assert (answer_status, answer["error"]["code"]) == (status, code)


@pytest.mark.asyncio
async def test_a_server_with_no_consoles_refuses_every_embedded_open(tmp_path: Path) -> None:
    async with env(tmp_path) as (_ctx, client):
        ada, crew = await _crew(client)
        status, answer, _ = await ada.post(
            f"/api/v1/crews/{crew['id']}/open", {"embed_origin": CONSOLE}
        )
    assert (status, answer["error"]["code"]) == (403, "origin_not_allowed")


@pytest.mark.asyncio
async def test_a_member_token_opens_an_embedded_crew_for_a_console_backend(
    tmp_path: Path,
) -> None:
    async with env(tmp_path, embedding={"allowed_origins": [CONSOLE]}) as (ctx, client):
        ada, crew = await _crew(client)
        _s, body, _h = await ada.post("/api/v1/tokens", {"name": "console"})
        backend = Browser(client, origin="")
        backend.token = body["secret"]
        status, answer, _ = await backend.post(
            f"/api/v1/crews/{crew['id']}/open", {"embed_origin": CONSOLE, "component": "chat"}
        )
    assert status == 200 and "/_kiro/relay/redeem?ticket=" in answer["url"]
