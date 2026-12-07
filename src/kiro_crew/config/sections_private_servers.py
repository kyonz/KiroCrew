"""The ``private_servers`` section: Private Shared Crews servers this person connected.

``private_servers.servers`` lists each self-hosted Private Shared Crews server
(:mod:`kiro_crew.private_crews`) the person connected this gateway to, as
``{id, url, name}``: the server's base URL and the product name it gave when it
was connected. The member API token each connection uses is never here: it is
in the gateway's secrets vault under ``private-server.<id>``
(:mod:`kiro_crew.private_servers.store`). The list is written by Settings >
Remote Crew > Private servers (connect, disconnect) and read on every request,
so a change needs no restart.

An entry that breaks the shape below is left out with a warning, never fatal: a
hand-edited file still loads.

An owner of the :mod:`kiro_crew.config.sections` facade; it never imports the facade.
"""

from __future__ import annotations

import logging
import re as _re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit as _urlsplit

from kiro_crew.config.fields import _meta

logger = logging.getLogger("kiro_crew.config.loader")

#: The most servers one gateway keeps.
MAX_PRIVATE_SERVERS = 16
MAX_SERVER_NAME_CHARS = 64
MAX_SERVER_URL_CHARS = 512
SERVER_ID_RE = _re.compile(r"ps-[0-9a-f]{12}")
_SERVER_TEXT_CONTROL_RE = _re.compile(r"[\x00-\x1f\x7f]")


@dataclass
class PrivateServersConfig:
    """The Private Shared Crews servers this gateway lists Crews from."""

    servers: list[dict[str, Any]] = field(
        default_factory=list,
        metadata=_meta(
            "Private Servers",
            "Self-hosted Private Shared Crews servers you connected this Kiro Crew to, "
            "each {id, url, name}: the server's base URL (https://, or http:// on this "
            "machine's loopback) and the name it showed when you connected. Their "
            "Crews show under Remote Crews, labelled with that name. Connect and "
            "disconnect in Settings > Remote Crew > Private servers, which keeps each "
            "connection's sign-in in the secrets vault, never here; an entry without "
            "one asks you to connect again. Read on every request; no restart.",
        ),
    )


def normalize_server_url(raw: object) -> str | None:
    """*raw* as ``scheme://host[:port]`` with no trailing slash, or ``None`` when unusable.

    ``https://`` anywhere; ``http://`` only on loopback, where a local trial
    server runs. No user info, query or fragment; a path is not a server URL.
    """
    if not isinstance(raw, str):
        return None
    text = raw.strip().rstrip("/")
    if not text or len(text) > MAX_SERVER_URL_CHARS or _SERVER_TEXT_CONTROL_RE.search(text):
        return None
    try:
        parts = _urlsplit(text)
        port = parts.port
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if (
        not host
        or parts.username is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        return None
    # Imported here, like hashlib below: the sections facade binds every global its
    # owners hold, so an owner keeps to the names the facade already imports.
    from kiro_crew.relay_client.protocol import is_loopback_host

    if parts.scheme == "http" and not is_loopback_host(host):
        return None
    if parts.scheme not in ("http", "https"):
        return None
    default = 443 if parts.scheme == "https" else 80
    shown = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{shown}" + (f":{port}" if port not in (None, default) else "")


def server_id_for(url: str) -> str:
    """The stable id of a normalized server URL: its vault entry and route key."""
    import hashlib

    return "ps-" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]


def private_server_rows(raw: object) -> list[dict[str, str]]:
    """The usable ``{id, url, name}`` rows of a raw ``private_servers.servers``."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        logger.warning("private_servers.servers ignored: it must be a list")
        return []
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in raw:
        url = normalize_server_url(entry.get("url") if isinstance(entry, dict) else None)
        name = entry.get("name") if isinstance(entry, dict) else None
        if url is None:
            logger.warning("private_servers.servers: left out an entry with no usable url")
            continue
        sid = server_id_for(url)
        if sid in seen:
            continue
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name) > MAX_SERVER_NAME_CHARS
            or _SERVER_TEXT_CONTROL_RE.search(name)
        ):
            name = _urlsplit(url).hostname or url
        seen.add(sid)
        rows.append({"id": sid, "url": url, "name": name.strip()})
        if len(rows) == MAX_PRIVATE_SERVERS:
            break
    return rows


def private_servers_config_from(raw: object) -> PrivateServersConfig:
    """Build :class:`PrivateServersConfig` from a raw ``private_servers`` section."""
    data = raw if isinstance(raw, dict) else {}
    return PrivateServersConfig(servers=private_server_rows(data.get("servers")))
