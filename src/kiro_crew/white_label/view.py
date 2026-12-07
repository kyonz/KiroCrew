"""What the dashboard is told about Branding: the payloads the routes answer with.

Pure functions of a :class:`WhiteLabelConfig`. An asset URL is
``/api/white-label/assets/<kind>?v=<hash>``, where the hash is the one the stored
file name carries, so building a payload reads no file.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.config.sections_white_label import (
    WHITE_LABEL_ASSET_KINDS,
    WhiteLabelConfig,
    white_label_to_dict,
)
from kiro_crew.white_label.assets import parse_name

#: The stock product name, for a reader with nothing configured.
STOCK_PRODUCT_NAME = "Kiro Crew"
#: Where an asset is served, without the leading slash: the shell and the manifest
#: resolve it against the dashboard's base path.
ASSET_ROUTE = "api/white-label/assets"


def asset_path(cfg: WhiteLabelConfig, kind: str) -> str:
    """``api/white-label/assets/<kind>?v=<hash>`` for a configured asset, else ``""``."""
    parsed = parse_name(kind, getattr(cfg, kind))
    if parsed is None:
        return ""
    return f"{ASSET_ROUTE}/{kind}?v={parsed.version}"


def asset_url(cfg: WhiteLabelConfig, kind: str) -> str:
    """The root-relative URL of a configured asset, else ``""``."""
    path = asset_path(cfg, kind)
    return f"/{path}" if path else ""


def branding_payload(cfg: WhiteLabelConfig) -> dict[str, Any]:
    """The ``white_label`` object of ``GET /api/dashboard/branding``."""
    return {
        "active": cfg.active,
        "product_name": cfg.product_name,
        "short_name": cfg.short_name,
        "logo_url": asset_url(cfg, "logo"),
        "favicon_url": asset_url(cfg, "favicon"),
        "theme_color": cfg.theme_color,
        "brand_accent": cfg.brand_accent,
        "lock_theme": cfg.lock_theme,
        "hidden_surfaces": list(cfg.hidden_surfaces),
        "support_url": cfg.support_url,
        "show_powered_by": cfg.show_powered_by,
        "managed": bool(cfg.managed_fields),
        "managed_fields": list(cfg.managed_fields),
    }


def admin_payload(cfg: WhiteLabelConfig, sizes: dict[str, int | None]) -> dict[str, Any]:
    """``GET /api/white-label``: every field, and each stored asset or ``None``.

    *sizes* maps each asset kind to its stored size, ``None`` when the file the
    config names is not there (the asset then reads as unset).
    """
    assets: dict[str, dict[str, Any] | None] = {}
    for kind in WHITE_LABEL_ASSET_KINDS:
        parsed = parse_name(kind, getattr(cfg, kind))
        size = sizes.get(kind)
        assets[kind] = (
            None
            if parsed is None or size is None
            else {"url": asset_url(cfg, kind), "bytes": size, "content_type": parsed.content_type}
        )
    return {"config": white_label_to_dict(cfg), "assets": assets}


def display_name(cfg: WhiteLabelConfig) -> str:
    """The product name the dashboard shows: the configured one, else the stock one."""
    return cfg.product_name or STOCK_PRODUCT_NAME


__all__ = [
    "ASSET_ROUTE",
    "STOCK_PRODUCT_NAME",
    "admin_payload",
    "asset_path",
    "asset_url",
    "branding_payload",
    "display_name",
]
