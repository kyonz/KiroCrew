"""``/api/v1/admin``: members, runners and the audit log. Admins only.

An admin changes a member's role or status here; the store keeps the server from
losing its last active admin, and disabling a member ends their sessions, Crew
viewer sessions and open tickets at once (their API tokens stop working because
every request reads the status). A runner registration token is shown once,
with the command that registers a runner with it.
"""

from __future__ import annotations

import shlex
from typing import Any, Optional

from aiohttp import web

from kiro_crew.private_crews import ids
from kiro_crew.private_crews.api_common import (
    ApiError,
    call,
    ctx_of,
    json_ok,
    member_of,
    not_found,
    query_int,
    query_text,
    read_body,
)
from kiro_crew.private_crews.context import ServerContext, end_viewer_access
from kiro_crew.private_crews.store import (
    AUDIT_PAGE_MAX,
    MEMBER_STATUSES,
    ROLES,
    Member,
    Runner,
    Store,
)

#: A runner that has not polled for this long is shown offline.
RUNNER_ONLINE_SECONDS = 120
DEFAULT_REGISTRATION_HOURS = 24
MAX_REGISTRATION_HOURS = 168
_LABEL_PATTERN = r"[a-z0-9][a-z0-9_.-]{0,62}"

UPDATE_MEMBER_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "description": "At least one of role or status.",
    "properties": {
        "role": {"type": "string", "enum": list(ROLES)},
        "status": {"type": "string", "enum": list(MEMBER_STATUSES)},
    },
}
REGISTRATION_TOKEN_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "labels": {
            "type": "array",
            "maxItems": 32,
            "items": {"type": "string", "pattern": _LABEL_PATTERN},
            "description": "Labels every runner registered with this token carries.",
        },
        "isolation": {
            "type": "string",
            "enum": ["container", "process"],
            "description": "How the runner runs Crews; it must match the profiles it serves.",
        },
        "expires_in_hours": {
            "type": "integer",
            "minimum": 1,
            "maximum": MAX_REGISTRATION_HOURS,
        },
    },
}


def runner_command(
    public_url: str, token: str, *, labels: tuple[str, ...] = (), isolation: str = ""
) -> str:
    """The ready-to-paste command that registers a runner with ``token``.

    ``isolation`` and ``labels`` are spelled out so the runner reports what the
    profiles it serves ask for: a runner started without ``--isolation process``
    registers as a container runner, and a process profile never places on it.
    """
    parts = [
        f"kirocrew private-crews runner --server {shlex.quote(public_url)}",
        f"--token {shlex.quote(token)}",
    ]
    if isolation and isolation != "container":
        parts.append(f"--isolation {shlex.quote(isolation)}")
    if labels:
        parts.append(f"--labels {shlex.quote(','.join(labels))}")
    return " ".join(parts)


# -- members ---------------------------------------------------------------------------


