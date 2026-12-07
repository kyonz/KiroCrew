"""Minting an embed token: validate the request, sign the claims, build the URL.

Shared by ``POST /api/embed/tokens`` (an owner's dashboard session or a host key)
and the ``kirocrew embed token`` CLI, which reaches the same route. Every refusal
is a :class:`MintError` carrying the HTTP status, a machine code and, for a bad
field, the field's name.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from typing import Final

from kiro_crew.config.sections_embedding import EMBED_TOKEN_TTL_BOUNDS, EmbeddingConfig
from kiro_crew.embedding.catalog import COMPONENT_IDS, component_path, enabled_components
from kiro_crew.embedding.claims import PrincipalError, build_embed_claims, validate_principal
from kiro_crew.embedding.hosts import HostRecord
from kiro_crew.embedding.origins import OriginError, normalize_origin

#: The body keys a mint accepts.
MINT_FIELDS: Final = frozenset({"origin", "components", "ttl_seconds", "session", "principal"})

_SESSION_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")


class MintError(Exception):
    """A refused mint: ``status``, a machine ``code`` and the ``field`` at fault."""

    def __init__(self, status: int, code: str, message: str, field: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.field = field


@dataclass(frozen=True)
class MintRequest:
    """A validated mint."""

    origin: str
    components: tuple[str, ...]
    ttl_seconds: int
    session: str
    principal: dict[str, str] | None


def parse_mint_body(
    body: object, cfg: EmbeddingConfig, host: HostRecord | None = None
) -> MintRequest:
    """Validate a mint body against the live config (and the host's own origins)."""
    if not cfg.enabled:
        raise MintError(409, "embedding_disabled", "Embedding is turned off.")
    if not isinstance(body, dict):
        raise MintError(400, "invalid_body", "The body must be a JSON object.")
    unknown = sorted(str(k) for k in body if k not in MINT_FIELDS)
    if unknown:
        raise MintError(400, "unknown_field", "Unknown field.", unknown[0])
    try:
        origin = normalize_origin(body.get("origin"))
    except OriginError as exc:
        raise MintError(400, "invalid_origin", str(exc), "origin") from None
    if origin not in cfg.allowed_origins:
        raise MintError(403, "origin_not_allowed", "That origin is not allowed.", "origin")
    if host is not None and origin not in host.origins:
        raise MintError(
            403, "origin_not_allowed", "That origin is not registered for this host.", "origin"
        )
    enabled = enabled_components(cfg.components)
    components = _components(body.get("components"), enabled)
    ttl = _ttl(body.get("ttl_seconds"), cfg)
    session = _session(body.get("session"), components)
    try:
        principal = validate_principal(body.get("principal"))
    except PrincipalError as exc:
        raise MintError(400, "invalid_principal", str(exc), "principal") from None
    return MintRequest(origin, components, ttl, session, principal)


def _components(raw: object, enabled: list[str]) -> tuple[str, ...]:
    if raw is None or raw == []:
        if not enabled:  # pragma: no cover - the catalogue is never empty
            raise MintError(403, "component_not_allowed", "No component is enabled.")
        return tuple(enabled)
    if not isinstance(raw, list) or not all(isinstance(c, str) for c in raw):
        raise MintError(400, "invalid_component", "components must be a list of ids.", "components")
    out: list[str] = []
    for cid in raw:
        if cid not in COMPONENT_IDS:
            raise MintError(
                400,
                "invalid_component",
                "Unknown component; choose from " + ", ".join(COMPONENT_IDS) + ".",
                "components",
            )
        if cid not in enabled:
            raise MintError(
                403, "component_not_allowed", f"{cid} is not enabled for embedding.", "components"
            )
        if cid not in out:
            out.append(cid)
    return tuple(out)


def _ttl(raw: object, cfg: EmbeddingConfig) -> int:
    if raw is None:
        return cfg.token_ttl_seconds
    lo, hi = EMBED_TOKEN_TTL_BOUNDS
    if not isinstance(raw, int) or isinstance(raw, bool) or not lo <= raw <= hi:
        raise MintError(
            400, "invalid_ttl", f"ttl_seconds must be an integer from {lo} to {hi}.", "ttl_seconds"
        )
    return min(raw, cfg.token_ttl_seconds)


def _session(raw: object, components: tuple[str, ...]) -> str:
    if raw is None or raw == "":
        return ""
    if not isinstance(raw, str) or not _SESSION_RE.fullmatch(raw):
        raise MintError(400, "invalid_session", "session must be a session id.", "session")
    if components[0] != "chat":
        raise MintError(
            400, "invalid_session", "session needs chat as the first component.", "session"
        )
    return raw


def mint_token(subject: str, req: MintRequest, host_id: str = "") -> tuple[str, int]:
    """Sign the embed link for *subject*; ``(token, expires_at)``.

    A link token like any other (``generate_token``): opened inside its link
    window it is exchanged for the embedded session, which ends at
    ``expires_at``.
    """
    from kiro_crew.dashboard.token_auth_tokens import generate_token, owner_mint_extra
    from kiro_crew.embedding.claims import payload_of

    claims = build_embed_claims(req.origin, req.components, req.principal, host_id)
    token = generate_token(subject, ttl_seconds=req.ttl_seconds, extra=owner_mint_extra(claims))
    exp = payload_of(token).get("session_exp", 0)
    return token, int(exp) if isinstance(exp, (int, float)) else 0


def embed_url(public_base: str, req: MintRequest, token: str) -> str:
    """``<public base>/embed/<first component>[/<session>]?token=<token>``."""
    path = component_path(req.components[0])
    if req.session:
        path += "/" + urllib.parse.quote(req.session, safe="")
    return f"{public_base.rstrip('/')}{path}?token={urllib.parse.quote(token, safe='')}"
