"""Private Shared Crews: the sandboxes part. Filled in by its own modules."""

from __future__ import annotations

from aiohttp import web

from kiro_crew.private_crews.context import ServerContext


def install(app: web.Application, ctx: ServerContext) -> None:
    """Register this part's routes, middlewares and background work on ``app``."""
