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
from kiro_crew.private_crews.sandboxes import base, orchestrator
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


def _crew(ctx: ServerContext, owner, profile: str = "std") -> Crew:
    return ctx.store.create_crew(name="c", owner_id=owner.id, profile_id=profile, max_per_owner=10)


def _actions(ctx: ServerContext, target: str) -> list[str]:
    return [e.action for e in reversed(ctx.store.audit_entries(limit=500)) if e.target == target]


async def test_a_started_crew_launches_once_and_runs_when_its_host_connects(world) -> None:
    ctx, orch, backend, _keep, hub, owner = world
    crew = _crew(ctx, owner)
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


class BatchFake(FakeBackend):
    """A backend that also answers many Crews at once, for the Crews it is told to."""

    def __init__(self) -> None:
        super().__init__()
        self.batches: list[list[str]] = []
        self.answers: set[str] = set()
        self.batch_error: Optional[Exception] = None

    async def statuses(self, crews: list[Crew], profile: SandboxProfile):
        self.batches.append([c.id for c in crews])
        if self.batch_error is not None:
            raise self.batch_error
        return {c.id: SandboxReport(self.state, self.detail) for c in crews if c.id in self.answers}


def _batch_world(world) -> tuple[ServerContext, SandboxOrchestrator, BatchFake, Any, Any]:
    ctx, _orch, _backend, keep, hub, owner = world
    batch = BatchFake()
    return ctx, SandboxOrchestrator(ctx, {"runner": batch, "e2b": keep}), batch, hub, owner


async def test_a_full_pass_reads_sandboxes_in_one_batch_and_asks_only_the_rest(world) -> None:
    ctx, orch, batch, hub, owner = _batch_world(world)
    listed, unlisted, idle = (_crew(ctx, owner) for _ in range(3))
    for crew in (listed, unlisted):
        ctx.store.update_crew(crew.id, desired="running", state="starting")
        hub.connected.add(crew.endpoint_id)
    batch.state = base.SANDBOX_RUNNING
    batch.answers = {listed.id}

    await orch.reconcile_once()

    # One batch for the profile, with every Crew that wants to run and no other.
    assert [sorted(b) for b in batch.batches] == [sorted([listed.id, unlisted.id])]
    assert batch.calls == ["status"]
    assert ctx.store.crew(listed.id).state == "running"
    assert ctx.store.crew(unlisted.id).state == "running"
    assert ctx.store.crew(idle.id).state == "stopped"


async def test_a_failed_batch_falls_back_to_asking_each_crew(world) -> None:
    ctx, orch, batch, hub, owner = _batch_world(world)
    crew = _crew(ctx, owner)
    ctx.store.update_crew(crew.id, desired="running", state="starting")
    hub.connected.add(crew.endpoint_id)
    batch.state = base.SANDBOX_RUNNING
    batch.batch_error = SandboxError("the list call failed")

    await orch.reconcile_once()

    assert batch.calls == ["status"]
    assert ctx.store.crew(crew.id).state == "running"


async def test_a_crew_changed_since_the_batch_was_read_is_asked_again(world, clock) -> None:
    ctx, orch, batch, hub, owner = _batch_world(world)
    crew = _crew(ctx, owner)
    ctx.store.update_crew(crew.id, desired="running", state="starting")
    batch.answers = {crew.id}
    batch.state = base.SANDBOX_RUNNING
    real = batch.statuses

    async def statuses_then_restart(crews: list[Crew], profile: SandboxProfile):
        answer = await real(crews, profile)
        # A restart lands between the batch read and the Crew's turn in the pass.
        clock.now += 1
        ctx.store.update_crew(crew.id, state="stopped")
        batch.state = base.SANDBOX_STOPPED
        return answer

    batch.statuses = statuses_then_restart  # type: ignore[method-assign]
    await orch.reconcile_once()

    # The batch said running; the Crew's own answer (stopped) is the one acted on.
    assert batch.calls == ["status", "start"]


async def test_wake_with_a_crew_reconciles_that_crew_alone(world) -> None:
    ctx, orch, batch, _hub, owner = _batch_world(world)
    woken, other = _crew(ctx, owner), _crew(ctx, owner)
    for crew in (woken, other):
        ctx.store.update_crew(crew.id, desired="running", state="starting")
    passes: asyncio.Queue[float] = asyncio.Queue()

    async def sleeper(event: asyncio.Event, timeout: float) -> None:
        passes.put_nowait(timeout)
        await event.wait()

    orch.sleeper = sleeper
    orch.interval = 3600
    orch.begin()
    try:
        assert await asyncio.wait_for(passes.get(), timeout=10) == 3600
        assert len(batch.batches) == 1 and "start" in batch.calls
        batch.calls.clear()
        batch.state = base.SANDBOX_MISSING
        orch.wake(woken.id)
        await asyncio.wait_for(passes.get(), timeout=10)
    finally:
        await orch.close()
    # No second full pass: only the woken Crew was read (alone) and launched again.
    assert len(batch.batches) == 1
    assert batch.calls == ["status", "start"]


