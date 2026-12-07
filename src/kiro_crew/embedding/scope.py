"""What an embedded session may never reach: the owner-admin surface.

An embed token authenticates as the dashboard owner (it is minted by the owner or
by a host key the owner issued), so the ordinary owner gate admits it. The frame
it lives in belongs to another site, though, so everything that administers the
Crew rather than uses it is refused with ``403 {"error": "embed_scope"}``:
configuration and its policy files, Branding, Embedding itself, and every route
that mints or hands out a credential. A refused route answers the same way
whatever its own handler would have done.

Deny by path, because most routes carry no ``route_access`` label yet, and by
action name for the ones that do, so a newly labelled admin route under an
unexpected path is still refused. The two tables are data; the predicate does
not change when a row is added.
"""

from __future__ import annotations

from typing import Final

from kiro_crew.dashboard.route_access import ROUTES

#: Path prefixes refused for every method. Matched on a segment boundary.
REFUSED_PATHS: Final[tuple[str, ...]] = (
    # Crew Anywhere's own administration and minting.
    "/api/embedding",
    "/api/embed/hosts",
    "/api/embed/tokens",
    "/api/white-label",
    # Credential minting and hand-out.
    "/api/token",
    "/api/auth/mobile-link",
    "/api/instances",
    "/api/relay-viewer/token",
    "/api/connected-computers",
    "/api/shared-crew/ssm/invites",
    "/api/shared-crew/tailscale/invites",
    "/api/shared-crew/tailscale/credential",
    "/api/tailnet/mobile",
    "/api/secrets",
    # The Crew API's owner tier.
    "/v1/crew/owner",
)

#: Path prefixes whose reads stay open (the embedded UI renders from them) and
#: whose writes are refused.
REFUSED_WRITE_PATHS: Final[tuple[str, ...]] = (
    "/api/config",
    "/api/security",
    "/api/governance",
    "/api/shared-crew/access",
    "/api/shared-crew/mode",
    "/api/shared-crew/preview",
)

#: Reads under a refused prefix that an embedded page needs before it can paint:
#: the white-label logo and favicon, which are public anyway.
ALLOWED_READS: Final[tuple[str, ...]] = ("/api/white-label/assets",)

#: ``route_access`` action-name prefixes refused for every method.
REFUSED_ACTION_PREFIXES: Final[tuple[str, ...]] = (
    "config.",
    "white_label.",
    "embedding.",
    "embed.tokens.",
    "embed.hosts.",
    "token.",
    "secrets.",
    "security.",
)

_READ_METHODS: Final = frozenset({"GET", "HEAD", "OPTIONS"})


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def _route_action(method: str, pattern: str) -> str:
    entry = ROUTES.get(("GET" if method == "HEAD" else method, pattern))
    return entry.action if entry is not None else ""


def is_refused(method: str, path: str, route_pattern: str = "") -> bool:
    """Whether an embedded session is refused *method* on *path*.

    *route_pattern* is the matched route's canonical pattern, when the caller has
    one, so a labelled route is judged by its action name too.
    """
    method = method.upper()
    if method in _READ_METHODS and any(_under(path, p) for p in ALLOWED_READS):
        return False
    if any(_under(path, p) for p in REFUSED_PATHS):
        return True
    if method not in _READ_METHODS and any(_under(path, p) for p in REFUSED_WRITE_PATHS):
        return True
    action = _route_action(method, route_pattern) if route_pattern else ""
    return bool(action) and action.startswith(REFUSED_ACTION_PREFIXES)
