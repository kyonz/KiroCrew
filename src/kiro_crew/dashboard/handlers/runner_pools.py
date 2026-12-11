"""Runner pools and runner profiles: the catalog, live load, leases and previews.

Every route passes the owner dashboard gate (a Shared Crew teammate passes it
too: ``shared_crew.teammate_access``) and reports the feature off while the
Session Environments developer flag is off. Within that gate a runner profile is
shared (``owner`` empty) or one person's: a person edits and deletes only their
own personal profiles, and sees only shared ones and their own.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from aiohttp import web

from kiro_crew.dashboard.handlers._shared import read_bounded_json, require_owner_dashboard_request

logger = logging.getLogger(__name__)

_MAX_BODY = 256 * 1024


def _enabled() -> bool:
    from kiro_crew.session_environment import session_environments_enabled

    return session_environments_enabled()


def _feature_off() -> web.Response:
    return web.json_response(
        {
            "error": "runner pools are part of Session Environments, which this gateway "
            "has not turned on",
            "code": "feature_off",
        },
        status=409,
    )


def _section() -> Any:
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig

    config = live.snapshot()
    if config is None:
        config = KiroCrewConfig.load()
    return config.session_environments


def _home() -> Any:
    from kiro_crew.config.paths import data_home

    return data_home()


def _store() -> Any:
    from kiro_crew.runner_pools.catalog import RunnerCatalogStore, catalog_path

    return RunnerCatalogStore(catalog_path(_home()))


def _audit(request: web.Request, operation: str, resources: str) -> None:
    from kiro_crew.sel import sel

    sel().log_api_access(
        caller=str(request.get("user") or "dashboard"),
        operation=operation,
        outcome="allowed",
        resources=resources[:300],
    )


def _overview(person: str) -> dict[str, Any]:
    from kiro_crew.runner_pools.orchestrator import environment_providers, ledger_for
    from kiro_crew.runner_pools.views import lease_view, picker_rows, pool_view

    home = _home()
    catalog = _store().load()
    section = _section()
    environments = environment_providers(section)
    state = ledger_for(home).snapshot()
    return {
        "enabled": True,
        "person": person,
        "pools": pool_view(catalog, state, environments),
        "profiles": [
            {**p.to_dict(), "mine": p.owner == person} for p in catalog.profiles_for(person)
        ],
        "choosable": picker_rows(catalog, state, environments, person),
        "default_profile": catalog.default_profile,
        "environments": [{"id": k, "provider": v} for k, v in sorted(environments.items())],
        "leases": lease_view(state),
    }


async def api_runners_get(request: web.Request) -> web.Response:
    if (refusal := await require_owner_dashboard_request(request, "runners.read")) is not None:
        return refusal
    if not _enabled():
        return web.json_response({"enabled": False})
    from kiro_crew.runner_pools.views import person_of_request

    person = person_of_request(request)
    return web.json_response(await asyncio.to_thread(_overview, person))


def _error(exc: Exception, code: str = "invalid_catalog", status: int = 400) -> web.Response:
    return web.json_response({"error": str(exc), "code": code}, status=status)


async def api_runner_pools_put(request: web.Request) -> web.Response:
    """Replace every pool and the default runner profile in one write."""
    if (
        refusal := await require_owner_dashboard_request(request, "runners.pools_write")
    ) is not None:
        return refusal
    if not _enabled():
        return _feature_off()
    body, error = await read_bounded_json(request, max_bytes=_MAX_BODY)
    if error is not None:
        return error
    assert body is not None
    if not isinstance(body, dict) or not isinstance(body.get("pools"), list):
        return _error(ValueError("pools must be a list"), "invalid_request")
    from kiro_crew.runner_pools.catalog import RunnerCatalog, RunnerCatalogError, validate_pool
    from kiro_crew.runner_pools.orchestrator import environment_providers
    from kiro_crew.runner_pools.views import person_of_request

    try:
        pools = tuple(validate_pool(p, i) for i, p in enumerate(body["pools"]))
    except RunnerCatalogError as exc:
        return _error(exc)
    default = body.get("default_profile")
    if default is not None and not isinstance(default, str):
        return _error(ValueError("default_profile must be a string"), "invalid_request")

    def change(before: RunnerCatalog) -> RunnerCatalog:
        return RunnerCatalog(
            pools=pools,
            profiles=before.profiles,
            default_profile=before.default_profile if default is None else default,
        )

    def write() -> RunnerCatalog:
        environments = set(environment_providers(_section()))
        return _store().update(change, environments)

    try:
        await asyncio.to_thread(write)
    except RunnerCatalogError as exc:
        return _error(exc)
    _audit(request, "runners.pools_write", f"pools={','.join(p.id for p in pools)}")
    return web.json_response(await asyncio.to_thread(_overview, person_of_request(request)))


async def api_runner_profile_put(request: web.Request) -> web.Response:
    """Create or replace one runner profile.

    ``shared: true`` stores it for everyone; otherwise it is the caller's own. A
    personal profile of someone else is refused, and an existing profile keeps
    its sharing unless the body names it again.
    """
    if (
        refusal := await require_owner_dashboard_request(request, "runners.profile_write")
    ) is not None:
        return refusal
    if not _enabled():
        return _feature_off()
    body, error = await read_bounded_json(request, max_bytes=_MAX_BODY)
    if error is not None:
        return error
    assert body is not None
    if not isinstance(body, dict):
        return _error(ValueError("body must be an object"), "invalid_request")
    from kiro_crew.runner_pools.catalog import RunnerCatalog, RunnerCatalogError, validate_profile
    from kiro_crew.runner_pools.orchestrator import environment_providers
    from kiro_crew.runner_pools.views import person_of_request

    person = person_of_request(request)
    profile_id = request.match_info["profile"]
    shared = body.get("shared")
    if shared is not None and not isinstance(shared, bool):
        return _error(ValueError("shared must be true or false"), "invalid_request")
    fields = {k: v for k, v in body.items() if k != "shared"}
    fields["id"] = profile_id

    def change(before: RunnerCatalog) -> RunnerCatalog:
        existing = before.profile(profile_id)
        if existing is not None and not existing.shared and existing.owner != person:
            raise PermissionError("this runner profile belongs to someone else")
        if shared is None:
            is_shared = existing.shared if existing is not None else False
        else:
            is_shared = shared
        fields["owner"] = "" if is_shared else person
        profile = validate_profile(fields)
        profiles = [p for p in before.profiles if p.id != profile_id]
        index = next(
            (i for i, p in enumerate(before.profiles) if p.id == profile_id), len(profiles)
        )
        profiles.insert(index, profile)
        default = before.default_profile
        if default == profile_id and not profile.shared:
            # A personal profile cannot be everyone's default.
            default = ""
        return RunnerCatalog(pools=before.pools, profiles=tuple(profiles), default_profile=default)

    def write() -> RunnerCatalog:
        environments = set(environment_providers(_section()))
        return _store().update(change, environments)

    try:
        await asyncio.to_thread(write)
    except PermissionError as exc:
        return _error(exc, "not_yours", 403)
    except RunnerCatalogError as exc:
        return _error(exc)
    _audit(request, "runners.profile_write", f"profile={profile_id}")
    return web.json_response(await asyncio.to_thread(_overview, person))


async def api_runner_profile_delete(request: web.Request) -> web.Response:
    if (
        refusal := await require_owner_dashboard_request(request, "runners.profile_delete")
    ) is not None:
        return refusal
    if not _enabled():
        return _feature_off()
    from kiro_crew.runner_pools.catalog import RunnerCatalog, RunnerCatalogError
    from kiro_crew.runner_pools.views import person_of_request

    person = person_of_request(request)
    profile_id = request.match_info["profile"]

    def change(before: RunnerCatalog) -> RunnerCatalog:
        existing = before.profile(profile_id)
        if existing is None:
            raise LookupError(profile_id)
        if not existing.shared and existing.owner != person:
            raise PermissionError("this runner profile belongs to someone else")
        return RunnerCatalog(
            pools=before.pools,
            profiles=tuple(p for p in before.profiles if p.id != profile_id),
            default_profile="" if before.default_profile == profile_id else before.default_profile,
        )

    try:
        # No environment check: removing a profile adds no reference.
        await asyncio.to_thread(_store().update, change)
    except LookupError:
        return _error(ValueError("no such runner profile"), "unknown_profile", 404)
    except PermissionError as exc:
        return _error(exc, "not_yours", 403)
    except RunnerCatalogError as exc:
        return _error(exc)
    _audit(request, "runners.profile_delete", f"profile={profile_id}")
    return web.json_response(await asyncio.to_thread(_overview, person))


async def api_runner_plan_post(request: web.Request) -> web.Response:
    """Where the caller's next chat with a runner profile would start, rule by rule.

    A preview: it reads the ledger unlocked and takes nothing.
    """
    if (refusal := await require_owner_dashboard_request(request, "runners.plan")) is not None:
        return refusal
    if not _enabled():
        return _feature_off()
    body, error = await read_bounded_json(request, max_bytes=4096)
    if error is not None:
        return error
    assert body is not None
    profile_id = body.get("profile") if isinstance(body, dict) else None
    if not isinstance(profile_id, str):
        return _error(ValueError("profile must be a string"), "invalid_request")
    from kiro_crew.runner_pools.views import person_of_request, preview

    person = person_of_request(request)

    def run() -> Optional[dict[str, Any]]:
        profile = _store().load().profile(profile_id)
        if profile is None or not profile.visible_to(person):
            return None
        return preview(_home(), _section(), profile, person)

    result = await asyncio.to_thread(run)
    if result is None:
        return _error(ValueError("no such runner profile"), "unknown_profile", 404)
    return web.json_response(result)


def register(app: web.Application) -> None:
    app.router.add_get("/api/runners", api_runners_get)
    app.router.add_put("/api/runners/pools", api_runner_pools_put)
    app.router.add_put("/api/runners/profiles/{profile}", api_runner_profile_put)
    app.router.add_delete("/api/runners/profiles/{profile}", api_runner_profile_delete)
    app.router.add_post("/api/runners/plan", api_runner_plan_post)
