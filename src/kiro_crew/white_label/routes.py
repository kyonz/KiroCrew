"""The Branding HTTP routes: the owner's config and asset writes, and the public asset read.

- ``GET``/``PUT /api/white-label`` (owner): read, or partially update, the editable
  ``dashboard.white_label`` fields. A body that breaks a rule is refused whole
  (400 ``{"error", "field", "code": "invalid_field"}``) and writes nothing.
- ``PUT``/``DELETE /api/white-label/assets/{kind}`` (owner): store or clear the logo
  or favicon. The body is the raw image; its type is sniffed from its bytes.
- ``GET /api/white-label/assets/{kind}`` (no sign-in): the stored image, so the
  shell's favicon and the sign-in screen can show it before a token exists.

Every write goes through ``update_config_locked`` under both config locks
(``run_config_write``) and runs one live-config cycle before answering, so the
branding read and the served shell reflect it at once.

A field the organization manages for a hosted Crew (``managed_fields``, written by
``kirocrew private-crews join``) is refused whole, before anything is written:
409 ``{"error", "field", "code": "white_label_managed"}``. The organization's value
would win again at the next start, so a local edit is never silently undone.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from aiohttp import web

from kiro_crew.config.sections_white_label import (
    WHITE_LABEL_ASSET_KINDS,
    WhiteLabelConfig,
    WhiteLabelFieldError,
    validate_white_label_patch,
)
from kiro_crew.white_label import assets
from kiro_crew.white_label.view import admin_payload

logger = logging.getLogger(__name__)

#: Cache policy for an asset requested at its current version: the URL is the
#: version, so it never changes.
IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"
#: Cache policy for an asset requested without its current version.
REVALIDATE_CACHE_CONTROL = "no-cache"
#: The asset response's own policy: an image needs no script, style or frame.
ASSET_CSP = "default-src 'none'; sandbox"
_READ_CHUNK = 64 * 1024


def _field_error(exc: WhiteLabelFieldError) -> web.Response:
    return web.json_response(
        {"error": str(exc), "field": exc.field, "code": "invalid_field"}, status=400
    )


def _managed_refusal(fields: Any) -> web.Response | None:
    """409 for the first of *fields* the organization manages, else ``None``.

    An unreadable config manages nothing here: the write then reports it itself.
    """
    try:
        managed = set(_load_white_label().managed_fields)
    except Exception:  # noqa: BLE001 (the write that follows answers config_unreadable)
        return None
    for name in fields:
        if name in managed:
            return web.json_response(
                {
                    "error": f"{name} is managed by your organization",
                    "field": name,
                    "code": "white_label_managed",
                },
                status=409,
            )
    return None


def _load_white_label() -> WhiteLabelConfig:
    from kiro_crew.config.loader import KiroCrewConfig

    return KiroCrewConfig.load().dashboard.white_label


def _admin_snapshot() -> dict[str, Any]:
    """``GET /api/white-label``'s body from a fresh load. Synchronous file I/O."""
    cfg = _load_white_label()
    sizes = {kind: assets.asset_size(kind, getattr(cfg, kind)) for kind in WHITE_LABEL_ASSET_KINDS}
    return admin_payload(cfg, sizes)


def _set_fields(updates: dict[str, Any]) -> Callable[[dict], dict | None]:
    """A ``update_config_locked`` mutator writing *updates* into ``dashboard.white_label``.

    Returns ``None`` (no write) when every value is already stored as given.
    """
    from kiro_crew.config.loader import coerce_dict_section

    def mutate(doc: dict) -> dict | None:
        section = coerce_dict_section(coerce_dict_section(doc, "dashboard"), "white_label")
        changed = False
        for key, value in updates.items():
            current = section.get(key)
            if key in section and current == value and type(current) is type(value):
                continue
            section[key] = value
            changed = True
        return doc if changed else None

    return mutate


def _write_fields(updates: dict[str, Any]) -> None:
    """Write *updates* into ``dashboard.white_label`` under the config file lock."""
    from kiro_crew.config import loader

    loader.update_config_locked(loader.config_path(), mutate=_set_fields(updates))


def _store_asset(kind: str, data: bytes) -> None:
    """Store *data* as *kind*, point the config at it, and drop the files it replaced."""
    stored = assets.write_asset(kind, data)
    try:
        _write_fields({kind: stored.name})
    except BaseException:
        # The config still names what it named before; keep that file, drop ours.
        assets.remove_other_assets(kind, keep=_load_white_label_name(kind))
        raise
    assets.remove_other_assets(kind, keep=stored.name)


def _load_white_label_name(kind: str) -> str:
    try:
        return str(getattr(_load_white_label(), kind))
    except Exception:  # noqa: BLE001 (cleanup must not mask the write's own error)
        logger.warning("white label: could not read the config after a failed write")
        return ""


