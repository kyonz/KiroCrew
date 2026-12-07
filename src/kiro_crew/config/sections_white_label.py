"""The dashboard's Branding sub-section: ``WhiteLabelConfig``, its parser and validators.

``dashboard.white_label`` renames and re-themes a hosted dashboard (the Branding half
of Crew Anywhere): a product name, a short name, an uploaded logo and favicon, a
theme colour (and whether it also becomes the dashboard's accent), a theme lock,
nav surfaces to hide, a support link and the powered-by line. Every field reads as its stock default until the owner sets it.

Two readers share the rules here. The load-time parser
(:func:`white_label_config_from`) is lenient: a hand-edited value that breaks a rule
reads as its default with one warning, so a typo can only fall back to the stock
look. The owner write route (``PUT /api/white-label``) is strict:
:func:`validate_white_label_patch` refuses the whole body with the first field it
cannot accept, so a 400 writes nothing.

``hidden_surfaces`` is cosmetic. It hides nav entries; it is not a security
control, and who may do what stays with the governance profiles.

``managed_fields`` names the fields an organization manages for a Crew it hosts
(``kirocrew private-crews join`` writes them, and this list, from the Private
Shared Crews server on every start). The organization's value wins: the owner
routes refuse a change to a managed field (409 ``white_label_managed``), and
Settings > Branding shows it read-only. Only ``join`` writes the list.

An owner of the :mod:`kiro_crew.config.sections` facade; it never imports the facade.
"""

from __future__ import annotations

import logging
import re as _re
import unicodedata as _unicodedata
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit as _urlsplit

from kiro_crew.config.fields import _meta, _safe_bool, _safe_dict
from kiro_crew.config.sections_defaults import SectionReader

logger = logging.getLogger("kiro_crew.config.loader")

#: The longest product name, in code points.
PRODUCT_NAME_MAX = 40
#: The longest PWA short name, in code points.
SHORT_NAME_MAX = 16
#: The longest support link.
SUPPORT_URL_MAX = 2048
#: The most nav surfaces one config may hide.
HIDDEN_SURFACES_MAX = 64
#: A nav surface id: the ids the dashboard's surface registry uses.
HIDDEN_SURFACE_RE = _re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
#: A ``<meta name=theme-color>`` value.
THEME_COLOR_RE = _re.compile(r"^#[0-9a-fA-F]{6}$")
#: The two uploaded asset kinds, each a field naming its stored file.
WHITE_LABEL_ASSET_KINDS: tuple[str, ...] = ("logo", "favicon")
#: An uploaded asset's stored file name: kind, the first 12 hex digits of the
#: content's sha256, and the extension of the sniffed format. Only the upload route
#: writes it, so the name doubles as the asset's cache version.
ASSET_FILE_RE = _re.compile(r"^(logo|favicon)-([0-9a-f]{12})\.(png|jpg|webp|ico)$")

#: The fields an organization may manage for a hosted Crew (``managed_fields``).
WHITE_LABEL_MANAGEABLE_FIELDS: tuple[str, ...] = (
    "product_name",
    "short_name",
    "logo",
    "theme_color",
    "brand_accent",
    "lock_theme",
    "hidden_surfaces",
    "support_url",
    "show_powered_by",
)

#: The fields that hold a boolean.
_BOOL_FIELDS: tuple[str, ...] = ("brand_accent", "lock_theme", "show_powered_by")

#: The fields the owner write route accepts. ``logo`` and ``favicon`` are set only
#: by the asset upload route, which also stores the file they name.
WHITE_LABEL_EDITABLE_FIELDS: tuple[str, ...] = (
    "product_name",
    "short_name",
    "theme_color",
    "brand_accent",
    "lock_theme",
    "hidden_surfaces",
    "support_url",
    "show_powered_by",
)


