"""What ``kirocrew private-crews join`` takes from the server on every start.

Two things, each from the least-privileged place that carries it:

* **Branding.** The organization's look comes from the server's public
  ``GET /api/v1/info``: cosmetic fields only, the same answer the portal's sign-in
  page reads. :func:`prepare_branding` maps it onto the Crew's
  ``dashboard.white_label`` (``accent_color`` becomes ``theme_color``, the stock
  product name becomes no name) and fetches the logo, which then goes through the
  white-label asset store's own checks (sniffed, capped, never SVG). Every field
  the answer carries is listed in ``managed_fields``: the organization's value
  wins, and Settings > Branding shows it read-only.
* **Embedding.** Which consoles may frame the Crew is an access decision, so it is
  never in the public answer. It arrives in the launch contract
  (``KIROCREW_PRIVATE_CREWS_EMBED_ORIGINS``), delivered only to the organization's
  own sandbox; :func:`embedding_origins` re-checks each origin with the Crew's own
  rule (``kiro_crew.embedding.origins``), so a bad value can only narrow.

Read on every start, so an organization's rename or a removed console reaches every
hosted Crew at its next restart. Nothing here stops a Crew from starting: a server
that cannot be read, or a logo that cannot be fetched, leaves what the Crew already
has and logs why.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional
from urllib.parse import urlsplit

from kiro_crew.config.sections_white_label import (
    WhiteLabelFieldError,
    check_white_label_field,
)
from kiro_crew.embedding.origins import MAX_ORIGINS, OriginError, normalize_origin
from kiro_crew.private_crews.config import DEFAULT_PRODUCT_NAME
from kiro_crew.private_crews.sandboxes.base import ENV_EMBED_ORIGINS

logger = logging.getLogger(__name__)

INFO_PATH = "/api/v1/info"
#: The largest ``/api/v1/info`` answer read.
INFO_MAX_BYTES = 64 * 1024
FETCH_TIMEOUT_SECONDS = 10.0

#: ``info`` key -> ``dashboard.white_label`` field, for the fields copied as they are.
_COPIED_FIELDS: dict[str, str] = {
    "short_name": "short_name",
    "brand_accent": "brand_accent",
    "lock_theme": "lock_theme",
    "hidden_surfaces": "hidden_surfaces",
    "support_url": "support_url",
    "show_powered_by": "show_powered_by",
}
#: What an ``info`` ``null`` means for each field: its stock value.
_EMPTY: dict[str, Any] = {
    "product_name": "",
    "short_name": "",
    "theme_color": "",
    "brand_accent": True,
    "lock_theme": False,
    "hidden_surfaces": [],
    "support_url": "",
    "show_powered_by": True,
}

#: Fetches a URL; answers its body, at most the given bytes. Raises on any failure.
Fetch = Callable[[str, int], bytes]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def http_get(url: str, limit: int) -> bytes:
    """GET *url* (no redirects, bounded in time); the body, refused past *limit* bytes."""
    opener = urllib.request.build_opener(_NoRedirect())
    request = urllib.request.Request(url, headers={"Accept": "application/json, image/*"})
    with opener.open(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
        if response.status != 200:
            raise ValueError(f"{urlsplit(url).path} answered {response.status}")
        body = bytes(response.read(limit + 1))
    if len(body) > limit:
        raise ValueError(f"{urlsplit(url).path} is larger than {limit} bytes")
    return body


@dataclass(frozen=True)
class BrandingSeed:
    """The white-label values the server's ``info`` names, and the logo to fetch."""

    #: Validated ``dashboard.white_label`` values, without ``logo``.
    fields: dict[str, Any] = field(default_factory=dict)
    #: Every field the organization manages, ``logo`` included when it names one.
    managed: list[str] = field(default_factory=list)
    #: The absolute logo URL to fetch; ``""`` with ``logo`` managed clears it.
    logo_url: str = ""


def _logo_source(value: object, server_url: str) -> Optional[str]:
    """The URL to fetch a logo from, ``""`` for none, ``None`` for one not allowed.

    A path on the server, or an ``https`` URL. Plain ``http`` only on the server's
    own origin, which ``join`` already accepted (a loopback dev server).
    """
    if value is None or value == "":
        return ""
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 for c in value):
        return None
    if value.startswith("/") and not value.startswith("//"):
        return server_url + value
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if parts.username is not None or not parts.hostname:
        return None
    if parts.scheme == "https":
        return value
    origin = f"{parts.scheme}://{parts.netloc}".lower()
    return value if origin == server_url.lower() else None


