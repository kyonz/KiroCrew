"""Private Shared Crews portal: how the page and the components are served.

The portal page is the web app's ``private-crews.html`` build, served at every
portal address under its own Content-Security-Policy. The embeddable components
run under ``default-src 'self'`` and render text from the API, so their static
files are scanned here for the shapes that policy refuses (inline scripts,
``style`` attributes) and for markup sinks (``innerHTML`` and friends) that would
turn an API string into HTML.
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
from kiro_crew.private_crews.config import Branding, EmbeddingSettings, ServerConfig
from kiro_crew.private_crews.context import ServerContext

STATIC = portal.STATIC_DIR


def make_ctx(tmp_path: Path, *, hosted_ui: bool = True, **branding: Any) -> ServerContext:
    config = ServerConfig(
        home=tmp_path,
        public_url="https://crews.example.com",
        crew_domain="crews.example.com",
        hosted_ui=hosted_ui,
        branding=Branding(**branding),
        embedding=EmbeddingSettings(allowed_origins=("https://console.example.com",)),
    )
    return ServerContext(config=config, store=cast(Any, None), signer=cast(Any, None))


def make_app(tmp_path: Path, *, hosted_ui: bool = True) -> web.Application:
    app = web.Application()
    portal.install(app, make_ctx(tmp_path, hosted_ui=hosted_ui))
    return app


PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
  <meta name="kirocrew-product-name" content="" />
  <meta name="kirocrew-brand-accent" content="" />
  <meta name="kirocrew-mascot" content="" />
  <meta name="kirocrew-logo" content="" />
  <title>Kiro Crew</title>
  <script type="module" crossorigin src="/assets/private-crews-abc123.js"></script>
</head>
<body><div id="root"></div></body>
</html>
"""


def make_build(root: Path) -> Path:
    """A stand-in for the web app's build: the page, one chunk, a font and the icons."""
    (root / "assets").mkdir(parents=True)
    (root / "fonts" / "space-grotesk").mkdir(parents=True)
    (root / portal.ENTRY).write_text(PAGE_TEMPLATE, encoding="utf-8")
    (root / "assets" / "private-crews-abc123.js").write_text("export {};\n", encoding="utf-8")
    (root / "fonts" / "space-grotesk" / "a.woff2").write_bytes(b"wOF2")
    (root / "icon-192.png").write_bytes(b"\x89PNG192")
    (root / "icon-512.png").write_bytes(b"\x89PNG512")
    (root.parent / "secret.txt").write_text("outside", encoding="utf-8")
    return root


def page_app(tmp_path: Path, *, built: bool = True, **branding: Any) -> web.Application:
    dist = tmp_path / "dist"
    if built:
        make_build(dist)
    app = web.Application()
    portal.install_page(app, make_ctx(tmp_path, **branding), dist)
    return app


def run(app: web.Application, check: Callable[[TestClient], Awaitable[None]]) -> None:
    async def main() -> None:
        async with TestClient(TestServer(app)) as client:
            await asyncio.wait_for(check(client), timeout=30)

    asyncio.run(main())


def static_files(*suffixes: str) -> list[Path]:
    return sorted(path for path in STATIC.rglob("*") if path.is_file() and path.suffix in suffixes)


# -- serving -------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/crews",
        "/crews/c1/open",
        "/keys",
        "/admin/settings/branding",
        "/sign-in",
        "/setup",
        "/set-password",
    ],
)
def test_every_portal_address_answers_the_built_page(tmp_path: Path, path: str) -> None:
    async def check(client: TestClient) -> None:
        response = await client.get(path)
        assert response.status == 200
        assert response.headers["Content-Type"] == "text/html; charset=utf-8"
        assert response.headers["Cache-Control"] == "no-cache"
        assert "Access-Control-Allow-Origin" not in response.headers
        body = await response.text()
        assert '<div id="root"></div>' in body
        assert 'src="/assets/private-crews-abc123.js"' in body

    run(page_app(tmp_path), check)


def test_the_page_carries_the_product_name_escaped(tmp_path: Path) -> None:
    async def check(client: TestClient) -> None:
        body = await (await client.get("/")).text()
        assert (
            '<meta name="kirocrew-product-name" content="Acme &quot;Crews&quot; &lt;b&gt;" />'
            in body
        )
        assert "<title>Acme &quot;Crews&quot; &lt;b&gt;</title>" in body
        assert "<b>" not in body

    run(page_app(tmp_path, product_name='Acme "Crews" <b>'), check)