def _clear_asset(kind: str) -> None:
    _write_fields({kind: ""})
    assets.remove_other_assets(kind, keep="")


async def _run_write(fn: Callable[..., Any], *args: Any) -> web.Response | None:
    """Run a blocking config writer under both locks; a coded error response or ``None``."""
    from kiro_crew.config.loader import ConfigReadError, ConfigWriteRefused
    from kiro_crew.dashboard.chat_utils_awaits import run_config_write
    from kiro_crew.dashboard.handlers.core import _hot_apply_after_write

    try:
        await run_config_write(fn, *args)
    except assets.AssetRefused as exc:
        status = 413 if exc.code == "asset_too_large" else 415
        return web.json_response({"error": str(exc), "code": exc.code}, status=status)
    except ConfigReadError:
        logger.warning("white label: config.json is unreadable", exc_info=True)
        return web.json_response(
            {"error": "failed to read config file", "code": "config_unreadable"}, status=500
        )
    except ConfigWriteRefused as exc:
        return web.json_response({"error": str(exc), "code": exc.code}, status=409)
    except OSError:
        logger.warning("white label: write failed", exc_info=True)
        return web.json_response(
            {"error": "failed to write config file", "code": "config_write_failed"}, status=500
        )
    await _hot_apply_after_write()
    return None


async def _owner(request: web.Request, operation: str) -> web.Response | None:
    from kiro_crew.dashboard.handlers._shared_access import require_owner_dashboard_request

    return await require_owner_dashboard_request(request, operation)


async def api_white_label(request: web.Request) -> web.Response:
    """GET/PUT /api/white-label -- the owner's Branding settings."""
    operation = "white_label.read" if request.method == "GET" else "white_label.write"
    denied = await _owner(request, operation)
    if denied is not None:
        return denied
    if request.method == "PUT":
        try:
            body = await request.json()
        except (LookupError, RecursionError, ValueError):
            return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
        try:
            updates = validate_white_label_patch(body)
        except WhiteLabelFieldError as exc:
            return _field_error(exc)
        managed = await asyncio.to_thread(_managed_refusal, updates)
        if managed is not None:
            return managed
        if updates:
            failed = await _run_write(_write_fields, updates)
            if failed is not None:
                return failed
    return web.json_response(await asyncio.to_thread(_admin_snapshot))


async def _read_body(request: web.Request) -> bytes | None:
    """The raw request body, or ``None`` once it passes :data:`assets.MAX_ASSET_BYTES`."""
    limit = assets.MAX_ASSET_BYTES
    if request.content_length is not None and request.content_length > limit:
        return None
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await request.content.read(_READ_CHUNK)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


async def api_white_label_asset(request: web.Request) -> web.StreamResponse:
    """GET/PUT/DELETE /api/white-label/assets/{logo,favicon}; the kind is the last segment."""
    kind = request.path.rsplit("/", 1)[-1]
    if kind not in WHITE_LABEL_ASSET_KINDS:
        raise web.HTTPNotFound()
    if request.method in ("GET", "HEAD"):
        return await _serve_asset(request, kind)
    denied = await _owner(request, "white_label.write")
    if denied is not None:
        return denied
    managed = await asyncio.to_thread(_managed_refusal, (kind,))
    if managed is not None:
        return managed
    if request.method == "PUT":
        data = await _read_body(request)
        if data is None:
            return web.json_response(
                {
                    "error": f"the file is larger than {assets.MAX_ASSET_BYTES} bytes",
                    "code": "asset_too_large",
                },
                status=413,
            )
        failed = await _run_write(_store_asset, kind, data)
    else:
        failed = await _run_write(_clear_asset, kind)
    if failed is not None:
        return failed
    return web.json_response(await asyncio.to_thread(_admin_snapshot))


def _read_current(kind: str) -> tuple[assets.StoredAsset, bytes] | None:
    from kiro_crew.white_label import current_config

    return assets.read_asset(kind, getattr(current_config(), kind))


async def _serve_asset(request: web.Request, kind: str) -> web.StreamResponse:
    found = await asyncio.to_thread(_read_current, kind)
    if found is None:
        raise web.HTTPNotFound()
    stored, data = found
    etag = f'"{stored.version}"'
    headers = {
        "Cache-Control": (
            IMMUTABLE_CACHE_CONTROL
            if request.query.get("v") == stored.version
            else REVALIDATE_CACHE_CONTROL
        ),
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": ASSET_CSP,
    }
    if request.headers.get("If-None-Match") == etag:
        return web.Response(status=304, headers=headers)
    return web.Response(body=data, content_type=stored.content_type, headers=headers)


__all__ = [
    "ASSET_CSP",
    "IMMUTABLE_CACHE_CONTROL",
    "REVALIDATE_CACHE_CONTROL",
    "api_white_label",
    "api_white_label_asset",
]
