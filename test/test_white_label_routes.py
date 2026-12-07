"""The Branding routes over HTTP: owner config and asset writes, the public asset read,
the branding read, the served shell, manifest and logo, and the theme lock."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.paths import config_dir
from kiro_crew.dashboard.handlers import core as core_mod
from kiro_crew.dashboard.routes import white_label as white_label_slice
from kiro_crew.white_label import assets
from kiro_crew.white_label.routes import IMMUTABLE_CACHE_CONTROL, REVALIDATE_CACHE_CONTROL

PNG = b"\x89PNG\r\n\x1a\n" + b"\x01" * 64
ICO = b"\x00\x00\x01\x00\x01\x00" + b"\x02" * 64

pytestmark = pytest.mark.asyncio


def _write_config(doc: dict[str, Any]) -> None:
    (config_dir() / "config.json").write_text(json.dumps(doc), encoding="utf-8")


def _stored_config() -> dict[str, Any]:
    doc = json.loads((config_dir() / "config.json").read_text(encoding="utf-8"))
    return doc.get("dashboard", {}).get("white_label", {})


def _app() -> web.Application:
    app = web.Application()
    white_label_slice.register(app)
    app.router.add_get("/api/dashboard/branding", core_mod.api_branding)
    app.router.add_get("/api/config/theme", core_mod.api_theme_config)
    app.router.add_put("/api/config/theme", core_mod.api_theme_config)
    app.router.add_get("/logo.png", core_mod.logo)
    app.router.add_get("/favicon.ico", core_mod.logo)
    return as_owner(app)


@pytest_asyncio.fixture
async def client() -> AsyncIterator[TestClient]:
    _write_config({})
    async with TestClient(TestServer(_app())) as c:
        yield c


@pytest_asyncio.fixture
async def anon_client() -> AsyncIterator[TestClient]:
    _write_config({})
    # ``as_owner`` reads a caller named in X-Test-User as someone other than the owner.
    async with TestClient(TestServer(_app()), headers={"X-Test-User": "teammate"}) as c:
        yield c


# ── GET / PUT /api/white-label ──


async def test_get_reports_every_field_and_no_assets(client: TestClient) -> None:
    resp = await client.get("/api/white-label")
    assert resp.status == 200
    body = await resp.json()
    assert body["config"]["product_name"] == ""
    assert body["config"]["show_powered_by"] is True
    assert body["assets"] == {"logo": None, "favicon": None}


async def test_put_writes_the_section_and_answers_the_new_state(client: TestClient) -> None:
    resp = await client.put(
        "/api/white-label",
        json={"product_name": " Acme ", "theme_color": "#ABCDEF", "lock_theme": True},
    )
    assert resp.status == 200
    body = await resp.json()
    assert body["config"]["product_name"] == "Acme"
    assert body["config"]["theme_color"] == "#abcdef"
    assert _stored_config() == {
        "product_name": "Acme",
        "theme_color": "#abcdef",
        "lock_theme": True,
    }


async def test_a_put_that_breaks_a_rule_writes_nothing(client: TestClient) -> None:
    resp = await client.put(
        "/api/white-label", json={"product_name": "Acme", "support_url": "http://x.example"}
    )
    assert resp.status == 400
    assert await resp.json() == {
        "error": "support_url must be an https link",
        "field": "support_url",
        "code": "invalid_field",
    }
    assert _stored_config() == {}


@pytest.mark.parametrize("field", ["logo", "favicon"])
async def test_the_asset_names_cannot_be_written_as_fields(client: TestClient, field: str) -> None:
    resp = await client.put("/api/white-label", json={field: "logo-0123456789ab.png"})
    assert resp.status == 400
    assert (await resp.json())["field"] == field


async def test_a_put_with_invalid_json_is_refused(client: TestClient) -> None:
    resp = await client.put("/api/white-label", data=b"{nope")
    assert resp.status == 400
    assert (await resp.json())["code"] == "invalid_json"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/white-label"),
        ("PUT", "/api/white-label"),
        ("PUT", "/api/white-label/assets/logo"),
        ("DELETE", "/api/white-label/assets/favicon"),
    ],
)
async def test_every_owner_route_refuses_a_caller_who_is_not_the_owner(
    anon_client: TestClient, method: str, path: str
) -> None:
    resp = await anon_client.request(method, path, data=PNG)
    assert resp.status in (401, 403)
    assert _stored_config() == {}
    assert not assets.asset_dir().exists() or not any(assets.asset_dir().iterdir())


# ── assets ──


async def test_upload_stores_the_image_and_points_the_config_at_it(client: TestClient) -> None:
    resp = await client.put(
        "/api/white-label/assets/logo", data=PNG, headers={"Content-Type": "image/svg+xml"}
    )
    assert resp.status == 200
    body = await resp.json()
    stored = _stored_config()["logo"]
    version = stored.split("-")[1].split(".")[0]
    assert body["assets"]["logo"] == {
        "url": f"/api/white-label/assets/logo?v={version}",
        "bytes": len(PNG),
        "content_type": "image/png",
    }
    assert (assets.asset_dir() / stored).read_bytes() == PNG


async def test_a_new_upload_replaces_the_old_file(client: TestClient) -> None:
    await client.put("/api/white-label/assets/logo", data=PNG)
    first = _stored_config()["logo"]
    await client.put("/api/white-label/assets/logo", data=PNG + b"\x03")
    second = _stored_config()["logo"]
    assert first != second
    assert {p.name for p in assets.asset_dir().iterdir()} == {second}


@pytest.mark.parametrize(
    ("data", "status", "code"),
    [
        (b"<svg xmlns='http://www.w3.org/2000/svg'/>", 415, "asset_svg_refused"),
        (b"GIF89a" + b"\x00" * 16, 415, "asset_unsupported_type"),
        (b"", 415, "asset_empty"),
        (PNG + b"\x00" * assets.MAX_ASSET_BYTES, 413, "asset_too_large"),
    ],
    ids=["svg", "gif", "empty", "too-large"],
)
async def test_an_upload_the_store_refuses_writes_nothing(
    client: TestClient, data: bytes, status: int, code: str
) -> None:
    resp = await client.put("/api/white-label/assets/favicon", data=data)
    assert resp.status == status
    assert (await resp.json())["code"] == code
    assert _stored_config() == {}
    assert not assets.asset_dir().exists() or not any(assets.asset_dir().iterdir())


async def test_an_unknown_kind_is_not_routed(client: TestClient) -> None:
    resp = await client.put("/api/white-label/assets/wordmark", data=PNG)
    assert resp.status in (404, 405)


async def test_delete_clears_the_config_and_the_file(client: TestClient) -> None:
    await client.put("/api/white-label/assets/favicon", data=ICO)
    resp = await client.delete("/api/white-label/assets/favicon")
    assert resp.status == 200
    assert (await resp.json())["assets"]["favicon"] is None
    assert _stored_config()["favicon"] == ""
    assert list(assets.asset_dir().iterdir()) == []


async def test_the_public_read_needs_no_owner_and_caches_by_version(
    client: TestClient, anon_client: TestClient
) -> None:
    await client.put("/api/white-label/assets/logo", data=PNG)
    stored = _stored_config()["logo"]
    version = stored.split("-")[1].split(".")[0]

    resp = await anon_client.get(f"/api/white-label/assets/logo?v={version}")
    assert resp.status == 200
    assert await resp.read() == PNG
    assert resp.headers["Content-Type"] == "image/png"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["Cache-Control"] == IMMUTABLE_CACHE_CONTROL
    assert "default-src 'none'" in resp.headers["Content-Security-Policy"]

    stale = await anon_client.get("/api/white-label/assets/logo?v=000000000000")
    assert stale.headers["Cache-Control"] == REVALIDATE_CACHE_CONTROL

    again = await anon_client.get(
        "/api/white-label/assets/logo", headers={"If-None-Match": f'"{version}"'}
    )
    assert again.status == 304


async def test_the_public_read_of_an_unset_asset_is_404(anon_client: TestClient) -> None:
    resp = await anon_client.get("/api/white-label/assets/favicon")
    assert resp.status == 404


# ── branding read ──


async def test_branding_reports_the_white_label_object(client: TestClient) -> None:
    await client.put("/api/white-label", json={"product_name": "Acme", "hidden_surfaces": ["a"]})
    await client.put("/api/white-label/assets/favicon", data=ICO)
    version = _stored_config()["favicon"].split("-")[1].split(".")[0]

    body = await (await client.get("/api/dashboard/branding")).json()
    assert body["bot_name"] == "Acme"
    assert body["white_label"] == {
        "active": True,
        "product_name": "Acme",
        "short_name": "",
        "logo_url": "",
        "favicon_url": f"/api/white-label/assets/favicon?v={version}",
        "theme_color": "",
        "brand_accent": True,
        "lock_theme": False,
        "hidden_surfaces": ["a"],
        "support_url": "",
        "show_powered_by": True,
        "managed": False,
        "managed_fields": [],
    }


async def test_a_configured_bot_name_still_wins(client: TestClient) -> None:
    _write_config({"dashboard": {"bot_name": "Nova", "white_label": {"product_name": "Acme"}}})
    body = await (await client.get("/api/dashboard/branding")).json()
    assert body["bot_name"] == "Nova"


async def test_stock_branding_reports_an_inactive_white_label(client: TestClient) -> None:
    body = await (await client.get("/api/dashboard/branding")).json()
    assert body["bot_name"] == "Kiro Crew"
    assert body["white_label"]["active"] is False
    assert body["white_label"]["logo_url"] == ""


# ── theme lock ──


async def test_the_theme_lock_refuses_a_theme_change(client: TestClient) -> None:
    _write_config({"dashboard": {"theme_mode": "dark", "white_label": {"lock_theme": True}}})
    for body in ({"mode": "light"}, {"color": "ocean"}, {"schedule_light": "07:00"}):
        resp = await client.put("/api/config/theme", json=body)
        assert resp.status == 409, body
        assert (await resp.json())["code"] == "theme_locked"
    assert KiroCrewConfig.load().dashboard.theme_mode == "dark"


async def test_the_theme_lock_lets_the_unchanged_mode_and_other_keys_through(
    client: TestClient,
) -> None:
    _write_config({"dashboard": {"theme_mode": "dark", "white_label": {"lock_theme": True}}})
    resp = await client.put(
        "/api/config/theme", json={"mode": "dark", "onboarded": True, "language": "fr"}
    )
    assert resp.status == 200
    dashboard = KiroCrewConfig.load().dashboard
    assert dashboard.onboarded is True
    assert dashboard.language == "fr"


async def test_without_the_lock_a_theme_change_is_written(client: TestClient) -> None:
    _write_config({"dashboard": {"theme_mode": "dark"}})
    resp = await client.put("/api/config/theme", json={"mode": "light"})
    assert resp.status == 200
    assert KiroCrewConfig.load().dashboard.theme_mode == "light"


# ── /logo.png and /favicon.ico ──


async def test_logo_serves_the_branding_logo_over_the_stock_one(client: TestClient) -> None:
    await client.put("/api/white-label/assets/logo", data=PNG)
    resp = await client.get("/logo.png")
    assert resp.status == 200
    assert await resp.read() == PNG


async def test_favicon_ico_prefers_the_branding_favicon(client: TestClient) -> None:
    await client.put("/api/white-label/assets/logo", data=PNG)
    await client.put("/api/white-label/assets/favicon", data=ICO)
    assert await (await client.get("/favicon.ico")).read() == ICO
    assert await (await client.get("/logo.png")).read() == PNG


async def test_a_configured_avatar_wins_over_the_branding_logo(
    client: TestClient, tmp_path: Path
) -> None:
    await client.put("/api/white-label/assets/logo", data=PNG)
    avatar = tmp_path / "avatar.png"
    avatar.write_bytes(b"\x89PNG\r\n\x1a\navatar")
    doc = json.loads((config_dir() / "config.json").read_text(encoding="utf-8"))
    doc["dashboard"]["avatar"] = str(avatar)
    _write_config(doc)
    assert await (await client.get("/logo.png")).read() == avatar.read_bytes()


# ── the served shell and manifest ──


@pytest.fixture
def dist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = Path(__file__).resolve().parents[1]
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    shell = (root / "website" / "index.html").read_text(encoding="utf-8")
    (dist_dir / "index.html").write_text(shell.replace("%BASE_URL%", "/"), encoding="utf-8")
    (dist_dir / "manifest.json").write_bytes(
        (root / "website" / "public" / "manifest.json").read_bytes()
    )
    monkeypatch.setattr(core_mod, "_DIST_DIR", dist_dir)
    monkeypatch.setattr(core_mod, "_DIST_INDEX", dist_dir / "index.html")
    monkeypatch.setattr(core_mod, "_INDEX_HTML_CACHE", None)
    return dist_dir


@pytest_asyncio.fixture
async def shell_client(dist: Path) -> AsyncIterator[TestClient]:
    _write_config({})
    app = web.Application()
    app.router.add_get("/", core_mod.index)
    app.router.add_get("/{name:manifest\\.json}", core_mod.pwa_file)
    async with TestClient(TestServer(app)) as c:
        yield c


async def test_the_stock_shell_and_manifest_are_served_byte_for_byte(
    shell_client: TestClient, dist: Path
) -> None:
    assert await (await shell_client.get("/")).read() == (dist / "index.html").read_bytes()
    assert (
        await (await shell_client.get("/manifest.json")).read()
        == (dist / "manifest.json").read_bytes()
    )


async def test_an_active_branding_patches_the_served_shell_and_manifest(
    shell_client: TestClient,
) -> None:
    _write_config({"dashboard": {"white_label": {"product_name": "Acme <Ops>"}}})
    page = await (await shell_client.get("/")).text()
    assert "<title>Acme &lt;Ops&gt;</title>" in page
    assert '<meta name="kirocrew-product-name" content="Acme &lt;Ops&gt;" />' in page
    resp = await shell_client.get("/manifest.json")
    assert resp.headers["Content-Type"].startswith("application/manifest+json")
    assert (await resp.json(content_type=None))["name"] == "Acme <Ops>"


# ── perimeter ──


def test_only_the_asset_read_skips_token_auth() -> None:
    from kiro_crew.dashboard.token_auth_paths import WHITE_LABEL_ASSET_PATHS, _exact_method_bypass

    assert WHITE_LABEL_ASSET_PATHS == (
        "/api/white-label/assets/logo",
        "/api/white-label/assets/favicon",
    )
    for path in WHITE_LABEL_ASSET_PATHS:
        assert _exact_method_bypass(path, "GET")
        assert _exact_method_bypass(path, "HEAD")
        assert not _exact_method_bypass(path, "PUT")
        assert not _exact_method_bypass(path, "DELETE")
    assert not _exact_method_bypass("/api/white-label", "GET")


def test_the_asset_read_is_served_while_the_lts_gate_is_closed() -> None:
    from kiro_crew.dashboard.lts_gate_middleware import allowed_while_closed

    assert allowed_while_closed("GET", "/api/white-label/assets/logo")
    assert allowed_while_closed("GET", "/api/white-label/assets/favicon")
    assert not allowed_while_closed("PUT", "/api/white-label/assets/logo")
    assert not allowed_while_closed("GET", "/api/white-label")


def test_the_asset_directory_is_sealed_read_only_and_write_protected() -> None:
    from kiro_crew import sandbox, security

    assert "white_label" in sandbox._CREW_READONLY_LEAVES
    assert "white_label" in sandbox._CREW_CHILD_READABLE_LEAVES
    assert security.is_sensitive_write_path(str(assets.asset_dir() / "logo-0123456789ab.png"))
    assert not security.is_sensitive_path(str(assets.asset_dir() / "logo-0123456789ab.png"))


# ── fields an organization manages (Private Shared Crews) ──


async def test_a_managed_field_is_refused_and_nothing_is_written(client: TestClient) -> None:
    _write_config(
        {"dashboard": {"white_label": {"product_name": "Org", "managed_fields": ["product_name"]}}}
    )
    resp = await client.put("/api/white-label", json={"short_name": "Mine", "product_name": "Mine"})
    assert resp.status == 409
    assert await resp.json() == {
        "error": "product_name is managed by your organization",
        "field": "product_name",
        "code": "white_label_managed",
    }
    assert _stored_config() == {"product_name": "Org", "managed_fields": ["product_name"]}
    resp = await client.put("/api/white-label", json={"short_name": "Mine"})
    assert resp.status == 200
    assert (await resp.json())["config"]["managed_fields"] == ["product_name"]


async def test_a_managed_logo_cannot_be_replaced_or_removed(client: TestClient) -> None:
    _write_config({"dashboard": {"white_label": {"managed_fields": ["logo"]}}})
    for method in ("PUT", "DELETE"):
        resp = await client.request(method, "/api/white-label/assets/logo", data=PNG)
        assert resp.status == 409 and (await resp.json())["code"] == "white_label_managed"
    resp = await client.put("/api/white-label/assets/favicon", data=ICO)
    assert resp.status == 200


async def test_branding_says_which_fields_the_organization_manages(client: TestClient) -> None:
    _write_config(
        {"dashboard": {"white_label": {"product_name": "Org", "managed_fields": ["product_name"]}}}
    )
    white_label = (await (await client.get("/api/dashboard/branding")).json())["white_label"]
    assert white_label["managed"] is True
    assert white_label["managed_fields"] == ["product_name"]
