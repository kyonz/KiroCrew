"""The dashboard's Embedding sub-section: ``EmbeddingConfig``, its parser and validator.

``dashboard.embedding`` says whether third-party consoles may frame the dashboard
(Crew Anywhere, ``docs/system-specs/modules/embedding.md``), which exact origins
may, which catalogue components they may open and how long a minted embed token
lives. Off by default, and every value that widens framing reads narrow when it is
malformed: a bad origin is dropped, an unknown component is dropped, a
non-boolean ``enabled`` reads as off.

:func:`embedding_config_from` is the lenient load-time parser (config load never
raises); :func:`validate_embedding_update` is the strict writer-side check behind
``PUT /api/embedding``, which refuses instead of dropping.

An owner of the :mod:`kiro_crew.config.sections` facade; it never imports the facade.
The embedding catalogue and origin rules are imported inside the functions that use
them, so this module binds only names it defines and the facade can mirror them all.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from kiro_crew.config.fields import _meta, _safe_bool, _safe_dict, _safe_int
from kiro_crew.config.sections_defaults import SectionReader

logger = logging.getLogger("kiro_crew.config.loader")

#: ``token_ttl_seconds`` bounds, ``(lo, hi)``. A stored value outside is clamped.
EMBED_TOKEN_TTL_BOUNDS: tuple[int, int] = (60, 86400)


@dataclass
class EmbeddingConfig:
    """Which consoles may frame the dashboard, and what an embed token may open."""

    enabled: bool = field(
        default=False,
        metadata=_meta(
            "Embedding",
            "Let the consoles listed in Allowed Origins frame dashboard components "
            "with an embed token. Off by default: no embed token can be minted and "
            "no other site may frame the dashboard. Turning it off ends every "
            "embedded session at its next request.",
        ),
    )
    allowed_origins: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Allowed Origins",
            "Exact origins that may frame the dashboard, such as "
            "https://console.example.com. https only, except http://localhost and "
            "http://127.0.0.1; no wildcard and no path; at most 32. Removing an "
            "origin ends the sessions embedded there at their next request.",
        ),
    )
    components: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Embeddable Components",
            "Catalogue components an embed token may open: chat, sessions, "
            "settings, projects, channels. Empty allows them all.",
        ),
    )
    token_ttl_seconds: int = field(
        default=3600,
        metadata=_meta(
            "Embed Token Lifetime",
            "Longest lifetime of an embedded session, in seconds, 60 to 86400. A "
            "mint may ask for less, never more.",
        ),
    )
    allow_theme_overrides: bool = field(
        default=True,
        metadata=_meta(
            "Host Theme Overrides",
            "Let the framing console restyle an embedded component with design "
            "token overrides sent over postMessage.",
        ),
    )


#: The fields ``PUT /api/embedding`` may change, which is every field.
EMBEDDING_FIELDS: tuple[str, ...] = tuple(EmbeddingConfig.__dataclass_fields__)


def _origins_from(raw: object) -> list[str]:
    """Every valid origin in *raw*, normalised and deduplicated; the rest dropped."""
    from kiro_crew.embedding.origins import MAX_ORIGINS, OriginError, normalize_origin

    if not isinstance(raw, list):
        if raw is not None:
            logger.warning("config: 'dashboard.embedding.allowed_origins' is not a list")
        return []
    out: list[str] = []
    for item in raw:
        try:
            origin = normalize_origin(item)
        except OriginError as exc:
            logger.warning("config: dropping an embedding origin: %s", exc)
            continue
        if origin not in out:
            out.append(origin)
        if len(out) == MAX_ORIGINS:
            break
    return out


def _components_from(raw: object) -> list[str]:
    """The catalogue ids in *raw*, deduplicated; unknown ids dropped."""
    from kiro_crew.embedding.catalog import COMPONENT_IDS

    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if not (isinstance(item, str) and item in COMPONENT_IDS):
            logger.warning("config: dropping an unknown embedding component")
            continue
        if item not in out:
            out.append(item)
    return out


def embedding_config_from(raw: object) -> EmbeddingConfig:
    """Build an :class:`EmbeddingConfig` from a raw ``dashboard.embedding`` value.

    A non-object reads as every default. ``enabled`` is on only for a literal
    ``true``. Never raises.
    """
    data = _safe_dict(raw)
    section = SectionReader(EmbeddingConfig, data)
    lo, hi = EMBED_TOKEN_TTL_BOUNDS
    return EmbeddingConfig(
        enabled=data.get("enabled") is True,
        allowed_origins=_origins_from(data.get("allowed_origins")),
        components=_components_from(data.get("components")),
        token_ttl_seconds=section.read("token_ttl_seconds", _safe_int, lo, hi),
        allow_theme_overrides=section.read("allow_theme_overrides", _safe_bool),
    )


class EmbeddingConfigError(ValueError):
    """A ``PUT /api/embedding`` value that cannot be stored; names the field."""

    def __init__(self, field_name: str, message: str) -> None:
        super().__init__(message)
        self.field = field_name


def validate_embedding_update(body: object) -> dict[str, Any]:
    """Validate a partial ``dashboard.embedding`` update and return the values to store.

    Strict where the load-time parser is lenient: an unknown key, a wrong type, a
    bad origin or an unknown component raises :class:`EmbeddingConfigError` naming
    the field, so a refused write stores nothing.
    """
    from kiro_crew.embedding.catalog import COMPONENT_IDS
    from kiro_crew.embedding.origins import MAX_ORIGINS, OriginError, normalize_origin

    if not isinstance(body, dict):
        raise EmbeddingConfigError("", "the body must be a JSON object")
    updates: dict[str, Any] = {}
    for key, value in body.items():
        if key not in EMBEDDING_FIELDS:
            raise EmbeddingConfigError(str(key), "unknown field")
        if key in ("enabled", "allow_theme_overrides"):
            if not isinstance(value, bool):
                raise EmbeddingConfigError(key, "must be true or false")
            updates[key] = value
        elif key == "allowed_origins":
            if not isinstance(value, list):
                raise EmbeddingConfigError(key, "must be a list of origins")
            if len(value) > MAX_ORIGINS:
                raise EmbeddingConfigError(key, f"at most {MAX_ORIGINS} origins are allowed")
            origins: list[str] = []
            for item in value:
                try:
                    origin = normalize_origin(item)
                except OriginError as exc:
                    raise EmbeddingConfigError(key, str(exc)) from None
                if origin not in origins:
                    origins.append(origin)
            updates[key] = origins
        elif key == "components":
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise EmbeddingConfigError(key, "must be a list of component ids")
            unknown = [v for v in value if v not in COMPONENT_IDS]
            if unknown:
                raise EmbeddingConfigError(
                    key, "unknown component; choose from " + ", ".join(COMPONENT_IDS)
                )
            updates[key] = [cid for cid in COMPONENT_IDS if cid in value]
        else:  # token_ttl_seconds
            lo, hi = EMBED_TOKEN_TTL_BOUNDS
            if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
                raise EmbeddingConfigError(key, f"must be an integer from {lo} to {hi}")
            updates[key] = value
    return updates


def embedding_config_dict(cfg: EmbeddingConfig) -> dict[str, Any]:
    """*cfg* as the JSON object ``GET /api/embedding`` answers under ``config``."""
    return {
        "enabled": cfg.enabled,
        "allowed_origins": list(cfg.allowed_origins),
        "components": list(cfg.components),
        "token_ttl_seconds": cfg.token_ttl_seconds,
        "allow_theme_overrides": cfg.allow_theme_overrides,
    }


__all__ = [
    "EMBEDDING_FIELDS",
    "EMBED_TOKEN_TTL_BOUNDS",
    "EmbeddingConfig",
    "EmbeddingConfigError",
    "embedding_config_dict",
    "embedding_config_from",
    "validate_embedding_update",
]
