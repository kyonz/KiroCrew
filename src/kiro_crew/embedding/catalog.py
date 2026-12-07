"""The embeddable component catalogue and the ``postMessage`` protocol id.

Fixed on both sides of the contract: the dashboard's ``/embed/*`` routes and the
embed SDK name components by these ids. A config ``components`` list and a
token's ``embed_components`` claim may only name ids from :data:`COMPONENTS`.
"""

from __future__ import annotations

from typing import Final

#: The ``protocol`` field of every embed message and of the catalogue answer.
PROTOCOL: Final = "kirocrew-embed/1"

#: The path prefix every embedded surface lives under.
EMBED_PATH_PREFIX: Final = "/embed/"

#: ``(id, path)`` in catalogue order. The first entry is the default component.
COMPONENTS: Final[tuple[tuple[str, str], ...]] = (
    ("chat", "/embed/chat"),
    ("sessions", "/embed/sessions"),
    ("settings", "/embed/settings"),
    ("projects", "/embed/projects"),
    ("channels", "/embed/channels"),
)

COMPONENT_IDS: Final[tuple[str, ...]] = tuple(cid for cid, _ in COMPONENTS)

_PATHS: Final[dict[str, str]] = dict(COMPONENTS)


def component_path(component_id: str) -> str:
    """The ``/embed/...`` path of *component_id*. ``KeyError`` for an unknown id."""
    return _PATHS[component_id]


def enabled_components(configured: "list[str] | tuple[str, ...]") -> list[str]:
    """The ids a config ``components`` allowlist enables, in catalogue order.

    An empty allowlist enables every component.
    """
    if not configured:
        return list(COMPONENT_IDS)
    allowed = set(configured)
    return [cid for cid in COMPONENT_IDS if cid in allowed]


def catalog_entries(enabled: bool, configured: "list[str] | tuple[str, ...]") -> list[dict]:
    """``[{"id", "path", "enabled"}]`` for every catalogue component."""
    on = set(enabled_components(configured)) if enabled else set()
    return [{"id": cid, "path": path, "enabled": cid in on} for cid, path in COMPONENTS]
