"""Private Shared Crews: the sandboxes part.

Three backends run a Crew's sandbox, chosen by its profile's ``backend``:
registered runners (:mod:`.runners`, agent :mod:`.runner_agent`), Kubernetes
(:mod:`.kubernetes`) and E2B-compatible APIs (:mod:`.e2b`). All three start the
same thing (:mod:`.base`, the launch contract), a sandbox running
``kirocrew private-crews join`` (:mod:`.join`), and one reconciler drives them
(:mod:`.orchestrator`). Contract: ``docs/system-specs/modules/private-crews.md``
section 4.
"""

from __future__ import annotations

from typing import Any

from aiohttp import web

from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_crews.sandboxes.base import SandboxBackend
from kiro_crew.private_crews.sandboxes.orchestrator import SandboxOrchestrator
from kiro_crew.private_crews.sandboxes.runners import RunnerApi, RunnerBackend, RunnerQueue

ORCHESTRATOR_KEY: web.AppKey[SandboxOrchestrator] = web.AppKey("private_crews_orchestrator")


def build_backends(ctx: ServerContext, queue: RunnerQueue) -> dict[str, SandboxBackend]:
    """One backend per kind the configured profiles use, built only when used."""
    kinds = {profile.backend for profile in ctx.config.profiles}
    backends: dict[str, SandboxBackend] = {}
    if "runner" in kinds:
        backends["runner"] = RunnerBackend(ctx, queue)
    if "kubernetes" in kinds:
        from kiro_crew.private_crews.sandboxes.kubernetes import KubernetesBackend

        backends["kubernetes"] = KubernetesBackend()
    if "e2b" in kinds:
        from kiro_crew.private_crews.sandboxes.e2b import E2BBackend

        backends["e2b"] = E2BBackend()
    return backends


def install(app: web.Application, ctx: ServerContext) -> None:
    """Build the backends and the reconciler, register the runner API, run the loop."""
    queue: RunnerQueue
    if ctx.cluster is not None:
        from kiro_crew.private_crews.sandboxes.cluster_routing import ClusterRunnerQueue

        queue = ClusterRunnerQueue(ctx, ctx.cluster)
    else:
        queue = RunnerQueue()
    backends = build_backends(ctx, queue)
    # Leader-leased, so server processes sharing one database reconcile once.
    orchestrator = SandboxOrchestrator(ctx, backends, leader=True)
    # A context that already names an orchestrator (a test's fake) keeps it; the
    # runner API still serves, so runners can register against it.
    if ctx.orchestrator is None:
        if ctx.cluster is not None:
            from kiro_crew.private_crews.sandboxes.cluster_routing import (
                LeaderRoutedOrchestrator,
            )

            # Lifecycle calls run on the leader, wherever the request landed.
            ctx.orchestrator = LeaderRoutedOrchestrator(ctx, orchestrator, ctx.cluster)
        else:
            ctx.orchestrator = orchestrator
    ctx.extras[__name__] = {"queue": queue, "backends": backends}
    app[ORCHESTRATOR_KEY] = orchestrator
    RunnerApi(ctx, queue).install(app)

    async def on_startup(_app: web.Application) -> None:
        if ctx.orchestrator is orchestrator or getattr(ctx.orchestrator, "local", None) is (
            orchestrator
        ):
            orchestrator.begin()

    async def on_cleanup(_app: web.Application) -> None:
        await orchestrator.close()
        for backend in backends.values():
            close: Any = getattr(backend, "close", None)
            if close is not None:
                await close()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
