"""The sandbox reconciler: states, failures, idle stop, keepalive and delete.

Driven pass by pass (``reconcile_once``) against a fake backend and a fake relay
hub, with an injected clock, so nothing here waits on time.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Optional

import pytest

from kiro_crew.private_crews.config import SandboxProfile, parse_config
from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_crews.sandboxes import base
from kiro_crew.private_crews.sandboxes.base import LaunchSpec, SandboxError, SandboxReport
from kiro_crew.private_crews.sandboxes.orchestrator import MAX_FAILURES, SandboxOrchestrator
from kiro_crew.private_crews.store import Crew, Store, StoreError

pytestmark = pytest.mark.asyncio

ISSUER = "https://crews.example.com"


class Clock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class FakeBackend:
    """A backend whose sandbox is a state the test sets; records every call."""

    name = "runner"

    def __init__(self) -> None:
        self.state = base.SANDBOX_MISSING
        self.detail = ""
        self.calls: list[str] = []
        self.secrets: list[dict[str, str]] = []
        self.launches: list[LaunchSpec] = []
        self.start_error: Optional[Exception] = None
        self.start_state = base.SANDBOX_STARTING
        self.destroy_error: Optional[Exception] = None
        self.started = asyncio.Event()

    async def ensure_running(self, crew: Crew, profile: SandboxProfile, launch: LaunchSpec):
        self.calls.append("start")
        self.started.set()
        self.launches.append(launch)
        if self.start_error is not None:
            raise self.start_error
        self.secrets.append(await launch.secrets())
        self.state = self.start_state
        return SandboxReport(self.start_state, "", {"backend": "runner", "n": len(self.calls)})

    async def ensure_stopped(self, crew: Crew, profile: SandboxProfile):
        self.calls.append("stop")
        self.state = base.SANDBOX_STOPPED
        return SandboxReport(base.SANDBOX_STOPPED)

    async def destroy(self, crew: Crew, profile: SandboxProfile) -> None:
        self.calls.append("destroy")
        if self.destroy_error is not None:
            raise self.destroy_error
        self.state = base.SANDBOX_MISSING

    async def status(self, crew: Crew, profile: SandboxProfile):
        self.calls.append("status")
        return SandboxReport(self.state, self.detail)


class KeepaliveFake(FakeBackend):
    name = "e2b"

    def __init__(self) -> None:
        super().__init__()
        self.keepalives = 0

    async def keepalive(self, crew: Crew, profile: SandboxProfile) -> None:
        self.keepalives += 1


class FakeHub:
    def __init__(self) -> None:
        self.connected: set[str] = set()
        self.disconnected: list[tuple[str, int, str]] = []

    def is_connected(self, endpoint_id: str) -> bool:
        return endpoint_id in self.connected

    def connected_people(self, endpoint_id: str) -> int:
        return 0

    async def disconnect(self, endpoint_id: str, *, code: int, reason: str) -> None:
        self.disconnected.append((endpoint_id, code, reason))
        self.connected.discard(endpoint_id)


def _config(tmp_path: Path, idle: int = 60) -> Any:
    return parse_config(
        {
            "public_url": ISSUER,
            "auth": {
                "providers": [
                    {"id": "okta", "issuer": "https://example.okta.com", "client_id": "abc"}
                ]
            },
            "sandboxes": {
                "profiles": [
                    {
                        "id": "std",
                        "backend": "runner",
                        "image": "ghcr.io/example/crew:1",
                        "idle_stop_minutes": idle,
                        "env": {"PLAIN": "1", "MODEL_KEY": "env:PC_TEST_MODEL_KEY"},
                    },
                    {
                        "id": "e2",
                        "backend": "e2b",
                        "e2b": {"api_key": "env:PC_TEST_E2B", "template": "crew"},
                    },
                ]
            },
        },
        tmp_path,
    )


@pytest.fixture()
def clock() -> Clock:
    return Clock()


@pytest.fixture()
def world(tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PC_TEST_MODEL_KEY", "model-secret-value")
    store = Store(tmp_path / "state.db", clock=clock)
    hub = FakeHub()
    ctx = ServerContext(
        config=_config(tmp_path), store=store, signer=None, hub=hub, clock=clock  # type: ignore[arg-type]
    )
    backend = FakeBackend()
    keep = KeepaliveFake()
    orch = SandboxOrchestrator(ctx, {"runner": backend, "e2b": keep}, keepalive_seconds=300)
    owner = store.upsert_member(
        provider="okta",
        issuer="https://example.okta.com",
        subject="ada",
        email="ada@example.com",
        name="Ada",
        groups=(),
        make_admin=False,
    )
    yield ctx, orch, backend, keep, hub, owner
    store.close()


def _crew(ctx: ServerContext, owner, profile: str = "std", kind: str = "personal") -> Crew:
    return ctx.store.create_crew(
        name="c", kind=kind, owner_id=owner.id, profile_id=profile, max_per_owner=10
    )


def _actions(ctx: ServerContext, target: str) -> list[str]:
    return [e.action for e in reversed(ctx.store.audit_entries(limit=500)) if e.target == target]


async def test_a_started_crew_launches_once_and_runs_when_its_host_connects(world) -> None:
    ctx, orch, backend, _keep, hub, owner = world
    crew = _crew(ctx, owner, kind="team")
    crew = await orch.start(crew, actor=owner.id)
    assert crew.desired == "running"
    await orch.reconcile_once()
    crew = ctx.store.crew(crew.id)
    assert backend.calls == ["status", "start"]
    assert crew.state == "starting"
    assert crew.sandbox == {"backend": "runner", "n": 2}
    # The launch carries the contract; the key is minted only through secrets().
    launch = backend.launches[0]
    assert launch.env[base.ENV_URL] == ISSUER
    assert launch.env[base.ENV_KIND] == "team"
    assert launch.env[base.ENV_SHARED_CREW_PREVIEW] == "1"
    assert launch.env[base.ENV_LEASE_HOSTS] == "crews.example.com"
    assert base.ENV_KEY not in launch.env and "MODEL_KEY" not in launch.env
    assert launch.env["PLAIN"] == "1"
    secrets = backend.secrets[0]
    assert secrets["MODEL_KEY"] == "model-secret-value"
    assert ctx.store.crew_for_key(secrets[base.ENV_KEY]).id == crew.id
    assert "pck_" not in repr(launch) and "model-secret" not in repr(launch)

    # Next pass: the sandbox runs, the host is not connected yet.
    backend.state = base.SANDBOX_RUNNING
    await orch.reconcile_once()
    assert ctx.store.crew(crew.id).state == "starting"
    hub.connected.add(crew.endpoint_id)
    await orch.reconcile_once()
    assert ctx.store.crew(crew.id).state == "running"
    assert backend.calls.count("start") == 1
    assert _actions(ctx, crew.id)[:2] == ["crew.start", "crew.launch"]


async def test_three_failed_starts_fail_the_crew_until_an_explicit_start(world) -> None:
    ctx, orch, backend, _keep, _hub, owner = world
    crew = await orch.start(_crew(ctx, owner), actor=owner.id)
    backend.start_error = SandboxError("no runner can pull the image")
    for _ in range(MAX_FAILURES):
        await orch.reconcile_once()
    crew = ctx.store.crew(crew.id)
    assert crew.state == "failed"
    assert crew.state_detail == "no runner can pull the image"
    assert crew.failures == MAX_FAILURES
    assert backend.calls.count("start") == MAX_FAILURES
    assert backend.calls[-1] == "stop", "a given-up Crew's sandbox is stopped"
    # Further passes leave it alone.
    calls = len(backend.calls)
    await orch.reconcile_once()
    assert len(backend.calls) == calls
    # An explicit start resets the count and tries again.
    backend.start_error = None
    crew = await orch.start(crew, actor=owner.id)
    assert crew.failures == 0 and crew.state == "stopped" and crew.state_detail == ""
    await orch.reconcile_once()
    assert ctx.store.crew(crew.id).state == "starting"
    assert "crew.failed" in _actions(ctx, crew.id)


async def test_a_backend_failure_report_is_counted_and_relaunched(world) -> None:
    ctx, orch, backend, _keep, _hub, owner = world
    crew = await orch.start(_crew(ctx, owner), actor=owner.id)
    await orch.reconcile_once()
    backend.state, backend.detail = base.SANDBOX_FAILED, "ImagePullBackOff: not found"
    backend.start_state = base.SANDBOX_FAILED
    await orch.reconcile_once()
    crew = ctx.store.crew(crew.id)
    assert crew.failures == 1, "one failure per pass, the relaunch included"
    assert crew.state_detail == "ImagePullBackOff: not found"
    assert backend.calls.count("start") == 2
    for _ in range(MAX_FAILURES - 1):
        await orch.reconcile_once()
    assert ctx.store.crew(crew.id).state == "failed"


async def test_a_raising_backend_shows_its_kind_not_its_text(world) -> None:
    ctx, orch, backend, _keep, _hub, owner = world
    crew = await orch.start(_crew(ctx, owner), actor=owner.id)
    backend.start_error = RuntimeError("secret-ish internal text")
    await orch.reconcile_once()
    crew = ctx.store.crew(crew.id)
    assert crew.failures == 1
    assert "RuntimeError" in crew.state_detail
    assert "secret-ish" not in crew.state_detail


async def test_stop_stops_the_sandbox_and_closes_the_host_connection(world) -> None:
    ctx, orch, backend, _keep, hub, owner = world
    crew = await orch.start(_crew(ctx, owner), actor=owner.id)
    await orch.reconcile_once()
    backend.state = base.SANDBOX_RUNNING
    hub.connected.add(crew.endpoint_id)
    await orch.reconcile_once()
    crew = await orch.stop(ctx.store.crew(crew.id), actor=owner.id)
    assert crew.desired == "stopped"
    await orch.reconcile_once()
    crew = ctx.store.crew(crew.id)
    assert crew.state == "stopped"
    assert backend.calls[-1] == "stop"
    assert hub.disconnected and hub.disconnected[0][0] == crew.endpoint_id
    assert {"crew.stop", "crew.stopping", "crew.stopped"} <= set(_actions(ctx, crew.id))
    # A stopped Crew is left alone.
    calls = len(backend.calls)
    await orch.reconcile_once()
    assert len(backend.calls) == calls


async def test_an_idle_connected_crew_is_stopped(world, clock: Clock) -> None:
    ctx, orch, backend, _keep, hub, owner = world
    crew = await orch.start(_crew(ctx, owner), actor=owner.id)
    await orch.reconcile_once()
    backend.state = base.SANDBOX_RUNNING
    hub.connected.add(crew.endpoint_id)
    ctx.store.update_crew(crew.id, connected_at=clock.now)
    ctx.store.touch_crew(crew.id)
    clock.now += 59 * 60
    await orch.reconcile_once()
    assert ctx.store.crew(crew.id).desired == "running"
    clock.now += 2 * 60
    await orch.reconcile_once()
    crew = ctx.store.crew(crew.id)
    assert crew.desired == "stopped"
    assert crew.state == "stopped"
    assert "crew.idle_stop" in _actions(ctx, crew.id)


async def test_idle_stop_zero_never_stops(world, clock: Clock, tmp_path: Path) -> None:
    ctx, orch, backend, _keep, hub, owner = world
    ctx.config = _config(tmp_path, idle=0)
    crew = await orch.start(_crew(ctx, owner), actor=owner.id)
    await orch.reconcile_once()
    backend.state = base.SANDBOX_RUNNING
    hub.connected.add(crew.endpoint_id)
    ctx.store.update_crew(crew.id, connected_at=clock.now)
    clock.now += 30 * 86400
    await orch.reconcile_once()
    assert ctx.store.crew(crew.id).desired == "running"


async def test_keepalive_runs_while_connected_and_is_rate_limited(world, clock: Clock) -> None:
    ctx, orch, _backend, keep, hub, owner = world
    crew = await orch.start(_crew(ctx, owner, profile="e2"), actor=owner.id)
    await orch.reconcile_once()
    keep.state = base.SANDBOX_RUNNING
    await orch.reconcile_once()
    assert keep.keepalives == 0, "no keepalive before the Crew connects"
    hub.connected.add(crew.endpoint_id)
    await orch.reconcile_once()
    await orch.reconcile_once()
    assert keep.keepalives == 1
    clock.now += 301
    await orch.reconcile_once()
    assert keep.keepalives == 2


async def test_a_missing_profile_or_backend_fails_with_a_clear_detail(world) -> None:
    ctx, orch, _backend, _keep, _hub, owner = world
    crew = _crew(ctx, owner)
    ctx.store.update_crew(crew.id, profile_id="gone", desired="running")
    await orch.reconcile_once()
    crew = ctx.store.crew(crew.id)
    assert crew.state == "failed"
    assert "'gone' no longer exists" in crew.state_detail
    del orch.backends["e2b"]
    other = _crew(ctx, owner, profile="e2")
    ctx.store.update_crew(other.id, desired="running")
    await orch.reconcile_once()
    assert "no e2b sandbox backend" in ctx.store.crew(other.id).state_detail


async def test_destroy_removes_sandbox_key_connection_and_record(world) -> None:
    ctx, orch, backend, _keep, hub, owner = world
    crew = await orch.start(_crew(ctx, owner), actor=owner.id)
    await orch.reconcile_once()
    key = backend.secrets[0][base.ENV_KEY]
    await orch.destroy(ctx.store.crew(crew.id), actor=owner.id)
    assert backend.calls[-1] == "destroy"
    assert ctx.store.crew(crew.id) is None
    assert ctx.store.crew_for_key(key) is None
    assert hub.disconnected[-1][0] == crew.endpoint_id
    assert any(e.action == "crew.delete" for e in ctx.store.audit_entries(limit=50))


async def test_a_failed_destroy_keeps_the_record(world) -> None:
    ctx, orch, backend, _keep, _hub, owner = world
    crew = await orch.start(_crew(ctx, owner), actor=owner.id)
    backend.destroy_error = SandboxError("the API refused")
    with pytest.raises(StoreError) as caught:
        await orch.destroy(crew, actor=owner.id)
    assert caught.value.code == "sandbox_unavailable"
    kept = ctx.store.crew(crew.id)
    assert kept is not None and kept.state == "failed" and kept.state_detail == "the API refused"


async def test_the_loop_runs_on_wake_and_closes(world) -> None:
    ctx, orch, backend, _keep, _hub, owner = world
    orch.interval = 3600
    crew = _crew(ctx, owner)
    orch.begin()
    try:
        await orch.start(crew, actor=owner.id)
        await asyncio.wait_for(backend.started.wait(), timeout=10)
    finally:
        await orch.close()


async def test_the_loop_reconciles_again_after_each_interval(world) -> None:
    """With no wake, the injected sleeper alone paces the passes."""
    ctx, _orch, backend, _keep, _hub, owner = world
    slept: list[float] = []
    passes = asyncio.Queue[None]()

    async def sleeper(event: asyncio.Event, timeout: float) -> None:
        slept.append(timeout)
        passes.put_nowait(None)
        if len(slept) >= 3:
            await asyncio.Event().wait()  # parked until close() cancels the loop

    orch = SandboxOrchestrator(ctx, {"runner": backend}, interval=42.0, sleeper=sleeper)
    crew = _crew(ctx, owner)
    ctx.store.update_crew(crew.id, desired="running")
    orch.begin()
    try:
        for _ in range(3):
            await asyncio.wait_for(passes.get(), timeout=10)
    finally:
        await orch.close()
    assert slept == [42.0, 42.0, 42.0]
    assert backend.calls.count("status") == 3 and backend.calls.count("start") == 1
