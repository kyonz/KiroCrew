"""Private Shared Crews: the hosted portal page and the embeddable Web Components.

Two things are served here:

* **The portal page.** The Kiro Crew web app's second Vite entry,
  ``private-crews.html``, built into ``kiro_crew/static/dist`` beside the
  dashboard's own ``index.html`` and sharing its hashed ``/assets`` chunks. With
  ``hosted_ui`` on, ``install`` answers ``/`` and every portal address
  (:data:`SPA_PATHS`) with that page, the organization's product name written
  into it, and serves the build's ``/assets``, ``/fonts`` and icons. With no
  build on disk the page is a short plain notice saying to build the frontend.
* **The components.** Plain ES modules and custom elements under ``static/``,
  with no build step, at ``/portal/<file>`` always, so a console can embed them
  from a server with ``hosted_ui`` off. They are served from a manifest read
  once at install: a request names a key in that manifest or gets 404.

Build files are resolved per request inside the build directory, so a rebuild is
visible on the next load and no request path leaves the directory.
"""

from __future__ import annotations

import hashlib
import html
import re
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Awaitable, Callable, Optional
from urllib.parse import urlsplit

from aiohttp import web

from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_crews.server import frame_ancestors

STATIC_DIR = Path(__file__).resolve().parent / "static"
PREFIX = "/portal/"
#: The web app's build output; ``static/dist`` is a link on a source checkout.
DIST_DIR = Path(__file__).resolve().parent.parent.parent / "static" / "dist"
#: The portal's page in that build: the web app's second Vite entry.
ENTRY = "private-crews.html"
#: The packaged product logo, the page's favicon.
LOGO_FILE = Path(__file__).resolve().parent.parent.parent / "static" / "kirocrew-logo.png"

#: The addresses the portal page answers; the app routes among them in the
#: browser. ``{tail}`` addresses are the Crew pages and the admin sections.
SPA_PATHS = (
    "/",
    "/sign-in",
    "/setup",
    "/set-password",
    "/crews",
    "/crews/{tail:.+}",
    "/keys",
    "/admin",
    "/admin/{tail:.+}",
)

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
}

# Component names carry no content hash, so a browser revalidates every load
# and gets a 304 for an unchanged file; a deploy is visible on the next reload.
CACHE_CONTROL = "no-cache"
#: Build chunks carry a content hash in their name, so they never change.
IMMUTABLE = "public, max-age=31536000, immutable"

BUILD_MISSING_PAGE = (
    '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
    "<title>Private Shared Crews</title></head><body>"
    "<h1>The portal is not built</h1>"
    "<p>This server serves the Kiro Crew web app's portal page, and no build of it "
    "was found. Build the frontend (<code>cd website &amp;&amp; npm run build</code>) "
    "or install a packaged release, then reload.</p>"
    "<p>The API at <code>/api/v1</code> and the components at "
    "<code>/portal/embed.js</code> work without it.</p></body></html>\n"
)

_PRODUCT_META = re.compile(r'(<meta\s+name="kirocrew-product-name"\s+content=")[^"]*(")')
_TITLE = re.compile(r"<title>[^<]*</title>")


@dataclass(frozen=True)
class Asset:
    body: bytes
    content_type: str
    etag: str


def build_manifest(root: Path = STATIC_DIR) -> dict[str, Asset]:
    """Every servable file under ``root``, keyed by its POSIX path relative to it.

    Only regular files with a known suffix are listed; a symlink is skipped so a
    link planted in the package cannot point the server outside it.
    """
    manifest: dict[str, Asset] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        content_type = CONTENT_TYPES.get(path.suffix)
        if content_type is None:
            continue
        body = path.read_bytes()
        etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
        manifest[path.relative_to(root).as_posix()] = Asset(body, content_type, etag)
    return manifest


def _respond(request: web.Request, asset: Asset, *, cross_origin: bool) -> web.Response:
    headers = {
        "Cache-Control": CACHE_CONTROL,
        "ETag": asset.etag,
        "X-Content-Type-Options": "nosniff",
    }
    if cross_origin:
        # Module scripts load in CORS mode, so a console on another origin can
        # import the components only with this. The files are public code.
        headers["Access-Control-Allow-Origin"] = "*"
        headers["Cross-Origin-Resource-Policy"] = "cross-origin"
    if asset.etag in request.headers.get("If-None-Match", ""):
        return web.Response(status=304, headers=headers)
    headers["Content-Type"] = asset.content_type
    return web.Response(body=asset.body, headers=headers)


# -- the portal page -------------------------------------------------------------------


def resolve_build_file(dist_dir: Path, subdir: str, tail: str) -> Optional[Path]:
    """The file ``tail`` names under ``dist_dir/subdir``, or ``None``.

    Resolved per request, confined like aiohttp's static handler with
    ``follow_symlinks=False``: the resolved file must sit inside the resolved
    directory, so ``..`` and a link that points out of the build answer ``None``,
    and an absolute, drive or UNC tail is refused before any filesystem call.
    """
    if tail.startswith(("/", "\\")) or PureWindowsPath(tail).anchor:
        return None
    try:
        root = (dist_dir / subdir).resolve(strict=True)
        path = (root / tail).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None
    if root not in path.parents or not path.is_file():
        return None
    return path


