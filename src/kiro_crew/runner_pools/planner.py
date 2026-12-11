"""The placement decision: which runner a session starts on, and why.

Pure: it reads a catalog, a ledger state and the saved environment ids, and
returns a :class:`Plan` with a step-by-step trace. The orchestrator runs it under
the ledger lock and the dashboard runs it unlocked as a preview ("where would my
next chat go?"), so both say the same thing for the same state.

A profile's rules are tried in order. A rule is skipped when its pool is
missing, does not admit the person, already holds the person's per-person cap,
or is at or above the rule's ``spill_at`` utilisation (a full pool reports
``pool_full`` instead); otherwise the rule's
strategy picks among the pool's runners that have a free slot and whose
environment is still saved. The first rule that picks a runner wins.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Callable, Optional

from kiro_crew.runner_pools.catalog import (
    STRATEGY_FIRST_FREE,
    STRATEGY_LEAST_LOADED,
    STRATEGY_ROUND_ROBIN,
    STRATEGY_WEIGHTED,
    PlacementRule,
    Runner,
    RunnerCatalog,
    RunnerPool,
    RunnerProfile,
)
from kiro_crew.runner_pools.ledger import LedgerState

#: Why a rule was skipped, or that it placed the session. Stable codes: the
#: dashboard translates them and the RFC lists them.
STEP_PLACED = "placed"
STEP_POOL_MISSING = "pool_missing"
STEP_NOT_MEMBER = "not_member"
STEP_PERSON_CAP = "person_cap"
STEP_SPILL = "spill"
STEP_POOL_FULL = "pool_full"
STEP_NO_ENVIRONMENT = "no_environment"


@dataclass(frozen=True)
class Step:
    rule: int
    pool: str
    outcome: str
    runner: str = ""
    load: int = 0
    capacity: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "rule": self.rule,
            "pool": self.pool,
            "outcome": self.outcome,
            "runner": self.runner,
            "load": self.load,
            "capacity": self.capacity,
        }


@dataclass
class Plan:
    pool: str = ""
    runner: str = ""
    rule: int = -1
    steps: list[Step] = field(default_factory=list)
    #: The round-robin cursor to store for ``pool`` when this plan is taken.
    cursor: Optional[int] = None

    @property
    def placed(self) -> bool:
        return bool(self.runner)

    def to_dict(self) -> dict[str, object]:
        return {
            "placed": self.placed,
            "pool": self.pool,
            "runner": self.runner,
            "rule": self.rule,
            "steps": [s.to_dict() for s in self.steps],
        }


def plan(
    profile: RunnerProfile,
    catalog: RunnerCatalog,
    state: LedgerState,
    person: str,
    environment_ids: set[str],
    *,
    rng: Callable[[], float] = random.random,
) -> Plan:
    """Where a new session of ``person`` with ``profile`` would start now."""
    result = Plan()
    for index, rule in enumerate(profile.rules):
        pool = catalog.pool(rule.pool)
        if pool is None:
            result.steps.append(Step(index, rule.pool, STEP_POOL_MISSING))
            continue
        load = state.pool_load(pool.id)
        capacity = pool.capacity
        if not pool.admits(person):
            result.steps.append(Step(index, pool.id, STEP_NOT_MEMBER, load=load, capacity=capacity))
            continue
        if pool.max_per_person and state.person_load(pool.id, person) >= pool.max_per_person:
            result.steps.append(Step(index, pool.id, STEP_PERSON_CAP, load=load, capacity=capacity))
            continue
        if load < capacity and load * 100 >= rule.spill_at * capacity:
            result.steps.append(Step(index, pool.id, STEP_SPILL, load=load, capacity=capacity))
            continue
        usable = [r for r in pool.runners if r.profile in environment_ids]
        if not usable:
            result.steps.append(
                Step(index, pool.id, STEP_NO_ENVIRONMENT, load=load, capacity=capacity)
            )
            continue
        free = [r for r in usable if state.load_of(pool.id, r.profile) < r.capacity]
        if not free:
            result.steps.append(Step(index, pool.id, STEP_POOL_FULL, load=load, capacity=capacity))
            continue
        runner, cursor = _pick(rule, pool, free, state, rng)
        result.steps.append(
            Step(index, pool.id, STEP_PLACED, runner=runner.profile, load=load, capacity=capacity)
        )
        result.pool, result.runner, result.rule, result.cursor = (
            pool.id,
            runner.profile,
            index,
            cursor,
        )
        return result
    return result


def _pick(
    rule: PlacementRule,
    pool: RunnerPool,
    free: list[Runner],
    state: LedgerState,
    rng: Callable[[], float],
) -> tuple[Runner, Optional[int]]:
    if rule.strategy == STRATEGY_FIRST_FREE:
        return free[0], None
    if rule.strategy == STRATEGY_ROUND_ROBIN:
        order = [r.profile for r in pool.runners]
        last = state.cursors.get(pool.id, -1)
        free_ids = {r.profile for r in free}
        for step in range(1, len(order) + 1):
            index = (last + step) % len(order)
            if order[index] in free_ids:
                return next(r for r in free if r.profile == order[index]), index
        return free[0], None  # unreachable: ``free`` is non-empty
    if rule.strategy == STRATEGY_WEIGHTED:
        # Weight times free slots, so a runner's share shrinks as it fills.
        weights = [r.weight * (r.capacity - state.load_of(pool.id, r.profile)) for r in free]
        total = sum(weights)
        mark = rng() * total
        for runner, weight in zip(free, weights):
            if mark < weight:
                return runner, None
            mark -= weight
        return free[-1], None
    if rule.strategy == STRATEGY_LEAST_LOADED:
        return (
            min(
                enumerate(free),
                key=lambda pair: (
                    state.load_of(pool.id, pair[1].profile) / pair[1].capacity,
                    pair[0],
                ),
            )[1],
            None,
        )
    raise ValueError(f"unknown strategy {rule.strategy!r}")
