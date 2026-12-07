"""Per-request embedding policy: revocation, scope, framing, cookies and landing.

The auth middleware calls :func:`enforce_embed_scope` in every branch that admits a
token, right beside the app-token scope gate. For a request whose validated token
carries embed claims it:

1. re-checks the claims against the LIVE configuration -- embedding on, the
   origin still allowed, at least one of the token's components still enabled,
   and, for a host-minted token, the host still registered with that origin.
   Anything else ends the session (``embed_revoked``), so turning embedding off,
   removing an origin or deleting a host takes effect at the next request;
2. refuses the owner-admin surface (:mod:`kiro_crew.embedding.scope`,
   ``embed_scope``);
3. publishes the origin the response may be framed by
   (``request["embed_frame_origin"]``), which the security-header layer adds to
   ``frame-ancestors`` (dropping ``X-Frame-Options``), and which
   :func:`cookie_attrs` reads to mint ``SameSite=None; Secure; Partitioned``
   cookies over https.

:func:`enforce_relay_embed` makes the same judgement for a relay-delivered request
whose verified Kiro access token carries an embed grant (a Crew hosted by a Private
Shared Crews server, opened in a console's iframe). The relay is that request's
authentication, so the grant is a second claim source beside the dashboard token,
judged by the same live checks: it is honored only while this Crew's own
``dashboard.embedding`` is on and allows that origin, and it narrows the caller,
never widens them. A relayed request without a grant is untouched.

:func:`shell_redirect` sends a top-level SPA navigation outside ``/embed/`` to the
token's first component, so an embedded session cannot wander into the full
dashboard UI. It is navigation hygiene, not the security boundary: step 2 is.
"""

from __future__ import annotations

import asyncio
import logging
from http.cookies import Morsel
from typing import Any

from aiohttp import web

from kiro_crew.config.sections_embedding import EmbeddingConfig
from kiro_crew.embedding.catalog import EMBED_PATH_PREFIX, component_path, enabled_components
from kiro_crew.embedding.claims import (
    EmbedClaims,
    has_embed_claims,
    parse_embed_claims,
    payload_of,
)
from kiro_crew.embedding.scope import is_refused

logger = logging.getLogger(__name__)

#: Request keys this module publishes.
CLAIMS_KEY = "embed_claims"
FRAME_ORIGIN_KEY = "embed_frame_origin"
LIVE_COMPONENTS_KEY = "embed_components_live"

#: Whether this Python's ``Morsel`` knows the ``Partitioned`` attribute (3.14+).
_MORSEL_HAS_PARTITIONED = "partitioned" in getattr(Morsel, "_reserved", {})


class _PartitionedMorsel(Morsel):
    """A cookie that renders ``Partitioned`` on a Python whose ``Morsel`` cannot."""

    def OutputString(self, attrs: Any = None) -> str:  # noqa: N802 - stdlib name
        return super().OutputString(attrs) + "; Partitioned"


def live_embedding() -> EmbeddingConfig:
    """The ``dashboard.embedding`` section in force now. Fails closed to the default (off)."""
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = live.current(KiroCrewConfig(), log_prefix="embedding")
    return cfg.dashboard.embedding


def _live_dashboard_prefix() -> str:
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.urls import dashboard_path_prefix

    cfg = live.current(KiroCrewConfig(), log_prefix="embedding")
    return dashboard_path_prefix(cfg.dashboard.url or "")


def live_components(claims: EmbedClaims, cfg: EmbeddingConfig) -> list[str]:
    """The token's components the configuration still enables, token order kept."""
    enabled = set(enabled_components(cfg.components))
    return [cid for cid in claims.components if cid in enabled]


def session_is_live(claims: EmbedClaims, cfg: EmbeddingConfig) -> bool:
    """Whether an embedded session may continue. Synchronous: may read the host store."""
    if not cfg.enabled or claims.origin not in cfg.allowed_origins:
        return False
    if not live_components(claims, cfg):
        return False
    if claims.host:
        from kiro_crew.embedding.hosts import HostStoreError, get_host

        try:
            host = get_host(claims.host)
        except HostStoreError:
            return False
        if host is None or claims.origin not in host.origins:
            return False
    return True