def page_policy(ctx: ServerContext) -> str:
    """The portal page's Content-Security-Policy.

    Scripts and connections stay same-origin with no inline script. Styles allow
    inline: the app's motion and overlay libraries set element styles and may
    insert a ``<style>`` element. Images allow ``blob:`` for pasted pictures and
    the organization's ``https`` logo host.
    """
    images = "'self' data: blob:"
    logo = ctx.config.branding.logo_url
    if logo.startswith("https://"):
        images += f" https://{urlsplit(logo).netloc}"
    return (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        f"img-src {images}; font-src 'self' data:; connect-src 'self'; "
        "object-src 'none'; base-uri 'self'; form-action 'self'; "
        f"frame-ancestors {frame_ancestors(ctx.config)}"
    )


def _set_meta(page: str, name: str, value: str) -> str:
    pattern = re.compile(r'(<meta\s+name="' + re.escape(name) + r'"\s+content=")[^"]*(")')
    escaped = html.escape(value, quote=True)
    return pattern.sub(lambda m: m.group(1) + escaped + m.group(2), page, count=1)


def render_page(
    template: str, product_name: str, *, accent: str = "", mascot: bool = True, logo: str = ""
) -> str:
    """``template`` with the organization's branding written into its metas and title.

    The accent, the mascot switch and the logo ride in the page so the boot
    screen draws them before ``GET /api/v1/info`` answers: an organization that
    turned the ghosts off never sees one flash on load.
    """
    escaped = html.escape(product_name, quote=True)
    page = _PRODUCT_META.sub(lambda m: m.group(1) + escaped + m.group(2), template, count=1)
    page = _set_meta(page, "kirocrew-brand-accent", accent)
    page = _set_meta(page, "kirocrew-mascot", "on" if mascot else "off")
    page = _set_meta(page, "kirocrew-logo", logo)
    return _TITLE.sub(lambda _m: f"<title>{escaped}</title>", page, count=1)


def _page_handler(
    ctx: ServerContext, dist_dir: Path
) -> Callable[[web.Request], Awaitable[web.Response]]:
    async def portal_page(_request: web.Request) -> web.Response:
        headers = {
            "Cache-Control": CACHE_CONTROL,
            "Content-Security-Policy": page_policy(ctx),
            "X-Content-Type-Options": "nosniff",
        }
        entry = resolve_build_file(dist_dir, "", ENTRY)
        if entry is None:
            return web.Response(
                text=BUILD_MISSING_PAGE,
                content_type="text/html",
                charset="utf-8",
                headers=headers,
            )
        template = entry.read_text(encoding="utf-8")
        branding = ctx.config.branding
        body = render_page(
            template,
            branding.product_name,
            accent=branding.accent_color,
            mascot=branding.mascot,
            logo=branding.logo_url,
        )
        return web.Response(text=body, content_type="text/html", charset="utf-8", headers=headers)

    return portal_page


def _build_file_handler(
    dist_dir: Path, subdir: str, cache_control: str
) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
    async def build_file(request: web.Request) -> web.StreamResponse:
        path = resolve_build_file(dist_dir, subdir, request.match_info["tail"])
        if path is None:
            raise web.HTTPNotFound()
        return web.FileResponse(
            path,
            headers={"Cache-Control": cache_control, "X-Content-Type-Options": "nosniff"},
        )

    return build_file


def _fixed_file_handler(
    path: Path, dist_dir: Optional[Path] = None
) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
    async def fixed_file(_request: web.Request) -> web.StreamResponse:
        found = resolve_build_file(dist_dir, "", path.name) if dist_dir else path
        if found is None or not found.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(
            found, headers={"Cache-Control": CACHE_CONTROL, "X-Content-Type-Options": "nosniff"}
        )

    return fixed_file


def install_page(app: web.Application, ctx: ServerContext, dist_dir: Path = DIST_DIR) -> None:
    """Serve the portal page at :data:`SPA_PATHS` and the build files it loads."""
    page = _page_handler(ctx, dist_dir)
    for path in SPA_PATHS:
        app.router.add_get(path, page)
    app.router.add_get("/assets/{tail:.+}", _build_file_handler(dist_dir, "assets", IMMUTABLE))
    app.router.add_get("/fonts/{tail:.+}", _build_file_handler(dist_dir, "fonts", CACHE_CONTROL))
    for icon in ("icon-192.png", "icon-512.png"):
        app.router.add_get("/" + icon, _fixed_file_handler(Path(icon), dist_dir))
    app.router.add_get("/logo.png", _fixed_file_handler(LOGO_FILE))


def install(app: web.Application, ctx: ServerContext) -> None:
    """Serve ``/portal/<file>`` always, and the portal page with ``hosted_ui``."""
    components = build_manifest()

    async def component_file(request: web.Request) -> web.Response:
        asset = components.get(request.match_info["path"])
        if asset is None:
            raise web.HTTPNotFound()
        return _respond(request, asset, cross_origin=True)

    app.router.add_get(PREFIX + "{path:.+}", component_file)

    if ctx.config.hosted_ui:
        install_page(app, ctx)