@dataclass
class WhiteLabelConfig:
    """How a hosted dashboard names and presents itself (Crew Anywhere, Branding)."""

    product_name: str = field(
        default="",
        metadata=_meta(
            "Product Name",
            f"The name the dashboard shows in place of Kiro Crew: the browser tab, the "
            f"installed app, the About panel and the sign-in screen. Up to "
            f"{PRODUCT_NAME_MAX} characters. Empty keeps Kiro Crew.",
        ),
    )
    short_name: str = field(
        default="",
        metadata=_meta(
            "Short Name",
            f"The installed app's short name, up to {SHORT_NAME_MAX} characters. Empty "
            "uses the product name.",
        ),
    )
    logo: str = field(
        default="",
        metadata=_meta(
            "Logo",
            "The uploaded logo's stored file name. Set by uploading a logo in "
            "Settings > Branding, not by hand.",
        ),
    )
    favicon: str = field(
        default="",
        metadata=_meta(
            "Favicon",
            "The uploaded favicon's stored file name. Set by uploading a favicon in "
            "Settings > Branding, not by hand.",
        ),
    )
    theme_color: str = field(
        default="",
        metadata=_meta(
            "Theme Colour",
            "A #rrggbb colour for the browser's toolbar and the installed app. Empty "
            "keeps the stock colour.",
        ),
    )
    brand_accent: bool = field(
        default=True,
        metadata=_meta(
            "Brand Accent",
            "While a theme colour is set, also use it as the dashboard's accent colour: "
            "buttons, links, focus rings and highlights, adjusted per light and dark mode "
            "so it stays readable. The High Contrast theme keeps its own accent.",
        ),
    )
    lock_theme: bool = field(
        default=False,
        metadata=_meta(
            "Lock Theme",
            "Stop anyone changing the theme, colour or light and dark mode. The pickers "
            "are hidden and a theme change is refused.",
        ),
    )
    hidden_surfaces: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Hidden Surfaces",
            f"Navigation entries to hide from the rail and the command palette, by id, up "
            f"to {HIDDEN_SURFACES_MAX}. Cosmetic only: it is not a security control, and "
            "what a person may do is set by governance profiles.",
        ),
    )
    support_url: str = field(
        default="",
        metadata=_meta(
            "Support Link",
            "An https link that replaces the issue and feedback links and the About "
            "panel's support link. Empty keeps the stock links.",
        ),
    )
    show_powered_by: bool = field(
        default=True,
        metadata=_meta(
            "Show Powered By",
            "While a product name is set, show a Powered by Kiro Crew line in the About "
            "panel and on the sign-in screen.",
        ),
    )
    managed_fields: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Managed Fields",
            "The fields your organization manages for this hosted Crew. Written by "
            "kirocrew private-crews join from the Private Shared Crews server on every "
            "start; a managed field is read-only in Settings > Branding.",
        ),
    )

    @property
    def active(self) -> bool:
        """Whether any part of the stock look is replaced."""
        return bool(self.product_name or self.logo or self.favicon or self.theme_color)


class WhiteLabelFieldError(ValueError):
    """One field the owner write route cannot accept."""

    def __init__(self, field_name: str, message: str) -> None:
        super().__init__(message)
        self.field = field_name


def _has_control_chars(value: str) -> bool:
    return any(_unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") for ch in value)


def _check_name(name: str, value: object, limit: int) -> str:
    if not isinstance(value, str):
        raise WhiteLabelFieldError(name, f"{name} must be a string")
    stripped = value.strip()
    if len(stripped) > limit:
        raise WhiteLabelFieldError(name, f"{name} must be at most {limit} characters")
    if _has_control_chars(stripped):
        raise WhiteLabelFieldError(name, f"{name} must not contain control characters")
    return stripped


def _check_theme_color(value: object) -> str:
    if not isinstance(value, str):
        raise WhiteLabelFieldError("theme_color", "theme_color must be a string")
    if value == "":
        return ""
    if not THEME_COLOR_RE.fullmatch(value.strip()):
        raise WhiteLabelFieldError("theme_color", "theme_color must be '' or #rrggbb")
    return value.strip().lower()


def _check_hidden_surfaces(value: object) -> list[str]:
    if not isinstance(value, list):
        raise WhiteLabelFieldError("hidden_surfaces", "hidden_surfaces must be a list")
    if len(value) > HIDDEN_SURFACES_MAX:
        raise WhiteLabelFieldError(
            "hidden_surfaces", f"hidden_surfaces holds at most {HIDDEN_SURFACES_MAX} ids"
        )
    out: list[str] = []
    for item in value:
        if not isinstance(item, str) or not HIDDEN_SURFACE_RE.fullmatch(item):
            raise WhiteLabelFieldError(
                "hidden_surfaces", "each hidden surface must be a lower-case nav id"
            )
        if item not in out:
            out.append(item)
    return out


def _check_support_url(value: object) -> str:
    if not isinstance(value, str):
        raise WhiteLabelFieldError("support_url", "support_url must be a string")
    url = value.strip()
    if url == "":
        return ""
    if len(url) > SUPPORT_URL_MAX or _has_control_chars(url) or any(c.isspace() for c in url):
        raise WhiteLabelFieldError("support_url", "support_url must be an https link")
    try:
        parts = _urlsplit(url)
        # Read for its check: a malformed port raises ValueError here.
        _ = parts.port
    except ValueError:
        raise WhiteLabelFieldError("support_url", "support_url must be an https link") from None
    # A link with userinfo would publish a credential to every reader of the page.
    if parts.scheme != "https" or not parts.hostname or "@" in parts.netloc:
        raise WhiteLabelFieldError("support_url", "support_url must be an https link")
    return url


def _check_bool(name: str, value: object) -> bool:
    if not isinstance(value, bool):
        raise WhiteLabelFieldError(name, f"{name} must be a boolean")
    return value


def _check_asset(name: str, value: object) -> str:
    if not isinstance(value, str):
        raise WhiteLabelFieldError(name, f"{name} must be a string")
    if value == "":
        return ""
    match = ASSET_FILE_RE.fullmatch(value)
    if match is None or match.group(1) != name:
        raise WhiteLabelFieldError(name, f"{name} must name an uploaded {name}")
    return value


def _check_managed_fields(value: object) -> list[str]:
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item in WHITE_LABEL_MANAGEABLE_FIELDS for item in value
    ):
        raise WhiteLabelFieldError(
            "managed_fields", "managed_fields must list fields an organization can manage"
        )
    return [name for name in WHITE_LABEL_MANAGEABLE_FIELDS if name in value]