def _audit(request: web.Request, operation: str, path: str) -> None:
    try:
        from kiro_crew.sel import sel as _sel

        _sel().log_api_access(
            caller=str(request.get("user") or "unknown"),
            operation=operation,
            outcome="denied",
            source="embedding",
            resources=path[:200],
        )
    except Exception:  # pragma: no cover - audit must never change the outcome
        logger.debug("embedding SEL audit failed", exc_info=True)


def _route_pattern(request: web.Request) -> str:
    try:
        resource = request.match_info.route.resource
    except AttributeError:  # pragma: no cover - a request built without routing
        return ""
    canonical = getattr(resource, "canonical", "") if resource is not None else ""
    return canonical if isinstance(canonical, str) else ""


async def enforce_embed_scope(
    request: web.Request, token: str, path: str
) -> web.StreamResponse | None:
    """Judge an admitted request's embed claims; ``None`` lets it through.

    *token* is the credential the middleware validated (or the session it just
    minted from a link). A token with no embed claim passes untouched.
    """
    data = payload_of(token)
    if not has_embed_claims(data):
        request[CLAIMS_KEY] = None
        return None
    from kiro_crew.dashboard.token_auth_paths import _deny

    claims = parse_embed_claims(data)
    request[CLAIMS_KEY] = claims
    cfg = live_embedding()
    live = claims is not None and await asyncio.to_thread(session_is_live, claims, cfg)
    if not live or claims is None:
        _audit(request, "embed_revoked", path)
        return _deny(request, "embedded session ended", "embed_revoked")
    return _admit(request, claims, cfg, path)


def _admit(
    request: web.Request, claims: EmbedClaims, cfg: EmbeddingConfig, path: str
) -> web.Response | None:
    """Refuse the owner-admin surface, else publish the live grant; for live *claims*."""
    if is_refused(request.method, path, _route_pattern(request)):
        _audit(request, "embed_scope", path)
        return web.json_response(
            {
                "error": "embed_scope",
                "code": "embed_scope",
                "message": "This action is not available in an embedded session.",
            },
            status=403,
        )
    request[LIVE_COMPONENTS_KEY] = live_components(claims, cfg)
    request[FRAME_ORIGIN_KEY] = claims.origin
    return None


def enforce_relay_embed(
    request: web.Request, origin: str, components: tuple[str, ...]
) -> web.Response | None:
    """Judge a relayed request's verified embed grant; ``None`` lets it through.

    The same checks as :func:`enforce_embed_scope`, synchronously: a relay grant
    names no host key, so the live check reads only the config. A grant this Crew
    does not allow ends the request (``embed_revoked``), never reads as no grant.
    An admitted top-level navigation outside ``/embed/`` gets :func:`shell_redirect`.
    """
    from kiro_crew.dashboard.token_auth_paths import _deny

    claims = EmbedClaims(
        origin=origin, components=components, principal=None, host="", session_exp=None
    )
    request[CLAIMS_KEY] = claims
    cfg = live_embedding()
    path = request.path
    if not session_is_live(claims, cfg):
        _audit(request, "embed_revoked", path)
        return _deny(request, "embedded session ended", "embed_revoked")
    return _admit(request, claims, cfg, path) or shell_redirect(request)


def request_claims(request: web.Request) -> EmbedClaims | None:
    """The embed claims :func:`enforce_embed_scope` published for *request*."""
    claims = request.get(CLAIMS_KEY)
    return claims if isinstance(claims, EmbedClaims) else None


def frame_origin(request: "web.Request | None") -> str:
    """The origin this response may be framed by, or ``""``.

    Set only once the claims passed the live check, so a revoked origin never
    reaches ``frame-ancestors``.
    """
    if request is None:
        return ""
    origin = request.get(FRAME_ORIGIN_KEY)
    return origin if isinstance(origin, str) else ""