def test_the_page_carries_the_branding_the_boot_screen_draws() -> None:
    page = portal.render_page(
        PAGE_TEMPLATE, "Acme", accent="#0f766e", mascot=False, logo='https://x.example/a"b.png'
    )
    assert '<meta name="kirocrew-brand-accent" content="#0f766e" />' in page
    assert '<meta name="kirocrew-mascot" content="off" />' in page
    assert '<meta name="kirocrew-logo" content="https://x.example/a&quot;b.png" />' in page
    assert '<meta name="kirocrew-mascot" content="on" />' in portal.render_page(PAGE_TEMPLATE, "A")


def test_the_page_policy_allows_only_its_own_scripts(tmp_path: Path) -> None:
    async def check(client: TestClient) -> None:
        policy = (await client.get("/crews")).headers["Content-Security-Policy"]
        directives = dict(part.strip().split(" ", 1) for part in policy.split(";"))
        assert directives["script-src"] == "'self'"
        assert directives["connect-src"] == "'self'"
        assert directives["object-src"] == "'none'"
        assert directives["img-src"] == "'self' data: blob: https://cdn.example.com"
        assert directives["frame-ancestors"] == "'self' https://console.example.com"

    run(page_app(tmp_path, logo_url="https://cdn.example.com/logo.png"), check)


def test_without_a_build_the_page_says_to_build_the_frontend(tmp_path: Path) -> None:
    async def check(client: TestClient) -> None:
        response = await client.get("/crews")
        assert response.status == 200
        assert response.headers["Content-Type"] == "text/html; charset=utf-8"
        body = await response.text()
        assert "npm run build" in body
        assert "<script" not in body
        assert (await client.get("/assets/private-crews-abc123.js")).status == 404

    run(page_app(tmp_path, built=False), check)


@pytest.mark.parametrize(
    ("path", "cache_control", "body"),
    [
        ("/assets/private-crews-abc123.js", portal.IMMUTABLE, b"export {};\n"),
        ("/fonts/space-grotesk/a.woff2", "no-cache", b"wOF2"),
        ("/icon-192.png", "no-cache", b"\x89PNG192"),
        ("/icon-512.png", "no-cache", b"\x89PNG512"),
    ],
)
def test_build_files_are_served(tmp_path: Path, path: str, cache_control: str, body: bytes) -> None:
    async def check(client: TestClient) -> None:
        response = await client.get(path)
        assert response.status == 200
        assert response.headers["Cache-Control"] == cache_control
        assert await response.read() == body

    run(page_app(tmp_path), check)


def test_the_logo_is_the_packaged_product_logo(tmp_path: Path) -> None:
    async def check(client: TestClient) -> None:
        response = await client.get("/logo.png")
        assert response.status == 200
        assert await response.read() == portal.LOGO_FILE.read_bytes()

    run(page_app(tmp_path), check)


@pytest.mark.parametrize(
    "path",
    [
        "/assets/../secret.txt",
        "/assets/%2e%2e/secret.txt",
        "/assets/..%2fsecret.txt",
        "/assets/%2e%2e%2f%2e%2e%2fsecret.txt",
        "/fonts/../../secret.txt",
        "/assets/missing.js",
        "/assets//etc/passwd",
    ],
)
def test_build_files_stay_inside_the_build(tmp_path: Path, path: str) -> None:
    async def check(client: TestClient) -> None:
        response = await client.get(path)
        assert response.status == 404
        assert "outside" not in await response.text()

    run(page_app(tmp_path), check)


def test_a_link_out_of_the_build_is_refused(tmp_path: Path) -> None:
    app = page_app(tmp_path)
    (tmp_path / "dist" / "assets" / "escape.js").symlink_to(tmp_path / "secret.txt")

    async def check(client: TestClient) -> None:
        assert (await client.get("/assets/escape.js")).status == 404

    run(app, check)


@pytest.mark.parametrize("tail", ["/etc/passwd", "\\\\server\\share\\x", "C:/x", "C:\\x"])
def test_an_anchored_tail_is_refused_before_the_filesystem(tmp_path: Path, tail: str) -> None:
    assert portal.resolve_build_file(make_build(tmp_path / "dist"), "assets", tail) is None