def _check_field(name: str, value: object) -> Any:
    """The accepted, normalised *value* of field *name*, or a :class:`WhiteLabelFieldError`."""
    if name == "product_name":
        return _check_name(name, value, PRODUCT_NAME_MAX)
    if name == "short_name":
        return _check_name(name, value, SHORT_NAME_MAX)
    if name == "theme_color":
        return _check_theme_color(value)
    if name in _BOOL_FIELDS:
        return _check_bool(name, value)
    if name == "hidden_surfaces":
        return _check_hidden_surfaces(value)
    if name == "support_url":
        return _check_support_url(value)
    if name in WHITE_LABEL_ASSET_KINDS:
        return _check_asset(name, value)
    if name == "managed_fields":
        return _check_managed_fields(value)
    raise WhiteLabelFieldError(name, f"unknown field {name}")


def check_white_label_field(name: str, value: object) -> Any:
    """The accepted, normalised *value* of any ``dashboard.white_label`` field *name*.

    For a writer outside the owner route (``kirocrew private-crews join``), which may
    set every field. Raises :class:`WhiteLabelFieldError` naming the field.
    """
    return _check_field(name, value)


def validate_white_label_patch(body: object) -> dict[str, Any]:
    """The normalised changes in an owner's partial *body*, or the first refusal.

    Every key must be one of :data:`WHITE_LABEL_EDITABLE_FIELDS`; ``logo`` and
    ``favicon`` are refused here because only the upload route may name a stored
    file. Raises :class:`WhiteLabelFieldError` naming the field.
    """
    if not isinstance(body, dict):
        raise WhiteLabelFieldError("", "request body must be an object")
    out: dict[str, Any] = {}
    for name, value in body.items():
        if name in WHITE_LABEL_ASSET_KINDS:
            raise WhiteLabelFieldError(name, f"{name} is set by uploading a {name}")
        if name not in WHITE_LABEL_EDITABLE_FIELDS:
            raise WhiteLabelFieldError(str(name), f"unknown field {name}")
        out[name] = _check_field(name, value)
    return out


def white_label_config_from(raw: object) -> WhiteLabelConfig:
    """Build a :class:`WhiteLabelConfig` from a raw ``dashboard.white_label`` value.

    A non-object reads as every default. A key that breaks its rule reads as its
    default and logs one warning naming it, so a hand edit can only fall back to
    the stock look, never reach a page unvalidated.
    """
    data = _safe_dict(raw)
    section = SectionReader(WhiteLabelConfig, data)
    values: dict[str, Any] = {}
    for name in WhiteLabelConfig.__dataclass_fields__:
        if name not in data:
            values[name] = section.default(name)
            continue
        if name in _BOOL_FIELDS:
            values[name] = section.read(name, _safe_bool)
            continue
        try:
            values[name] = _check_field(name, data[name])
        except WhiteLabelFieldError as exc:
            logger.warning(
                "config: 'dashboard.white_label.%s' is not valid (%s); using the default",
                name,
                exc,
            )
            values[name] = section.default(name)
    return WhiteLabelConfig(**values)


def white_label_to_dict(cfg: WhiteLabelConfig) -> dict[str, Any]:
    """Every field of *cfg* as JSON-ready values, in declaration order."""
    return {
        name: list(value) if isinstance(value, list) else value
        for name in WhiteLabelConfig.__dataclass_fields__
        for value in (getattr(cfg, name),)
    }


__all__ = [
    "ASSET_FILE_RE",
    "HIDDEN_SURFACES_MAX",
    "HIDDEN_SURFACE_RE",
    "PRODUCT_NAME_MAX",
    "SHORT_NAME_MAX",
    "SUPPORT_URL_MAX",
    "THEME_COLOR_RE",
    "WHITE_LABEL_ASSET_KINDS",
    "WHITE_LABEL_EDITABLE_FIELDS",
    "WHITE_LABEL_MANAGEABLE_FIELDS",
    "WhiteLabelConfig",
    "WhiteLabelFieldError",
    "check_white_label_field",
    "validate_white_label_patch",
    "white_label_config_from",
    "white_label_to_dict",
]