async def list_members(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    query = query_text(request, "q")
    limit = query_int(request, "limit", 200, 1, 1000)
    members = await call(ctx, ctx.store.members, query=query, limit=limit)
    return json_ok({"members": [m.to_public() for m in members]})


async def update_member(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    member_id = request.match_info.get("member_id", "")
    body = await read_body(request, UPDATE_MEMBER_BODY)
    if not body:
        raise ApiError(400, "invalid_request", "Change at least one of role or status.")
    target = (
        await call(ctx, ctx.store.member, member_id)
        if ids.MEMBER_ID_RE.fullmatch(member_id)
        else None
    )
    if target is None:
        raise not_found("member")
    updated: Member = target
    if "role" in body and body["role"] != target.role:
        updated = await call(ctx, ctx.store.set_member_role, target.id, body["role"])
        await call(ctx, ctx.audit, actor, "member.role", target.id, role=body["role"])
    if "status" in body and body["status"] != target.status:
        updated = await call(ctx, ctx.store.set_member_status, target.id, body["status"])
        await call(ctx, ctx.audit, actor, "member.status", target.id, status=body["status"])
        if not updated.is_active:
            await end_viewer_access(ctx, target.id)
    return json_ok({"member": updated.to_public()})


# -- runners ---------------------------------------------------------------------------


def _runner_views_sync(ctx: ServerContext, store: Store) -> list[dict[str, Any]]:
    load = store.runner_load()
    now = ctx.clock()

    def view(runner: Runner) -> dict[str, Any]:
        out = runner.to_public()
        out["load"] = load.get(runner.id, 0)
        out["online"] = bool(
            runner.status == "active" and now - runner.last_seen_at <= RUNNER_ONLINE_SECONDS
        )
        return out

    return [view(r) for r in store.runners()]


async def list_runners(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    return json_ok({"runners": await call(ctx, _runner_views_sync, ctx, ctx.store)})


async def delete_runner(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    runner_id = request.match_info.get("runner_id", "")
    deleted = ids.RUNNER_ID_RE.fullmatch(runner_id) and await call(
        ctx, ctx.store.delete_runner, runner_id
    )
    if not deleted:
        raise not_found("runner")
    await call(ctx, ctx.audit, actor, "runner.delete", runner_id)
    if ctx.orchestrator is not None:
        ctx.orchestrator.wake()
    return web.Response(status=204)


async def create_registration_token(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    body = await read_body(request, REGISTRATION_TOKEN_BODY)
    labels = tuple(sorted(set(body.get("labels", []))))
    hours = body.get("expires_in_hours", DEFAULT_REGISTRATION_HOURS)
    isolation = body.get("isolation", "container")
    token = await call(ctx, ctx.store.create_registration_token, actor.id, labels, hours * 3600)
    await call(ctx, ctx.audit, actor, "runner.registration_token", "", labels=list(labels))
    return json_ok(
        {
            "token": token,
            "labels": list(labels),
            "expires_at": ctx.clock() + hours * 3600,
            "isolation": isolation,
            "command": runner_command(
                ctx.config.public_url, token, labels=labels, isolation=isolation
            ),
        },
        created=True,
    )


# -- audit -----------------------------------------------------------------------------


def _label_of(store: Store, value: str, cache: dict[str, str]) -> Optional[str]:
    """A person's or a Crew's name for an id the audit log holds, else None."""
    if value in cache:
        return cache[value]
    label: Optional[str] = None
    if ids.MEMBER_ID_RE.fullmatch(value):
        member = store.member(value)
        label = member.label if member is not None else None
    elif ids.CREW_ID_RE.fullmatch(value):
        crew = store.crew(value)
        label = crew.name if crew is not None else None
    elif ids.RUNNER_ID_RE.fullmatch(value.removeprefix("runner:")):
        runner = store.runner(value.removeprefix("runner:"))
        label = runner.name if runner is not None else None
    if label is not None:
        cache[value] = label
    return label


def _audit_page_sync(
    store: Store, before: int, limit: int, target: str, actor: str, action: str
) -> dict[str, Any]:
    entries = store.audit_entries(
        before_id=before, limit=limit, target=target, actor=actor, action_prefix=action
    )
    labels: dict[str, str] = {}
    out = []
    for entry in entries:
        view = entry.to_public()
        view["actor_label"] = _label_of(store, entry.actor, labels) or entry.actor
        for value in (entry.target, *entry.detail.values()):
            if isinstance(value, str) and value:
                _label_of(store, value, labels)
        out.append(view)
    next_before = entries[-1].id if len(entries) == limit else None
    return {"entries": out, "next_before": next_before, "labels": labels}


async def audit_log(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    before = query_int(request, "before", 0, 0, 2**62)
    limit = query_int(request, "limit", 100, 1, AUDIT_PAGE_MAX)
    target = query_text(request, "target")
    actor = query_text(request, "actor")
    action = query_text(request, "action")
    return json_ok(
        await call(ctx, _audit_page_sync, ctx.store, before, limit, target, actor, action)
    )