@pytest.mark.parametrize(
    ("path", "content_type"),
    [
        ("/portal/embed.js", "text/javascript; charset=utf-8"),
        ("/portal/api.js", "text/javascript; charset=utf-8"),
        ("/portal/components/crew-list.js", "text/javascript; charset=utf-8"),
        ("/portal/components/setup.js", "text/javascript; charset=utf-8"),
        ("/portal/components/settings.js", "text/javascript; charset=utf-8"),
        ("/portal/components/set-password.js", "text/javascript; charset=utf-8"),
        ("/portal/components/ghost-art.js", "text/javascript; charset=utf-8"),
        ("/portal/components/ghost-elements.js", "text/javascript; charset=utf-8"),
        ("/portal/components/crew-avatar.js", "text/javascript; charset=utf-8"),
        ("/portal/brand.js", "text/javascript; charset=utf-8"),
        ("/portal/brand-accent.js", "text/javascript; charset=utf-8"),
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
    canonical = {getattr(route.resource, "canonical", "") for route in app.router.routes()}
    assert not canonical & {"/", "/crews", "/assets/{tail}", "/logo.png"}

    async def check(client: TestClient) -> None:
        assert (await client.get("/")).status == 404
        assert (await client.get("/crews")).status == 404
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


# -- the theme ---------------------------------------------------------------------

#: The fonts are dashboard tokens too, though not ones a theme pack or an embed
#: host's ``setTheme`` may set.
FONT_TOKENS = {"--font-body", "--mono"}


def _theme_blocks() -> tuple[str, str]:
    text = (STATIC / "theme.css").read_text(encoding="utf-8")
    light, _, dark = text.partition("@media (prefers-color-scheme: dark)")
    return light, dark


def _aliases(block: str) -> dict[str, tuple[str, str]]:
    """Each ``var(--kc-x, var(--dashboard, <default>))`` as ``{--dashboard: (--kc-x, default)}``."""
    found: dict[str, tuple[str, str]] = {}
    pattern = r"var\((--kc-[a-z0-9-]+), var\((--[a-z][a-z0-9-]*), ([^;]*?)\)\);"
    for kc, token, default in re.findall(pattern, block):
        inner = re.match(r"var\(--_brand-[a-z-]+, (.*)\)$", default)
        found[token] = (kc, inner.group(1) if inner else default)
    return found


def _palette(name: str) -> dict[str, str]:
    css = (REPO / "website/src/styles/theme-palettes.css").read_text(encoding="utf-8")
    match = re.search(r'\[data-theme="%s"\]\{(.*?)\}' % re.escape(name), css, re.DOTALL)
    assert match, name
    return dict(re.findall(r"(--[a-z-]+):([^;]+);", match.group(1)))


def _allowed_theme_tokens() -> set[str]:
    source = (REPO / "website/src/hooks/themeCss.ts").read_text(encoding="utf-8")
    body = source.split("export const ALLOWED_CSS_VARS = new Set([", 1)[1].split("])", 1)[0]
    return set(re.findall(r"'(--[a-z-]+)'", body))


def _same_colour(a: str, b: str) -> bool:
    def norm(value: str) -> str:
        value = re.sub(r"\s+", "", value.lower())
        value = re.sub(r"(?<![0-9])0\.", ".", value)
        return {"#fff": "#ffffff", "#000": "#000000"}.get(value, value)

    return norm(a) == norm(b)


def test_the_public_theme_surface_is_the_dashboards_token_names() -> None:
    # A host page themes the portal's elements with the tokens it hands the
    # embed SDK's setTheme({tokens}), so every name must be one that allowlist
    # takes, and each keeps its older --kc-* alias in front of it.
    light, dark = _theme_blocks()
    allowed = _allowed_theme_tokens()
    for block in (light, dark):
        names = set(_aliases(block))
        assert names, "theme.css reads no dashboard token"
        assert sorted(names - allowed - FONT_TOKENS) == []
    wanted = {"--bg", "--card", "--text", "--text-strong", "--muted", "--border"}
    wanted |= {"--accent", "--accent-fg", "--accent-hover", "--accent-subtle", "--ring"}
    wanted |= {"--ok", "--warn", "--danger", "--info"}
    assert sorted(wanted - set(_aliases(light))) == []


@pytest.mark.parametrize(("half", "palette"), [(0, "kiro-light"), (1, "kiro-dark")])
def test_the_theme_defaults_are_the_dashboards_kiro_palette(half: int, palette: str) -> None:
    # Unthemed, the elements look like the dashboard's own stock theme.
    stock = _palette(palette)
    defaults = _aliases(_theme_blocks()[half])
    checked = 0
    for token, (_, default) in defaults.items():
        # An unset ring follows the accent, as in every stock palette.
        if token == "--ring":
            assert default == "var(--_accent)"
        elif token in stock:
            assert _same_colour(default, stock[token]), (palette, token, default, stock[token])
            checked += 1
    assert checked >= 15


def test_the_brand_accent_is_the_dashboards_code_byte_for_byte() -> None:
    # One accent formula: the elements run the dashboard's derivation, and
    # website/src/whiteLabel/brandAccentParity.test.ts pins the outputs equal.
    source = REPO / "website/src/whiteLabel/brandAccentCore.js"
    assert (STATIC / "brand-accent.js").read_bytes() == source.read_bytes()
    brand = (STATIC / "brand.js").read_text(encoding="utf-8")
    assert "from './brand-accent.js'" in brand
    theme = (STATIC / "theme.css").read_text(encoding="utf-8")
    for name in ("accent", "accent-fg", "accent-hover", "accent-subtle", "ring"):
        assert f"var(--_brand-{name}," in theme, name
