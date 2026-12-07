"""Route registration for Branding, the white-label half of Crew Anywhere.

The handlers live in ``kiro_crew.white_label.routes``. Registered after every
existing slice, so no Branding path can shadow an existing route. The asset routes
are literal paths, one per kind, so the public read's token-auth bypass and the LTS
gate's allowlist name exactly the routes that serve it.
"""

from __future__ import annotations

from aiohttp import web

from kiro_crew.white_label import routes as white_label_routes


def register(app: web.Application) -> None:
    """Register the Branding routes on *app*."""
    app.router.add_get("/api/white-label", white_label_routes.api_white_label)
    app.router.add_put("/api/white-label", white_label_routes.api_white_label)
    app.router.add_get("/api/white-label/assets/logo", white_label_routes.api_white_label_asset)
    app.router.add_put("/api/white-label/assets/logo", white_label_routes.api_white_label_asset)
    app.router.add_delete("/api/white-label/assets/logo", white_label_routes.api_white_label_asset)
    app.router.add_get("/api/white-label/assets/favicon", white_label_routes.api_white_label_asset)
    app.router.add_put("/api/white-label/assets/favicon", white_label_routes.api_white_label_asset)
    app.router.add_delete(
        "/api/white-label/assets/favicon", white_label_routes.api_white_label_asset
    )
