"""The launch-path seam: place a chat on a runner, re-admit it, release it.

``coder.session_launch.prepare_for_session`` calls in here before it prepares
any compute:

* a choice row recorded as :data:`RUNNER_PROFILE_PROVIDER_ID` is *unplaced*:
  :func:`place_session` runs the planner under the ledger lock, takes a lease,
  and rewrites the row to name the chosen environment profile and its provider,
  keeping the pool, runner profile and person on it. From then on the session is
  an ordinary Session Environments session pinned to that runner: its files live
  there, so a later start never moves it, whatever the pool's load.
* a concrete row that carries a pool is *placed*: :func:`admit_placed_session`
  takes the runner's lease again for the new runtime (a subagent joins its root's
  lease instead), waiting or refusing by its profile's ``when_full`` when the
  runner is full.

The lease is released when the runtime that took it ends
(:func:`release_session`, called from ``session_environment.forget_remote_workspace``)
or, when the start fails before a runtime exists, by the caller.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Optional

# The provider tag of a choice row naming a runner profile not yet placed; spelled
# once, beside the other choice providers.
from kiro_crew.coder.session_launch import RUNNER_PROFILE_PROVIDER_ID  # noqa: F401
from kiro_crew.runner_pools.catalog import (
    WHEN_FULL_WAIT,
    RunnerCatalog,
    RunnerCatalogStore,
    RunnerProfile,
    catalog_path,
)
from kiro_crew.runner_pools.ledger import LeaseLedger, ledger_path
from kiro_crew.runner_pools.planner import Plan, plan
from kiro_crew.session_environment import SessionEnvironmentUnavailable, report_start_stage

logger = logging.getLogger(__name__)

#: Choice-row keys a placed session carries (beside provider and configuration).
PLACEMENT_KEYS: tuple[str, ...] = ("pool", "runner_profile", "person")
#: How often a waiting start looks for a free runner again.
WAIT_POLL_SECS = 2.0

#: Session keys whose live runtime holds (or joined) a lease in this process.
_held: set[str] = set()
_HELD_MAX = 4096


class RunnerUnavailable(SessionEnvironmentUnavailable):
    """No runner could take the session; the message says which rule refused."""


def environment_providers(section: Any) -> dict[str, str]:
    """Every saved, unambiguous Session Environment profile id -> its provider."""
    from kiro_crew.session_environments.routing import _provider_ids_of, ambiguous_profile_ids

    ambiguous = ambiguous_profile_ids(section)
    out: dict[str, str] = {}
    by_provider = _provider_ids_of(section)
    if not getattr(section, "coder_url", ""):
        # A Coder profile without a Coder URL cannot start; the picker hides it too.
        by_provider = {k: v for k, v in by_provider.items() if k != "coder"}
    for provider, ids in by_provider.items():
        for profile_id in ids:
            if profile_id not in ambiguous:
                out[profile_id] = provider
    return out


def load_catalog(home: Path) -> RunnerCatalog:
    return RunnerCatalogStore(catalog_path(home)).load()


def ledger_for(home: Path) -> LeaseLedger:
    return LeaseLedger(ledger_path(home))


def refusal_text(profile: RunnerProfile, result: Plan) -> str:
    """One sentence naming why each rule of ``profile`` placed nothing."""
    reasons = {
        "pool_missing": "pool {pool} is not saved",
        "not_member": "you are not a member of pool {pool}",
        "person_cap": "you already hold your share of pool {pool}",
        "spill": "pool {pool} is past this rule's limit ({load} of {capacity} in use)",
        "pool_full": "every runner of pool {pool} is busy ({load} of {capacity} in use)",
        "no_environment": "no runner of pool {pool} names a saved Session Environment",
    }
    parts = [
        reasons.get(step.outcome, "pool {pool} placed nothing").format(
            pool=step.pool, load=step.load, capacity=step.capacity
        )
        for step in result.steps
    ]
    detail = "; ".join(parts) if parts else "it has no rules"
    return f"no runner of profile {profile.name!r} is free: {detail}"


def _remember(session_key: str) -> None:
    if len(_held) >= _HELD_MAX:
        _held.pop()
    _held.add(session_key)


def _try_place(
    ledger: LeaseLedger,
    catalog: RunnerCatalog,
    profile: RunnerProfile,
    environments: Mapping[str, str],
    session_key: str,
    person: str,
) -> Plan:
    with ledger.transaction() as state:
        # A start that took a lease and failed before writing its row must not
        # count against its own retry.
        state.leases.pop(session_key, None)
        result = plan(profile, catalog, state, person, set(environments))
        if result.placed:
            state.leases[session_key] = ledger.new_lease(
                session_key, result.pool, result.runner, person, profile.id, session_key
            )
            if result.cursor is not None:
                state.cursors[result.pool] = result.cursor
        return result


async def _wait_or_refuse(
    attempt: Callable[[], Awaitable[Optional[str]]],
    profile: Optional[RunnerProfile],
    session_key: str,
    *,
    clock: Callable[[], float],
    sleep: Callable[[float], Awaitable[None]],
) -> None:
    """Run ``attempt`` until it returns None (done); refuse with its last text,
    at once, or after the profile's ``wait_secs`` when it waits."""
    deadline = None
    if profile is not None and profile.when_full == WHEN_FULL_WAIT:
        deadline = clock() + profile.wait_secs
    while True:
        refusal = await attempt()
        if refusal is None:
            return
        if deadline is None or clock() >= deadline:
            raise RunnerUnavailable(refusal)
        report_start_stage(session_key, "waiting_for_runner")
        await sleep(min(WAIT_POLL_SECS, max(0.0, deadline - clock())))


