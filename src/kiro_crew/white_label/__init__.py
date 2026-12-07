"""Branding, the white-label half of Crew Anywhere: rename and re-theme a hosted dashboard.

- :mod:`.assets` -- the uploaded logo and favicon under ``<data home>/white_label/``.
- :mod:`.view` -- the payloads the branding and owner routes answer with.
- :mod:`.shell` -- the pre-boot patch of the served ``index.html`` and ``manifest.json``.
- :mod:`.routes` -- the owner routes and the public asset read.

The config section is ``dashboard.white_label``
(:mod:`kiro_crew.config.sections_white_label`). Owning spec:
``docs/system-specs/modules/white-label.md``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.config.sections_white_label import WhiteLabelConfig


def current_config() -> "WhiteLabelConfig":
    """The ``dashboard.white_label`` section in force. Synchronous file I/O.

    The live watcher's snapshot when it is armed, so a hot path reads no file;
    before then (early boot, a CLI host, a test) a ``KiroCrewConfig.load()``.
    """
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = live.snapshot() or KiroCrewConfig.load()
    return cfg.dashboard.white_label


__all__ = ["current_config"]