def cookie_attrs(request: web.Request, *, embedded: bool | None = None) -> dict[str, Any]:
    """``set_cookie`` keywords for an auth cookie answering *request*.

    The ordinary posture is ``SameSite=Lax`` with ``Secure`` over https. An
    embedded session served over https gets ``SameSite=None; Secure;
    Partitioned``: a cross-site frame is sent no ``Lax`` cookie at all, and
    ``Partitioned`` (CHIPS) keys the cookie to the framing site, so it never
    joins the owner's own top-level session. Over plain http a browser refuses
    ``SameSite=None`` without ``Secure``, so embedding across sites needs https.
    *embedded* overrides the request's own published state (the refresh handler,
    which no middleware ran for, decides from the refresh token's claims).
    """
    from kiro_crew.dashboard.origin import is_https_request

    https = is_https_request(request)
    is_embedded = bool(frame_origin(request)) if embedded is None else embedded
    if is_embedded and https:
        return {"samesite": "None", "secure": True, "partitioned": True}
    return {"samesite": "Lax", "secure": https}


def set_auth_cookie(
    resp: web.StreamResponse,
    request: web.Request,
    name: str,
    value: str,
    *,
    embedded: bool | None = None,
    **kwargs: Any,
) -> None:
    """Set an ``HttpOnly`` auth cookie with :func:`cookie_attrs`' attributes.

    ``Partitioned`` is added by :func:`mark_partitioned`.
    """
    attrs = cookie_attrs(request, embedded=embedded)
    partitioned = bool(attrs.pop("partitioned", False))
    resp.set_cookie(name, value, httponly=True, **attrs, **kwargs)
    if partitioned:
        mark_partitioned(resp, name)


def mark_partitioned(resp: web.StreamResponse, name: str) -> None:
    """Add ``Partitioned`` (CHIPS) to the cookie *name* already set on *resp*.

    Written here rather than passed to ``set_cookie``: a Python older than 3.14
    has no such ``Morsel`` attribute, and aiohttp then refuses the keyword, so the
    cookie is re-rendered with it instead.
    """
    morsel = resp.cookies[name]
    if _MORSEL_HAS_PARTITIONED:
        morsel["partitioned"] = True
        return
    replacement = _PartitionedMorsel()
    replacement.set(morsel.key, morsel.value, morsel.coded_value)
    replacement.update(morsel)
    dict.__setitem__(resp.cookies, name, replacement)


def shell_redirect(request: web.Request) -> web.Response | None:
    """A 302 to the token's first live component for a stray top-level navigation.

    Only for an embedded session's GET/HEAD of an SPA page outside ``/embed/``;
    every API path, asset and ``/embed/`` page is served as asked.
    """
    if not frame_origin(request):
        return None
    from kiro_crew.dashboard.token_auth_paths import _is_spa_shell_request

    path = request.path
    if path.startswith(EMBED_PATH_PREFIX) or path == EMBED_PATH_PREFIX.rstrip("/"):
        return None
    if "." in path.rsplit("/", 1)[-1] or not _is_spa_shell_request(request):
        return None
    components = request.get(LIVE_COMPONENTS_KEY) or []
    if not components:
        return None
    location = _live_dashboard_prefix() + component_path(components[0])
    return web.Response(status=302, headers={"Location": location})


#: The one route a host key authenticates.
EMBED_TOKENS_PATH = "/api/embed/tokens"


def host_key_bearer(request: web.Request) -> str:
    """The ``kce_`` host key in *request*'s ``Authorization: Bearer``, or ``""``."""
    from kiro_crew.embedding.hosts import looks_like_host_key

    header = request.headers.get("Authorization", "")
    scheme, _, credential = header.partition(" ")
    credential = credential.strip()
    if scheme.lower() != "bearer" or not looks_like_host_key(credential):
        return ""
    return credential


def is_host_key_mint(request: web.Request) -> bool:
    """Whether *request* is a host backend's server-to-server embed mint.

    Such a request skips the cookie gate and the CSRF ``Origin`` check -- it holds
    no cookie and sends no ``Origin`` -- and the mint handler verifies the key.
    Any other request to the route (an owner's dashboard mint) is judged by both.
    """
    return (
        request.path == EMBED_TOKENS_PATH
        and request.method == "POST"
        and bool(host_key_bearer(request))
    )


def embed_chain_live(payload: dict) -> bool:
    """Whether a refresh chain carrying embed claims may still rotate. Synchronous."""
    claims = parse_embed_claims(payload)
    return claims is not None and session_is_live(claims, live_embedding())