async def place_session(
    home: Path,
    section: Any,
    choices: Any,
    session_key: str,
    runner_profile_id: str,
    person: str,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> tuple[str, str]:
    """Place an unplaced chat; ``(environment profile id, provider)``.

    Raises :class:`RunnerUnavailable` when no rule finds a free runner (after
    waiting, for a profile that waits), and when the profile is gone or is not
    the person's to use.
    """
    catalog = await asyncio.to_thread(load_catalog, home)
    profile = catalog.profile(runner_profile_id)
    if profile is None:
        raise RunnerUnavailable(
            f"runner profile {runner_profile_id!r} is no longer saved; choose this "
            "chat's environment again"
        )
    if not profile.visible_to(person):
        raise RunnerUnavailable(f"runner profile {profile.name!r} belongs to someone else")
    environments = environment_providers(section)
    ledger = ledger_for(home)
    placed: list[Plan] = []

    async def attempt() -> Optional[str]:
        result = await asyncio.to_thread(
            _try_place, ledger, catalog, profile, environments, session_key, person
        )
        if result.placed:
            placed.append(result)
            return None
        return refusal_text(profile, result)

    await _wait_or_refuse(attempt, profile, session_key, clock=clock, sleep=sleep)
    result = placed[-1]
    provider = environments[result.runner]
    try:
        await asyncio.to_thread(
            choices.set,
            session_key,
            result.runner,
            provider,
            placement={"pool": result.pool, "runner_profile": profile.id, "person": person},
        )
    except BaseException:
        await asyncio.to_thread(ledger.release, session_key)
        raise
    _remember(session_key)
    logger.info(
        "runner pools: placed %s on runner %s of pool %s (rule %d of profile %s)",
        session_key,
        result.runner,
        result.pool,
        result.rule + 1,
        profile.id,
    )
    return result.runner, provider


def _readmit(
    ledger: LeaseLedger,
    catalog: RunnerCatalog,
    session_key: str,
    runner: str,
    placement: Mapping[str, str],
) -> Optional[str]:
    """Take ``runner``'s lease again for a placed root session; None when taken,
    else the refusal text (the runner is full)."""
    pool_id = placement.get("pool", "")
    person = placement.get("person", "")
    with ledger.transaction() as state:
        lease = state.leases.get(session_key)
        if lease is not None:
            if session_key not in lease.holders:
                state.leases[session_key] = replace(lease, holders=(*lease.holders, session_key))
            return None
        pool = catalog.pool(pool_id)
        configured = next((r for r in pool.runners if r.profile == runner), None) if pool else None
        # A runner taken out of its pool (or a pool removed) no longer has a
        # capacity to hold; its sessions still run where their files are.
        if configured is not None and state.load_of(pool_id, runner) >= configured.capacity:
            return (
                f"runner {runner!r} of pool {pool_id!r} is busy "
                f"({state.load_of(pool_id, runner)} of {configured.capacity} in use); "
                "this chat's files are there, so it waits for that runner"
            )
        state.leases[session_key] = ledger.new_lease(
            session_key,
            pool_id,
            runner,
            person,
            placement.get("runner_profile", ""),
            session_key,
        )
        return None


async def admit_placed_session(
    home: Path,
    session_key: str,
    owner_key: str,
    runner: str,
    placement: Mapping[str, str],
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Hold the lease for a placed session's new runtime.

    A subagent joins its root's lease, when the root holds one; otherwise it
    runs on the root's workspace without a lease of its own (the root's next
    start takes it again).
    """
    if not placement.get("pool"):
        return
    ledger = ledger_for(home)
    if owner_key != session_key:
        joined = await asyncio.to_thread(ledger.join, owner_key, session_key)
        if joined is not None:
            _remember(session_key)
        return
    catalog = await asyncio.to_thread(load_catalog, home)
    profile = catalog.profile(placement.get("runner_profile", ""))

    async def attempt() -> Optional[str]:
        return await asyncio.to_thread(_readmit, ledger, catalog, session_key, runner, placement)

    await _wait_or_refuse(attempt, profile, session_key, clock=clock, sleep=sleep)
    _remember(session_key)


def release_session(session_key: Optional[str]) -> None:
    """The runtime of ``session_key`` ended: drop its hold on any lease.

    Free when this process holds nothing for the key, so it is safe to call for
    every runtime end. Runs the locked write on a worker thread when an event
    loop is running, so a runtime's end never blocks the loop on the ledger lock.
    """
    if not session_key or session_key not in _held:
        return
    _held.discard(session_key)

    def release() -> None:
        from kiro_crew.config.paths import data_home

        try:
            ledger_for(data_home()).release(session_key)
        except Exception:  # noqa: BLE001 -- a runtime's end must not raise; the sweep recovers
            logger.warning("runner pools: could not release %s", session_key, exc_info=True)

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        release()
        return
    task = loop.create_task(asyncio.to_thread(release))
    _release_tasks.add(task)
    task.add_done_callback(_release_tasks.discard)


_release_tasks: set[asyncio.Task[None]] = set()


async def release_failed_start(session_key: str) -> None:
    """A start that took a lease failed before its runtime existed."""
    if session_key not in _held:
        return
    _held.discard(session_key)
    from kiro_crew.config.paths import data_home

    def release() -> None:
        ledger_for(data_home()).release(session_key)

    # Shielded: this runs while a cancelled start unwinds, and the lease must go.
    await asyncio.shield(asyncio.to_thread(release))


def reset_for_tests() -> None:
    _held.clear()