def branding_from_info(info: Mapping[str, Any], server_url: str) -> BrandingSeed:
    """Map the server's ``info`` answer onto ``dashboard.white_label``.

    A field the answer leaves out (an older server) is neither written nor managed.
    A value the Crew's own rule refuses is skipped with a warning, and stays the
    owner's, so a server-side typo never blanks a Crew's look.
    """
    raw: dict[str, Any] = {}
    if "product_name" in info:
        name = info["product_name"]
        raw["product_name"] = "" if name in (None, DEFAULT_PRODUCT_NAME) else name
    if "accent_color" in info:
        accent = info["accent_color"]
        raw["theme_color"] = accent.lower() if isinstance(accent, str) else accent
    for key, name in _COPIED_FIELDS.items():
        if key in info:
            raw[name] = info[key]
    fields: dict[str, Any] = {}
    for name, value in raw.items():
        try:
            fields[name] = check_white_label_field(name, _EMPTY[name] if value is None else value)
        except WhiteLabelFieldError as exc:
            logger.warning("private crews join: the server's %s is not used (%s)", name, exc)
    managed = list(fields)
    logo_url = ""
    if "logo_url" in info:
        source = _logo_source(info["logo_url"], server_url)
        if source is None:
            logger.warning("private crews join: the server's logo_url is not used")
        else:
            logo_url = source
            managed.append("logo")
    return BrandingSeed(fields=fields, managed=managed, logo_url=logo_url)


def fetch_info(server_url: str, fetch: Fetch = http_get) -> Optional[dict[str, Any]]:
    """The server's ``/api/v1/info`` answer, or ``None`` (logged) when it cannot be read."""
    try:
        info = json.loads(fetch(server_url + INFO_PATH, INFO_MAX_BYTES))
    except (OSError, ValueError, urllib.error.URLError) as exc:
        logger.warning("private crews join: could not read the server's branding (%s)", exc)
        return None
    if not isinstance(info, dict):
        logger.warning("private crews join: the server's info is not an object")
        return None
    return info


@dataclass(frozen=True)
class PreparedBranding:
    """What to write into ``dashboard.white_label``: values and the managed list."""

    values: dict[str, Any]
    managed: list[str]

    @property
    def logo(self) -> Optional[str]:
        """The stored logo name this write sets, or ``None`` when it leaves the logo be."""
        value = self.values.get("logo")
        return value if isinstance(value, str) else None


def prepare_branding(server_url: str, fetch: Fetch = http_get) -> Optional[PreparedBranding]:
    """Read the server's branding and store its logo; ``None`` when the server is unread.

    The logo is stored before the config names it, through the white-label asset
    store (``write_asset``: sniffed, capped, never SVG). A logo that cannot be
    fetched or is refused keeps the stored one, still managed.
    """
    from kiro_crew.white_label import assets

    info = fetch_info(server_url, fetch)
    if info is None:
        return None
    seed = branding_from_info(info, server_url)
    values = dict(seed.fields)
    if "logo" in seed.managed:
        if not seed.logo_url:
            values["logo"] = ""
        else:
            try:
                values["logo"] = assets.write_asset(
                    "logo", fetch(seed.logo_url, assets.MAX_ASSET_BYTES)
                ).name
            except assets.AssetRefused as exc:
                logger.warning("private crews join: the server's logo is refused (%s)", exc.code)
            except (OSError, ValueError, urllib.error.URLError) as exc:
                logger.warning("private crews join: could not fetch the server's logo (%s)", exc)
    return PreparedBranding(values=values, managed=seed.managed)


def apply_branding(doc: dict[str, Any], branding: PreparedBranding) -> str:
    """Write *branding* into a config document; the logo name it held before."""
    dashboard = doc.get("dashboard")
    if not isinstance(dashboard, dict):
        dashboard = doc["dashboard"] = {}
    section = dashboard.get("white_label")
    if not isinstance(section, dict):
        section = dashboard["white_label"] = {}
    previous = section.get("logo")
    section.update(branding.values)
    section["managed_fields"] = list(branding.managed)
    return previous if isinstance(previous, str) else ""


def embedding_origins(environ: Mapping[str, str]) -> Optional[list[str]]:
    """The console origins the launch contract allows, or ``None`` when it names none.

    ``None`` (an older server that sends no such variable) leaves the Crew's
    ``dashboard.embedding`` as it is. Each origin is re-checked with the Crew's own
    rule; one that fails is dropped with a warning, never widened.
    """
    raw = environ.get(ENV_EMBED_ORIGINS)
    if raw is None:
        return None
    origins: list[str] = []
    for item in raw.split():
        try:
            origin = normalize_origin(item)
        except OriginError as exc:
            logger.warning("private crews join: an embedding origin is not used (%s)", exc)
            continue
        if origin not in origins and len(origins) < MAX_ORIGINS:
            origins.append(origin)
    return origins


def apply_embedding(doc: dict[str, Any], origins: list[str]) -> None:
    """Set ``dashboard.embedding.enabled`` and ``allowed_origins`` to the server's."""
    dashboard = doc.get("dashboard")
    if not isinstance(dashboard, dict):
        dashboard = doc["dashboard"] = {}
    section = dashboard.get("embedding")
    if not isinstance(section, dict):
        section = dashboard["embedding"] = {}
    section["enabled"] = bool(origins)
    section["allowed_origins"] = list(origins)
