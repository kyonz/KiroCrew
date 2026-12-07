"""Private Shared Crews: the hosted portal and its embeddable Web Components.

The portal is plain ES modules and custom elements under ``static/``, with no
build step. ``install`` serves the component files under ``/portal/`` always, so
a console can embed them from a server with ``hosted_ui`` off, and the portal
page itself at ``/`` only when ``hosted_ui`` is on.

Files are served from a manifest read once at install: a request names a key in
that manifest or gets 404, so no request path ever reaches the filesystem.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from aiohttp import web

from kiro_crew.private_crews.context import ServerContext

STATIC_DIR = Path(__file__).resolve().parent / "static"
PREFIX = "/portal/"
SHELL_FILE = "index.html"

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
}

# Asset names carry no content hash, so a browser revalidates every load and
# gets a 304 for an unchanged file; a deploy is visible on the next reload.
CACHE_CONTROL = "no-cache"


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


def install(app: web.Application, ctx: ServerContext) -> None:
    """Serve ``/portal/<file>`` always, and the portal page at ``/`` with ``hosted_ui``."""
    manifest = build_manifest()
    components = {name: asset for name, asset in manifest.items() if name != SHELL_FILE}

    async def component_file(request: web.Request) -> web.Response:
        asset = components.get(request.match_info["path"])
        if asset is None:
            raise web.HTTPNotFound()
        return _respond(request, asset, cross_origin=True)

    app.router.add_get(PREFIX + "{path:.+}", component_file)

    if ctx.config.hosted_ui and SHELL_FILE in manifest:
        shell = manifest[SHELL_FILE]

        async def portal_page(request: web.Request) -> web.Response:
            return _respond(request, shell, cross_origin=False)

        app.router.add_get("/", portal_page)
