"""The signed ``embed_*`` claims of an embed token, and how they travel.

An embed token is an ordinary signed dashboard link (``generate_token``) whose
payload also carries:

* ``embed_origin`` -- the one origin allowed to frame the session;
* ``embed_components`` -- the catalogue ids it may open, comma-joined; the
  first is where the session lands and where a stray navigation is sent;
* ``embed_principal`` -- optional, compact JSON ``{subject, display_name?, email?}``
  naming the person the host says is using the frame, carried untouched for
  attribution;
* ``embed_host`` -- the id of the host key that minted it, when one did, so
  removing that host ends its sessions.

Every one of them is copied explicitly through the link->session exchange
(``token_auth``) and through refresh rotation (``auth_refresh``), exactly like
``embed_parent_port``: those mints are fresh, and a claim nobody names is
dropped. A refresh chain that carries them is also capped at the embedded
session's own end (:func:`refresh_ceiling`), so rotation never outlives the
lifetime the mint granted.

The readers here decode a payload WITHOUT verifying it: every caller hands them a
token the auth middleware (or the refresh handler) has already validated.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from typing import Any, Final, Mapping

from kiro_crew.embedding.catalog import COMPONENT_IDS
from kiro_crew.embedding.origins import OriginError, normalize_origin

EMBED_ORIGIN_CLAIM: Final = "embed_origin"
EMBED_COMPONENTS_CLAIM: Final = "embed_components"
EMBED_PRINCIPAL_CLAIM: Final = "embed_principal"
EMBED_HOST_CLAIM: Final = "embed_host"

#: Every claim that marks a token as embedded. Carried as a set, never one by one.
EMBED_CLAIMS: Final = (
    EMBED_ORIGIN_CLAIM,
    EMBED_COMPONENTS_CLAIM,
    EMBED_PRINCIPAL_CLAIM,
    EMBED_HOST_CLAIM,
)

_PRINCIPAL_LIMITS: Final = {"subject": 128, "display_name": 128, "email": 254}
_CONTROL_RE: Final = re.compile(r"[\x00-\x1f\x7f]")
_HOST_ID_RE: Final = re.compile(r"[a-z0-9]{12}")


class PrincipalError(ValueError):
    """A ``principal`` object that cannot be carried. The message is safe to show."""


@dataclass(frozen=True)
class EmbedClaims:
    """The validated embed claims of one token."""

    origin: str
    components: tuple[str, ...]
    principal: dict[str, str] | None
    host: str
    session_exp: float | None

    @property
    def first_component(self) -> str:
        return self.components[0]


def validate_principal(value: object) -> dict[str, str] | None:
    """Validate a mint's optional ``principal``; ``None`` when absent."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise PrincipalError("principal must be an object")
    unknown = set(value) - set(_PRINCIPAL_LIMITS)
    if unknown:
        raise PrincipalError("principal may hold only subject, display_name and email")
    out: dict[str, str] = {}
    for key, limit in _PRINCIPAL_LIMITS.items():
        if key not in value:
            continue
        item = value[key]
        if not isinstance(item, str) or not item.strip() or len(item) > limit:
            raise PrincipalError(f"principal.{key} must be 1 to {limit} characters")
        if _CONTROL_RE.search(item):
            raise PrincipalError(f"principal.{key} must not contain control characters")
        out[key] = item.strip()
    if "subject" not in out:
        raise PrincipalError("principal.subject is required")
    return out


def build_embed_claims(
    origin: str,
    components: "list[str] | tuple[str, ...]",
    principal: dict[str, str] | None = None,
    host_id: str = "",
) -> dict[str, str]:
    """The ``extra`` claims an embed token is minted with. Inputs are pre-validated.

    *components* keeps its order: the first is where the session lands.
    """
    claims = {
        EMBED_ORIGIN_CLAIM: origin,
        EMBED_COMPONENTS_CLAIM: ",".join(components),
    }
    if principal:
        claims[EMBED_PRINCIPAL_CLAIM] = json.dumps(
            principal, separators=(",", ":"), sort_keys=True, ensure_ascii=False
        )
    if host_id:
        claims[EMBED_HOST_CLAIM] = host_id
    return claims


def payload_of(token: str) -> dict[str, Any]:
    """The decoded (NOT verified) payload of *token*, or ``{}``."""
    if not isinstance(token, str) or "." not in token:
        return {}
    head = token.split(".", 1)[0]
    try:
        data = json.loads(base64.urlsafe_b64decode(head + "=" * (-len(head) % 4)))
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def has_embed_claims(data: Mapping[str, Any]) -> bool:
    """Whether a payload carries ANY embed claim (valid or not)."""
    return any(key in data for key in EMBED_CLAIMS)


def parse_embed_claims(data: Mapping[str, Any]) -> EmbedClaims | None:
    """The validated embed claims of a payload, or ``None`` when absent or malformed.

    A caller that sees :func:`has_embed_claims` true and this ``None`` must treat
    the token as an embed token that grants nothing (fail closed), never as an
    ordinary dashboard token.
    """
    raw_origin = data.get(EMBED_ORIGIN_CLAIM)
    raw_components = data.get(EMBED_COMPONENTS_CLAIM)
    if not isinstance(raw_origin, str) or not isinstance(raw_components, str):
        return None
    try:
        origin = normalize_origin(raw_origin)
    except OriginError:
        return None
    if origin != raw_origin:
        return None
    components = tuple(raw_components.split(","))
    if any(cid not in COMPONENT_IDS for cid in components) or len(set(components)) != len(
        components
    ):
        return None
    principal: dict[str, str] | None = None
    raw_principal = data.get(EMBED_PRINCIPAL_CLAIM)
    if raw_principal is not None:
        try:
            principal = validate_principal(json.loads(str(raw_principal)))
        except (ValueError, PrincipalError):
            return None
    host = data.get(EMBED_HOST_CLAIM, "")
    if host and not (isinstance(host, str) and _HOST_ID_RE.fullmatch(host)):
        return None
    exp = data.get("session_exp")
    session_exp = (
        float(exp) if isinstance(exp, (int, float)) and not isinstance(exp, bool) else None
    )
    return EmbedClaims(
        origin=origin,
        components=components,
        principal=principal,
        host=str(host or ""),
        session_exp=session_exp,
    )


def carried_embed_claims(data: Mapping[str, Any]) -> dict[str, str]:
    """The embed claims of *data* to copy onto a token minted from it, verbatim."""
    out: dict[str, str] = {}
    for key in EMBED_CLAIMS:
        value = data.get(key)
        if isinstance(value, str) and value:
            out[key] = value
    return out


def refresh_ceiling(data: Mapping[str, Any]) -> float | None:
    """When a chain carrying embed claims must end: its own ``session_exp``.

    ``None`` for a chain with no embed claims, which rotates as it always has.
    """
    if not carried_embed_claims(data):
        return None
    exp = data.get("session_exp")
    if isinstance(exp, (int, float)) and not isinstance(exp, bool):
        return float(exp)
    return 0.0


def embed_refresh_kwargs(carried: Mapping[str, str], session_exp: float, now: float) -> dict:
    """``generate_refresh_token`` keywords for the chain an embedded exchange opens.

    Empty for an ordinary session. For an embedded one: the carried claims, and a
    lifetime no longer than the session itself, so the chain cannot extend it.
    """
    if not carried:
        return {}
    return {"extra_claims": dict(carried), "ttl_seconds": max(1, int(session_exp - now))}
