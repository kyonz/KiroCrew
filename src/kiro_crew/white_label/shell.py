"""Pre-boot Branding: the served SPA shell and PWA manifest, patched before any script runs.

The browser shows the tab title, the favicon, the toolbar colour and the installed
app's name before the dashboard has a token, so they cannot wait for the
authenticated branding read. While Branding is active the gateway rewrites them in
the static ``index.html`` and ``manifest.json`` it serves, and injects
``<meta name="kirocrew-product-name">`` so the SPA can name itself before i18n
starts, and ``<meta name="kirocrew-brand-accent">`` so it can paint the brand
accent before its first render.

What is written into the shell is operator configuration that is public by design
(the same class as ``/api/theme/boot``): never per-request, per-user or secret
state, so the shell stays identical for every caller, signed in or not. Every value
is HTML-escaped. While Branding is inactive both functions return their input
unchanged, so a stock install serves the bundle byte for byte.
"""

from __future__ import annotations

import html
import json
import logging
import re
from collections.abc import Callable
from typing import Any

from kiro_crew.config.sections_white_label import WhiteLabelConfig, white_label_to_dict
from kiro_crew.white_label.assets import parse_name
from kiro_crew.white_label.view import STOCK_PRODUCT_NAME, asset_path

logger = logging.getLogger(__name__)

#: The meta tag the SPA reads its runtime product name from.
PRODUCT_NAME_META = "kirocrew-product-name"
#: The meta tag the SPA reads the brand accent colour from before its first render.
BRAND_ACCENT_META = "kirocrew-brand-accent"

_TITLE_RE = re.compile(r"<title>[^<]*</title>", re.IGNORECASE)
_THEME_COLOR_RE = re.compile(r"<meta\s+name=\"theme-color\"[^>]*>", re.IGNORECASE)
_ICON_RE = re.compile(r"<link\s+rel=\"icon\"[^>]*>", re.IGNORECASE)
_APPLE_ICON_RE = re.compile(r"<link\s+rel=\"apple-touch-icon\"[^>]*>", re.IGNORECASE)
_HREF_RE = re.compile(r"href=\"([^\"]*)\"")
_HEAD_CLOSE_RE = re.compile(r"</head>", re.IGNORECASE)
_STOCK_ICON_LEAF = "logo.png"


def _attr(value: str) -> str:
    return html.escape(value, quote=True)


def _base_from_icon(shell: str) -> str:
    """The base path the build prefixed to its favicon (``/`` or ``/<mount>/``)."""
    tag = _ICON_RE.search(shell)
    href_match = _HREF_RE.search(tag.group(0)) if tag else None
    href = href_match.group(1) if href_match else ""
    if href.endswith(_STOCK_ICON_LEAF) and href.startswith("/"):
        return href[: -len(_STOCK_ICON_LEAF)]
    return "/"


def _replace_or_insert(shell: str, pattern: re.Pattern[str], tag: str) -> str:
    """Replace the first match of *pattern* with *tag*, or insert *tag* before ``</head>``."""
    if pattern.search(shell):
        return pattern.sub(lambda _m: tag, shell, count=1)
    return _HEAD_CLOSE_RE.sub(lambda _m: f"  {tag}\n</head>", shell, count=1)


def patch_index_html(shell: str, cfg: WhiteLabelConfig) -> str:
    """*shell* with *cfg*'s pre-boot Branding applied; *shell* itself when inactive."""
    if not cfg.active:
        return shell
    base = _base_from_icon(shell)
    out = shell
    if cfg.product_name:
        name = _attr(cfg.product_name)
        out = _replace_or_insert(out, _TITLE_RE, f"<title>{name}</title>")
        out = _HEAD_CLOSE_RE.sub(
            lambda _m: f'  <meta name="{PRODUCT_NAME_META}" content="{name}" />\n</head>',
            out,
            count=1,
        )
    if cfg.theme_color:
        out = _replace_or_insert(
            out,
            _THEME_COLOR_RE,
            f'<meta name="theme-color" content="{_attr(cfg.theme_color)}" />',
        )
        if cfg.brand_accent:
            color = _attr(cfg.theme_color)
            out = _HEAD_CLOSE_RE.sub(
                lambda _m: f'  <meta name="{BRAND_ACCENT_META}" content="{color}" />\n</head>',
                out,
                count=1,
            )
    icon_kind = "favicon" if asset_path(cfg, "favicon") else "logo"
    icon = asset_path(cfg, icon_kind)
    if icon:
        parsed = parse_name(icon_kind, getattr(cfg, icon_kind))
        assert parsed is not None  # asset_path answered, so the name parses
        out = _replace_or_insert(
            out,
            _ICON_RE,
            f'<link rel="icon" href="{_attr(base + icon)}" type="{_attr(parsed.content_type)}" />',
        )
    logo = asset_path(cfg, "logo")
    if logo and _APPLE_ICON_RE.search(out):
        out = _APPLE_ICON_RE.sub(
            lambda _m: f'<link rel="apple-touch-icon" href="{_attr(base + logo)}" />',
            out,
            count=1,
        )
    return out


