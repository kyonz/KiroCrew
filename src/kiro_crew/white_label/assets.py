"""The Branding asset store: the uploaded logo and favicon under ``<data home>/white_label/``.

An upload is sniffed by its magic bytes (never by the Content-Type a client sends),
capped at :data:`MAX_ASSET_BYTES`, and stored under a content-addressed name
``<kind>-<sha256[:12]>.<ext>`` with an atomic write. The name is what
``dashboard.white_label.<kind>`` records, so it doubles as the asset's cache version
(``?v=<hash>``). SVG is refused outright: it is a document that can carry script,
and this route is served without authentication.

The directory is sealed read-only inside the agent sandbox
(``sandbox_leaves._CREW_READONLY_LEAVES``): the gateway is the only writer, and the
files are shown to every visitor before sign-in.

Synchronous file I/O throughout; async callers run these in a worker thread.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path

from kiro_crew.atomic_write import atomic_write, read_bytes_with_retry
from kiro_crew.config.sections_white_label import ASSET_FILE_RE, WHITE_LABEL_ASSET_KINDS

logger = logging.getLogger(__name__)

#: The largest asset accepted, in bytes.
MAX_ASSET_BYTES = 1024 * 1024
#: The asset directory's name under the data home.
ASSET_DIR_NAME = "white_label"

#: Sniffed format -> (stored extension, Content-Type).
_FORMATS: dict[str, tuple[str, str]] = {
    "png": ("png", "image/png"),
    "jpeg": ("jpg", "image/jpeg"),
    "webp": ("webp", "image/webp"),
    "ico": ("ico", "image/x-icon"),
}
#: Stored extension -> Content-Type.
CONTENT_TYPE_BY_EXT: dict[str, str] = {ext: ctype for ext, ctype in _FORMATS.values()}


class AssetRefused(ValueError):
    """An upload this store will not keep, with a machine-readable ``code``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class StoredAsset:
    """One asset as stored: its file name, version hash, Content-Type and size."""

    name: str
    version: str
    content_type: str
    size: int


def asset_dir() -> Path:
    """``<data home>/white_label``."""
    from kiro_crew.config.paths import config_dir

    return config_dir() / ASSET_DIR_NAME


