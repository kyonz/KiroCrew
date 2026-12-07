"""Private Shared Crews portal: how its files are served and what they may contain.

The portal runs under ``Content-Security-Policy: default-src 'self'`` and renders
text from the API, so its static files are scanned here for the shapes that
policy refuses (inline scripts, ``style`` attributes) and for markup sinks
(``innerHTML`` and friends) that would turn an API string into HTML.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any, Awaitable, Callable, cast

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.private_crews import portal
from kiro_crew.private_crews.config import ServerConfig
from kiro_crew.private_crews.context import ServerContext

STATIC = portal.STATIC_DIR


def make_app(tmp_path: Path, *, hosted_ui: bool = True) -> web.Application:
    config = ServerConfig(
        home=tmp_path,
        public_url="https://crews.example.com",
        crew_domain="crews.example.com",
        hosted_ui=hosted_ui,
    )
    ctx = ServerContext(config=config, store=cast(Any, None), signer=cast(Any, None))
    app = web.Application()
    portal.install(app, ctx)
    return app


def run(app: web.Application, check: Callable[[TestClient], Awaitable[None]]) -> None:
    async def main() -> None:
        async with TestClient(TestServer(app)) as client:
            await asyncio.wait_for(check(client), timeout=30)

    asyncio.run(main())


def static_files(*suffixes: str) -> list[Path]:
    return sorted(path for path in STATIC.rglob("*") if path.is_file() and path.suffix in suffixes)


# -- serving -------------------------------------------------------------------


def test_the_shell_is_served_at_root_as_html(tmp_path: Path) -> None:
    async def check(client: TestClient) -> None:
        response = await client.get("/")
        assert response.status == 200
        assert response.headers["Content-Type"] == "text/html; charset=utf-8"
        assert response.headers["Cache-Control"] == "no-cache"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert "Access-Control-Allow-Origin" not in response.headers
        body = await response.text()
        assert "<kc-portal>" in body
        assert 'src="/portal/portal.js"' in body

    run(make_app(tmp_path), check)


@pytest.mark.parametrize(
    ("path", "content_type"),
    [
        ("/portal/portal.js", "text/javascript; charset=utf-8"),
        ("/portal/embed.js", "text/javascript; charset=utf-8"),
        ("/portal/api.js", "text/javascript; charset=utf-8"),
        ("/portal/components/crew-list.js", "text/javascript; charset=utf-8"),
        ("/portal/components/setup.js", "text/javascript; charset=utf-8"),
        ("/portal/components/settings.js", "text/javascript; charset=utf-8"),
        ("/portal/components/set-password.js", "text/javascript; charset=utf-8"),
        ("/portal/components/ghost-art.js", "text/javascript; charset=utf-8"),
        ("/portal/components/ghost-elements.js", "text/javascript; charset=utf-8"),
        ("/portal/components/ghost-splash.js", "text/javascript; charset=utf-8"),
        ("/portal/components/crew-avatar.js", "text/javascript; charset=utf-8"),
        ("/portal/assets/avatar-poses/pose-11.svg", "image/svg+xml"),
        ("/portal/assets/ghost-poses/pose-8.svg", "image/svg+xml"),
        ("/portal/assets/onboarding/looking-ghost-eyes.svg", "image/svg+xml"),
        ("/portal/theme.css", "text/css; charset=utf-8"),
        ("/portal/favicon.svg", "image/svg+xml"),
    ],
)
def test_component_files_carry_their_content_type(
    tmp_path: Path, path: str, content_type: str
) -> None:
    async def check(client: TestClient) -> None:
        response = await client.get(path)
        assert response.status == 200
        assert response.headers["Content-Type"] == content_type
        assert response.headers["Cache-Control"] == "no-cache"
        assert response.headers["Access-Control-Allow-Origin"] == "*"
        assert await response.read() == (STATIC / path.removeprefix("/portal/")).read_bytes()

    run(make_app(tmp_path), check)


def test_an_unchanged_file_revalidates_to_304(tmp_path: Path) -> None:
    async def check(client: TestClient) -> None:
        first = await client.get("/portal/api.js")
        etag = first.headers["ETag"]
        again = await client.get("/portal/api.js", headers={"If-None-Match": etag})
        assert again.status == 304
        assert await again.read() == b""
        other = await client.get("/portal/api.js", headers={"If-None-Match": '"stale"'})
        assert other.status == 200

    run(make_app(tmp_path), check)


@pytest.mark.parametrize(
    "path",
    [
        "/portal/../__init__.py",
        "/portal/%2e%2e/__init__.py",
        "/portal/..%2f__init__.py",
        "/portal/components/../../__init__.py",
        "/portal/%2e%2e%2f%2e%2e%2fconfig.py",
        "/portal//etc/passwd",
        "/portal/missing.js",
        "/portal/components/",
        "/portal/components",
        "/portal/index.html",
        "/portal/",
    ],
)
def test_only_manifest_files_are_served(tmp_path: Path, path: str) -> None:
    async def check(client: TestClient) -> None:
        response = await client.get(path)
        assert response.status == 404
        body = await response.text()
        assert "from __future__" not in body
        assert "root:" not in body

    run(make_app(tmp_path), check)


def test_the_manifest_lists_only_known_file_types_and_no_symlinks(tmp_path: Path) -> None:
    root = tmp_path / "static"
    (root / "components").mkdir(parents=True)
    (root / "a.js").write_text("export {};\n", encoding="utf-8")
    (root / "components" / "b.css").write_text(":host{}\n", encoding="utf-8")
    (root / "notes.txt").write_text("not served\n", encoding="utf-8")
    (root / "secret.py").write_text("KEY = 1\n", encoding="utf-8")
    outside = tmp_path / "outside.js"
    outside.write_text("export const leaked = 1;\n", encoding="utf-8")
    try:
        (root / "link.js").symlink_to(outside)
    except (OSError, NotImplementedError):
        pass  # A host without symlink rights still checks the rest.
    manifest = portal.build_manifest(root)
    assert sorted(manifest) == ["a.js", "components/b.css"]
    assert manifest["a.js"].content_type == "text/javascript; charset=utf-8"


def test_hosted_ui_off_serves_components_but_no_page(tmp_path: Path) -> None:
    app = make_app(tmp_path, hosted_ui=False)
    assert not any(getattr(route.resource, "canonical", "") == "/" for route in app.router.routes())

    async def check(client: TestClient) -> None:
        assert (await client.get("/")).status == 404
        assert (await client.get("/portal/embed.js")).status == 200

    run(app, check)


def test_every_static_file_is_servable() -> None:
    manifest = portal.build_manifest()
    on_disk = {path.relative_to(STATIC).as_posix() for path in STATIC.rglob("*") if path.is_file()}
    assert set(manifest) == on_disk


# -- what the static files may contain -------------------------------------------------

MARKUP_SINK = re.compile(
    r"\.(innerHTML|outerHTML)\s*\+?=|\binsertAdjacentHTML\s*\(|\bdocument\.write(ln)?\s*\(|\bcreateContextualFragment\s*\("
)
STYLE_ATTRIBUTE = re.compile(r"""\bstyle\s*=\s*["']|setAttribute\(\s*["']style["']""")
EVAL_LIKE = re.compile(r"\beval\s*\(|\bnew\s+Function\s*\(")
INLINE_HANDLER = re.compile(r"""<[^>]+\son[a-z]+\s*=""", re.IGNORECASE)
SCRIPT_TAG = re.compile(r"<script\b([^>]*)>(.*?)</script>", re.IGNORECASE | re.DOTALL)
REMOTE_URL = re.compile(
    r"""(?:src|href|url\(|import\s*\(?|from)\s*["']?(?:https?:)?//""", re.IGNORECASE
)


def test_html_has_no_inline_script_style_or_handler() -> None:
    for path in static_files(".html"):
        text = path.read_text(encoding="utf-8")
        for attrs, body in SCRIPT_TAG.findall(text):
            assert "src=" in attrs, f"{path.name}: a <script> without src"
            assert not body.strip(), f"{path.name}: an inline <script> body"
        assert "<style" not in text.lower(), f"{path.name}: an inline <style> block"
        assert not STYLE_ATTRIBUTE.search(text), f"{path.name}: a style attribute"
        assert not INLINE_HANDLER.search(text), f"{path.name}: an inline event handler"


@pytest.mark.parametrize(
    "path", static_files(".js"), ids=lambda path: path.relative_to(STATIC).as_posix()
)
def test_scripts_never_parse_markup_or_set_style_attributes(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert not MARKUP_SINK.search(text), "renders a string as HTML"
    assert not STYLE_ATTRIBUTE.search(text), "sets a style attribute CSP refuses"
    assert not EVAL_LIKE.search(text), "evaluates a string as code"


COMMENT_LINE = re.compile(r"^\s*(//|/?\*).*$", re.MULTILINE)


def test_nothing_loads_from_another_origin() -> None:
    # Comment lines are dropped: the embedding examples in them name a server.
    for path in static_files(".html", ".js", ".css"):
        code = COMMENT_LINE.sub("", path.read_text(encoding="utf-8"))
        assert not REMOTE_URL.search(code), f"{path.name} loads a remote resource"


def test_every_string_key_a_component_uses_is_in_the_catalog() -> None:
    catalog = (STATIC / "strings.js").read_text(encoding="utf-8")
    keys = set(re.findall(r"^\s*'([a-z_.]+)':", catalog, re.MULTILINE))
    used: set[str] = set()
    for path in static_files(".js"):
        used.update(re.findall(r"\bt\(\s*'([a-z_.]+)'", path.read_text(encoding="utf-8")))
    assert used, "the scan found no t('…') call"
    assert sorted(used - keys) == []


def test_every_element_the_entry_points_register_has_a_module() -> None:
    embed = (STATIC / "embed.js").read_text(encoding="utf-8")
    names = set(re.findall(r"'(kc-[a-z-]+)':", embed))
    assert {
        "kc-crew-list",
        "kc-crew-card",
        "kc-crew-create",
        "kc-share-dialog",
        "kc-token-list",
        "kc-admin-members",
        "kc-admin-runners",
        "kc-audit-log",
        "kc-sign-in",
        "kc-status",
        "kc-setup",
        "kc-set-password",
        "kc-admin-settings",
        "kc-settings-json",
        "kc-crew-avatar",
        "kc-looking-ghost",
        "kc-ghost-confetti",
        "kc-ghost-loader",
        "kc-kiro-key",
        "kc-settings-run-as",
    } <= names
    assert "kc-portal" not in names and "kc-ghost-splash" not in names
    entry = (STATIC / "portal.js").read_text(encoding="utf-8")
    assert "define('kc-portal'" in entry and "define('kc-ghost-splash'" in entry
    for module in re.findall(r"from '\./(components/[a-z-]+\.js)'", embed):
        assert (STATIC / module).is_file(), module


def test_every_settings_section_names_a_registered_component() -> None:
    # The settings page mounts a section's element by the name the registry
    # gives it, so a name with no registration would render nothing.
    from kiro_crew.private_crews.settings import SECTIONS

    embed = (STATIC / "embed.js").read_text(encoding="utf-8")
    names = set(re.findall(r"'(kc-[a-z-]+)':", embed))
    wanted = {section.component for section in SECTIONS if section.component}
    assert wanted and sorted(wanted - names) == []


# -- the ghost art ---------------------------------------------------------------------

REPO = Path(__file__).resolve().parent.parent
#: Where each copied asset folder comes from in the dashboard's source.
GHOST_ASSET_SOURCES = {
    "avatar-poses": "avatarPoses",
    "ghost-poses": "ghost-poses",
    "onboarding": "onboarding",
}


def test_the_ghost_art_is_the_dashboards_art_byte_for_byte() -> None:
    # The portal draws the dashboard's ghosts, so a redrawn dashboard pose
    # must be copied over rather than drift apart.
    copied = sorted((STATIC / "assets").rglob("*.svg"))
    assert copied
    for path in copied:
        folder = path.parent.name
        source = REPO / "website/src/assets" / GHOST_ASSET_SOURCES[folder] / path.name
        assert path.read_bytes() == source.read_bytes(), path.relative_to(STATIC).as_posix()


def test_every_pose_the_portal_names_has_its_file() -> None:
    # A Crew face draws the name-seeded icon tier (avatar-poses); every other
    # ghost (empty states, errors, loader) draws the full-body tier.
    from kiro_crew.crew_avatar_seed import POSE_IDS

    pose = re.compile(r"'(pose-\d+)'")
    faces = set(pose.findall((STATIC / "components/crew-avatar.js").read_text(encoding="utf-8")))
    assert faces == set(POSE_IDS)
    bodies: set[str] = set()
    for path in static_files(".js"):
        if path.name != "crew-avatar.js":
            bodies.update(pose.findall(path.read_text(encoding="utf-8")))
    assert bodies
    for name in faces:
        assert (STATIC / "assets/avatar-poses" / f"{name}.svg").is_file(), name
    for name in bodies:
        assert (STATIC / "assets/ghost-poses" / f"{name}.svg").is_file(), name


def test_the_run_as_pieces_speak_only_through_the_catalog() -> None:
    # The New Crew choice, the card line and the change dialog share run-as.js; a
    # person's own key is <kc-kiro-key>. The key is only ever sent, never shown.
    for name in ("run-as.js", "kiro-key.js", "settings-run-as.js"):
        text = (STATIC / "components" / name).read_text(encoding="utf-8")
        assert "t('runas." in text or "t('kirokey." in text or "t('settings.run_as." in text
    api = (STATIC / "api.js").read_text(encoding="utf-8")
    for call in ("/api/v1/run-as", "/api/v1/me/kiro-key", "/restart"):
        assert call in api
    key = (STATIC / "components" / "kiro-key.js").read_text(encoding="utf-8")
    assert "type: 'password'" in key