def _rename(text: Any, name: str) -> Any:
    return text.replace(STOCK_PRODUCT_NAME, name) if isinstance(text, str) else text


def patch_manifest(manifest_text: str, cfg: WhiteLabelConfig) -> str:
    """*manifest_text* with *cfg*'s Branding applied; the input itself when inactive.

    The name, short name and theme colour are replaced, the description and
    screenshot labels are renamed, and an uploaded logo (else favicon) becomes the
    only icon, served at a path relative to the manifest so a sub-path mount keeps
    working. The screenshots show the stock icon, so they are dropped with it.
    A manifest that does not parse as an object is returned unchanged.
    """
    if not cfg.active:
        return manifest_text
    try:
        doc = json.loads(manifest_text)
    except ValueError:
        return manifest_text
    if not isinstance(doc, dict):
        return manifest_text
    if cfg.product_name:
        doc["name"] = cfg.product_name
        doc["short_name"] = cfg.short_name or cfg.product_name
        doc["description"] = _rename(doc.get("description"), cfg.product_name)
        screenshots = doc.get("screenshots")
        if isinstance(screenshots, list):
            for shot in screenshots:
                if isinstance(shot, dict):
                    shot["label"] = _rename(shot.get("label"), cfg.product_name)
    elif cfg.short_name:
        doc["short_name"] = cfg.short_name
    if cfg.theme_color:
        doc["theme_color"] = cfg.theme_color
    icon_kind = "logo" if asset_path(cfg, "logo") else "favicon"
    icon = asset_path(cfg, icon_kind)
    if icon:
        parsed = parse_name(icon_kind, getattr(cfg, icon_kind))
        assert parsed is not None  # asset_path answered, so the name parses
        doc["icons"] = [
            {"src": icon, "sizes": "any", "type": parsed.content_type, "purpose": "any"}
        ]
        doc.pop("screenshots", None)
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


#: One memo per document: (input identity, config key, patched output). The shell
#: handler serves the same cached bundle string on every request, so a repeat is a
#: comparison, not a re-patch.
_MEMO: dict[str, tuple[str, str, str]] = {}  # process-cache-ok: keyed by input and config


def _config_key(cfg: WhiteLabelConfig) -> str:
    return json.dumps(white_label_to_dict(cfg), sort_keys=True)


def _current_or_none() -> WhiteLabelConfig | None:
    from kiro_crew.white_label import current_config

    try:
        return current_config()
    except Exception:  # noqa: BLE001 (an unreadable config serves the stock shell)
        logger.warning("white label: could not read the config; serving the stock shell")
        return None


def _memoized(kind: str, text: str, patch: Callable[[str, WhiteLabelConfig], str]) -> str:
    cfg = _current_or_none()
    if cfg is None or not cfg.active:
        return text
    key = _config_key(cfg)
    memo = _MEMO.get(kind)
    if memo is not None and memo[0] is text and memo[1] == key:
        return memo[2]
    out = patch(text, cfg)
    _MEMO[kind] = (text, key, out)
    return out


def branded_index_html(shell: str) -> str:
    """The served shell under the Branding in force. Synchronous; run off the loop."""
    return _memoized("index", shell, patch_index_html)


def branded_manifest(manifest_text: str) -> str:
    """The served manifest under the Branding in force. Synchronous; run off the loop."""
    return _memoized("manifest", manifest_text, patch_manifest)


__all__ = [
    "BRAND_ACCENT_META",
    "PRODUCT_NAME_META",
    "branded_index_html",
    "branded_manifest",
    "patch_index_html",
    "patch_manifest",
]
