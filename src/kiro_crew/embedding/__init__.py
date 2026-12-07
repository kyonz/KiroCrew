"""Embedding: third-party consoles frame selected dashboard components.

The Embedding half of Crew Anywhere. An owner turns ``dashboard.embedding`` on,
names the exact origins that may frame the dashboard, and mints short-lived embed
tokens (from the dashboard, the CLI, or a host backend holding a host key). A
token's ``embed_*`` claims scope the framed session: which origin may frame it,
which components it opens, and that no owner-admin action is reachable from it.

The package imports nothing at import time, so the config loader can read the
catalogue and the origin rules without pulling in the dashboard.
Spec: ``docs/system-specs/modules/embedding.md``.
"""