def sniff_format(data: bytes) -> str | None:
    """The image format *data* starts with, or ``None`` for anything else."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    # ICONDIR: reserved 0, type 1 (icon), then a non-zero image count.
    if len(data) >= 6 and data[:4] == b"\x00\x00\x01\x00" and data[4:6] != b"\x00\x00":
        return "ico"
    return None


def _looks_like_svg(data: bytes) -> bool:
    head = data[:1024].lstrip().lower()
    return head.startswith(b"<?xml") or head.startswith(b"<svg") or b"<svg" in head


def check_upload(data: bytes) -> str:
    """The sniffed format of an upload, or :class:`AssetRefused`."""
    if len(data) > MAX_ASSET_BYTES:
        raise AssetRefused("asset_too_large", f"the file is larger than {MAX_ASSET_BYTES} bytes")
    if not data:
        raise AssetRefused("asset_empty", "the file is empty")
    fmt = sniff_format(data)
    if fmt is None:
        if _looks_like_svg(data):
            raise AssetRefused("asset_svg_refused", "SVG images are not accepted")
        raise AssetRefused(
            "asset_unsupported_type", "the file must be a PNG, JPEG, WebP or ICO image"
        )
    return fmt


def stored_name(kind: str, data: bytes, fmt: str) -> str:
    """The content-addressed file name for *data* of *kind*."""
    digest = hashlib.sha256(data).hexdigest()[:12]
    return f"{kind}-{digest}.{_FORMATS[fmt][0]}"


def parse_name(kind: str, name: str) -> StoredAsset | None:
    """The version and Content-Type a stored *name* of *kind* carries, without its size."""
    match = ASSET_FILE_RE.fullmatch(name or "")
    if match is None or match.group(1) != kind:
        return None
    return StoredAsset(
        name=name,
        version=match.group(2),
        content_type=CONTENT_TYPE_BY_EXT[match.group(3)],
        size=0,
    )


def write_asset(kind: str, data: bytes) -> StoredAsset:
    """Check and store *data* as *kind*; returns what was stored. Raises :class:`AssetRefused`."""
    if kind not in WHITE_LABEL_ASSET_KINDS:
        raise AssetRefused("unknown_asset_kind", f"unknown asset kind {kind}")
    fmt = check_upload(data)
    name = stored_name(kind, data, fmt)
    atomic_write(asset_dir() / name, data, fsync=True)
    parsed = parse_name(kind, name)
    assert parsed is not None  # stored_name always yields a parseable name
    return StoredAsset(parsed.name, parsed.version, parsed.content_type, len(data))


def read_asset(kind: str, name: str) -> tuple[StoredAsset, bytes] | None:
    """The stored asset *name* of *kind* and its bytes, or ``None``.

    ``None`` when the name is not one this store writes, the file is missing or
    over the cap, or its bytes do not sniff as the format its name records: the
    directory is the gateway's, but a file there is only served as what it is.
    """
    parsed = parse_name(kind, name)
    if parsed is None:
        return None
    try:
        data = read_bytes_with_retry(asset_dir() / name, max_bytes=MAX_ASSET_BYTES + 1)
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        return None
    except OSError:
        logger.warning("white label: could not read %s", name, exc_info=True)
        return None
    fmt = sniff_format(data)
    if len(data) > MAX_ASSET_BYTES or fmt is None:
        return None
    if _FORMATS[fmt][1] != parsed.content_type:
        return None
    return StoredAsset(parsed.name, parsed.version, parsed.content_type, len(data)), data


def asset_size(kind: str, name: str) -> int | None:
    """The stored size of asset *name* of *kind*, or ``None`` when it is not there."""
    if parse_name(kind, name) is None:
        return None
    try:
        path = asset_dir() / name
        return path.stat().st_size if path.is_file() else None
    except OSError:
        return None


def remove_other_assets(kind: str, keep: str) -> None:
    """Delete every stored file of *kind* except *keep* (``""`` keeps none).

    Only names this store writes are touched; anything else in the directory is
    left alone. A file that cannot be removed is logged and left for the next
    upload to retry.
    """
    directory = asset_dir()
    try:
        entries = list(directory.iterdir())
    except FileNotFoundError:
        return
    except OSError:
        logger.warning("white label: could not list %s", directory, exc_info=True)
        return
    for entry in entries:
        if entry.name == keep or parse_name(kind, entry.name) is None:
            continue
        try:
            entry.unlink()
        except FileNotFoundError:
            continue
        except OSError:
            logger.warning("white label: could not remove %s", entry, exc_info=True)


def current_image(kinds: tuple[str, ...]) -> tuple[StoredAsset, bytes] | None:
    """The first of *kinds* the config in force names and the store can serve.

    For ``/logo.png`` and ``/favicon.ico``. Synchronous; ``None`` when none is
    set or the config cannot be read (the caller then serves the stock image).
    """
    from kiro_crew.white_label import current_config

    try:
        cfg = current_config()
    except Exception:  # noqa: BLE001 (an unreadable config serves the stock image)
        logger.warning("white label: could not read the config; serving the stock image")
        return None
    for kind in kinds:
        name = getattr(cfg, kind)
        if name:
            found = read_asset(kind, name)
            if found is not None:
                return found
    return None


__all__ = [
    "current_image",
    "ASSET_DIR_NAME",
    "CONTENT_TYPE_BY_EXT",
    "MAX_ASSET_BYTES",
    "AssetRefused",
    "StoredAsset",
    "asset_dir",
    "asset_size",
    "check_upload",
    "parse_name",
    "read_asset",
    "remove_other_assets",
    "sniff_format",
    "stored_name",
    "write_asset",
]
