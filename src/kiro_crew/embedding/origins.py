"""Strict validation of the origins allowed to frame the dashboard.

An allowed origin becomes a CSP ``frame-ancestors`` source and the only page that
may hold an embedded session, so it is an exact origin and nothing wider: a
scheme, a host and an optional port. No wildcard, no path, no query, no userinfo,
no IPv6 literal (a CSP host-source cannot express one, see
``dashboard.origin.frame_ancestors_value``). ``https`` is required except for the
two loopback names a developer serves a console from.
"""

from __future__ import annotations

import re
from typing import Final

#: The most origins one list may hold (``dashboard.embedding.allowed_origins`` and a
#: host key's own list alike).
MAX_ORIGINS: Final = 32

#: Longest origin text accepted, before normalisation.
MAX_ORIGIN_CHARS: Final = 255

#: Hosts that may be served over plain ``http``.
_HTTP_HOSTS: Final = frozenset({"localhost", "127.0.0.1"})

_ORIGIN_RE: Final = re.compile(r"(https?)://([a-z0-9.-]+)(?::([0-9]{1,5}))?/?")
_LABEL_RE: Final = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_DEFAULT_PORTS: Final = {"http": 80, "https": 443}


class OriginError(ValueError):
    """An origin that cannot be allowed. The message is safe to show the owner."""


def normalize_origin(value: object) -> str:
    """Return *value* as a canonical origin, or raise :class:`OriginError`.

    Canonical means lower case, the default port dropped (a browser's ``Origin``
    header omits it) and no trailing slash, so the stored value compares equal to
    the ``Origin`` a browser sends.
    """
    if not isinstance(value, str):
        raise OriginError("an origin must be a string")
    text = value.strip()
    if not text or len(text) > MAX_ORIGIN_CHARS:
        raise OriginError(f"an origin must be 1 to {MAX_ORIGIN_CHARS} characters")
    match = _ORIGIN_RE.fullmatch(text.lower())
    if match is None:
        raise OriginError(
            "an origin is a scheme, a host and an optional port, such as "
            "https://console.example.com, with no wildcard, path or query"
        )
    scheme, host, port_text = match.group(1), match.group(2), match.group(3)
    labels = host.split(".")
    if not all(_LABEL_RE.fullmatch(label) for label in labels):
        raise OriginError(f"{host!r} is not a valid host name")
    if scheme == "http" and host not in _HTTP_HOSTS:
        raise OriginError("an origin must use https, except http://localhost and 127.0.0.1")
    port: int | None = None
    if port_text is not None:
        port = int(port_text)
        if not 1 <= port <= 65535:
            raise OriginError("a port must be between 1 and 65535")
        if port == _DEFAULT_PORTS[scheme]:
            port = None
    return f"{scheme}://{host}:{port}" if port is not None else f"{scheme}://{host}"


def normalize_origin_list(value: object) -> list[str]:
    """Validate a whole list of origins; raise :class:`OriginError` on the first bad one.

    Duplicates (after normalisation) collapse to one entry, first spelling's place.
    """
    if not isinstance(value, list):
        raise OriginError("origins must be a list of strings")
    if len(value) > MAX_ORIGINS:
        raise OriginError(f"at most {MAX_ORIGINS} origins are allowed")
    out: list[str] = []
    for item in value:
        origin = normalize_origin(item)
        if origin not in out:
            out.append(origin)
    return out


def is_https_origin(origin: str) -> bool:
    """Whether *origin* is served over https (so cross-site cookies can reach it)."""
    return origin.startswith("https://")
