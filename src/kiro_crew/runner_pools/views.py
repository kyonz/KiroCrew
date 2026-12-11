"""What the dashboard shows of runner pools: the picker rows, live load, a preview.

Read-only helpers shared by the runner routes and the chat environment picker.
Nothing here takes a lease or writes a row.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Optional

from kiro_crew.runner_pools.catalog import RunnerCatalog, RunnerProfile
from kiro_crew.runner_pools.ledger import LedgerState
from kiro_crew.runner_pools.orchestrator import (
    RUNNER_PROFILE_PROVIDER_ID,
    environment_providers,
    ledger_for,
    load_catalog,
)
from kiro_crew.runner_pools.planner import plan


def person_of_request(request: Any) -> str:
    """The person a dashboard request acts for (their Shared Crew principal id)."""
    from kiro_crew.shared_crew.identity import actor_of

    return actor_of(request).principal.id


def person_of_slot(slot: Any, fallback: str = "") -> str:
    """Who a chat's runner use is charged to: its recorded creator, else ``fallback``."""
    from kiro_crew.shared_crew.attribution import slot_attribution
    from kiro_crew.shared_crew.contracts import UNKNOWN_PRINCIPAL_ID

    attribution = slot_attribution(slot)
    creator = getattr(getattr(attribution, "creator", None), "id", "")
    if creator and creator != UNKNOWN_PRINCIPAL_ID:
        return str(creator)
    return fallback


def pool_view(
    catalog: RunnerCatalog, state: LedgerState, environments: Mapping[str, str]
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for pool in catalog.pools:
        runners = []
        for runner in pool.runners:
            runners.append(
                {
                    **runner.to_dict(),
                    "provider": environments.get(runner.profile, ""),
                    "available": runner.profile in environments,
                    "load": state.load_of(pool.id, runner.profile),
                }
            )
        out.append(
            {
                **pool.to_dict(),
                "runners": runners,
                "capacity": pool.capacity,
                "load": state.pool_load(pool.id),
            }
        )
    return out


def lease_view(state: LedgerState, person: Optional[str] = None) -> list[dict[str, Any]]:
    rows = []
    for lease in state.leases.values():
        if person is not None and lease.person != person:
            continue
        rows.append(
            {
                "session_key": lease.owner_key,
                "pool": lease.pool,
                "runner": lease.runner,
                "person": lease.person,
                "profile": lease.profile,
                "holders": len(lease.holders),
                "acquired_at": lease.acquired_at,
                "host": lease.host,
            }
        )
    rows.sort(key=lambda r: (r["acquired_at"], r["session_key"]))
    return rows


def picker_rows(
    catalog: RunnerCatalog,
    state: LedgerState,
    environments: Mapping[str, str],
    person: str,
) -> list[dict[str, Any]]:
    """Runner profiles ``person`` may choose, as chat environment picker rows.

    A profile whose id a Session Environment profile also uses is left out (the
    picker chooses by bare id), as is one no rule of which could ever place the
    person (every pool missing or closed to them).
    """
    rows = []
    for profile in catalog.profiles_for(person):
        if profile.id in environments:
            continue
        pools = [catalog.pool(r.pool) for r in profile.rules]
        open_pools = [p for p in pools if p is not None and p.admits(person)]
        if not open_pools:
            continue
        capacity = sum(p.capacity for p in open_pools)
        load = sum(state.pool_load(p.id) for p in open_pools)
        rows.append(
            {
                "id": profile.id,
                "name": profile.name,
                "provider": RUNNER_PROFILE_PROVIDER_ID,
                "workdir": "",
                "shared": profile.shared,
                "pools": [p.id for p in open_pools],
                "capacity": capacity,
                "load": load,
                "next": plan(profile, catalog, state, person, set(environments)).to_dict(),
            }
        )
    return rows


def preview(home: Path, section: Any, profile: RunnerProfile, person: str) -> dict[str, Any]:
    catalog = load_catalog(home)
    state = ledger_for(home).snapshot()
    return plan(profile, catalog, state, person, set(environment_providers(section))).to_dict()


def runner_picker_rows(home: Path, section: Any, person: str) -> list[dict[str, Any]]:
    """Picker rows for ``person`` from the stored catalog and ledger."""
    catalog = load_catalog(home)
    if not catalog.profiles:
        return []
    state = ledger_for(home).snapshot()
    return picker_rows(catalog, state, environment_providers(section), person)