async def test_only_the_leader_reconciles_and_another_takes_over_when_it_ends(world, clock) -> None:
    ctx, _orch, batch, _hub, owner = _batch_world(world)
    crew = _crew(ctx, owner)
    ctx.store.update_crew(crew.id, desired="running", state="starting")
    first = SandboxOrchestrator(ctx, {"runner": batch}, leader=True)
    second = SandboxOrchestrator(ctx, {"runner": batch}, leader=True)
    assert await first._leading() and not await second._leading()
    clock.now += orchestrator.LEADER_TTL_SECONDS + 1
    assert await second._leading() and not await first._leading()
    await second.close()
    assert await first._leading()


async def test_a_pass_lets_the_event_loop_run_between_crews(world) -> None:
    _ctx, orch, *_rest = world
    done: list[str] = []

    async def reconcile_crew(crew_id: str) -> None:
        # Never suspends, as a Crew answered from the batch does not.
        done.append(crew_id)

    orch.reconcile_crew = reconcile_crew
    ticks = 0
    stop = asyncio.Event()

    async def ticker() -> None:
        nonlocal ticks
        while not stop.is_set():
            ticks += 1
            await asyncio.sleep(0)

    beat = asyncio.ensure_future(ticker())
    ids = [f"c{i}" for i in range(orchestrator.CONCURRENCY * 20)]
    await orch._reconcile_each(ids)
    stop.set()
    await beat
    assert sorted(done) == sorted(ids)
    # Another task ran at least once for every gate-full of Crews.
    assert ticks >= 20


async def _idle_stopped(world, clock: Clock) -> Crew:
    ctx, orch, backend, _keep, hub, owner = world
    crew = await orch.start(_crew(ctx, owner), actor=owner.id)
    await orch.reconcile_once()
    backend.state = base.SANDBOX_RUNNING
    hub.connected.add(crew.endpoint_id)
    ctx.store.update_crew(crew.id, connected_at=clock.now)
    clock.now += 61 * 60
    await orch.reconcile_once()
    hub.connected.discard(crew.endpoint_id)
    backend.state = base.SANDBOX_STOPPED
    await orch.reconcile_once()
    stopped = ctx.store.crew(crew.id)
    assert stopped.desired == "stopped" and stopped.idle_stopped
    return stopped


async def test_a_crew_stopped_while_idle_is_started_before_its_next_cron_run(
    world, clock: Clock
) -> None:
    ctx, orch, backend, _keep, _hub, _owner = world
    crew = await _idle_stopped(world, clock)
    run_at = clock.now + 3600
    ctx.store.update_crew(crew.id, next_wake_at=run_at)
    starts = backend.calls.count("start")

    clock.now = run_at - orchestrator.SCHEDULE_LEAD_SECONDS - 1
    await orch.reconcile_once()
    assert ctx.store.crew(crew.id).desired == "stopped"

    clock.now = run_at - orchestrator.SCHEDULE_LEAD_SECONDS
    await orch.reconcile_once()
    woken = ctx.store.crew(crew.id)
    assert woken.desired == "running" and woken.woken_for == run_at
    assert backend.calls.count("start") == starts + 1
    assert "crew.schedule_start" in _actions(ctx, crew.id)


async def test_a_crew_a_person_stopped_is_not_woken_by_its_schedule(world, clock: Clock) -> None:
    ctx, orch, _backend, _keep, _hub, owner = world
    crew = await orch.start(_crew(ctx, owner), actor=owner.id)
    await orch.reconcile_once()
    await orch.stop(ctx.store.crew(crew.id), actor=owner.id)
    ctx.store.update_crew(crew.id, next_wake_at=clock.now + 60)
    clock.now += 60
    await orch.reconcile_once()
    assert ctx.store.crew(crew.id).desired == "stopped"
    assert "crew.schedule_start" not in _actions(ctx, crew.id)


async def test_an_idle_crew_with_a_run_coming_up_is_kept_running(world, clock: Clock) -> None:
    ctx, orch, backend, _keep, hub, owner = world
    crew = await orch.start(_crew(ctx, owner), actor=owner.id)
    await orch.reconcile_once()
    backend.state = base.SANDBOX_RUNNING
    hub.connected.add(crew.endpoint_id)
    ctx.store.update_crew(crew.id, connected_at=clock.now)
    # Due 30 minutes after the idle window ends: stopping would only start it again.
    ctx.store.update_crew(crew.id, next_wake_at=clock.now + 61 * 60 + 30 * 60)
    clock.now += 61 * 60
    await orch.reconcile_once()
    assert ctx.store.crew(crew.id).desired == "running"
    # With the next run a day away, the idle stop happens.
    ctx.store.update_crew(crew.id, next_wake_at=clock.now + 86400)
    await orch.reconcile_once()
    assert ctx.store.crew(crew.id).desired == "stopped"
