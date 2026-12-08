"""``/api/v1/run-as`` and ``/api/v1/me/kiro-key``: what a Crew can run on, and the caller's key.

``GET /api/v1/run-as`` lists, per Crew kind, the choices the caller may make for
a Crew of their own, the server's default and whether a Crew of that kind on its
owner gets the owner's stored key (``owner_key_delivered``: never on a team Crew,
where teammates could read it), plus whether the caller has stored a Kiro API
key, so the New Crew dialog can say what ``owner`` will mean. Each service
account choice names the agent harnesses its environment signs in
(``harnesses``), and ``harness_credentials`` lists every variable a service
account may carry for a harness, so the portal can say which harnesses a choice
enables.
A Crew's ``run_as`` itself is set through ``POST``/``PATCH /api/v1/crews``
(:mod:`.api_crews`) under the rules of :mod:`.run_as`.

The caller's own Kiro API key is write-only: ``PUT`` seals it
(:class:`~kiro_crew.private_crews.secret_box.SecretBox`, context
``member-kiro-key:<member id>``), ``GET`` answers only ``{set, hint,
updated_at}``, ``DELETE`` drops it. Setting or removing it needs a browser
session, never an API token, so a leaked token cannot point the person's Crews
at another account. Crews running on their owner pick a change up at their next
start. Every set and removal is an audit row that never holds the value.
"""

from __future__ import annotations

from typing import Any

from aiohttp import web

from kiro_crew.private_crews import run_as as run_as_rules
from kiro_crew.private_crews.api_common import Route, call, ctx_of, json_ok, member_of, read_body
from kiro_crew.private_crews.api_openapi import ref
from kiro_crew.private_crews.config import CREW_KINDS

MAX_KEY_CHARS = 4096

KIRO_KEY_BODY: dict[str, Any] = {
    "type": "object",
    "required": ["key"],
    "additionalProperties": False,
    "properties": {
        "key": {
            "type": "string",
            "minLength": 8,
            "maxLength": MAX_KEY_CHARS,
            "x-trim": True,
            "pattern": r"\S+",
            "description": "The Kiro API key; never answered back.",
        }
    },
}


async def run_as_choices(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    config = ctx.config.run_as
    kinds = {
        kind: {
            "default": config.default_for(kind),
            "choices": [c.to_public() for c in run_as_rules.choices_for(config, member, kind)],
            "owner_key_delivered": run_as_rules.delivers_owner_key(kind),
        }
        for kind in CREW_KINDS
    }
    key = await call(ctx, run_as_rules.member_key_view, ctx.store, member.id)
    return json_ok(
        {"kinds": kinds, "kiro_key": key, "harness_credentials": run_as_rules.harness_credentials()}
    )


async def get_kiro_key(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    return json_ok(await call(ctx, run_as_rules.member_key_view, ctx.store, member.id))


async def set_kiro_key(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    body = await read_body(request, KIRO_KEY_BODY)
    view = await call(ctx, run_as_rules.store_member_key, ctx, member, body["key"])
    await call(ctx, ctx.audit, member, "member.kiro_key_set", member.id)
    return json_ok(view)


async def delete_kiro_key(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    removed = await call(
        ctx,
        ctx.store.delete_member_credential,
        member.id,
        run_as_rules.KIRO_API_KEY_KIND,
    )
    if removed:
        await call(ctx, ctx.audit, member, "member.kiro_key_removed", member.id)
    return web.Response(status=204)


_KEY_VIEW = ref("KiroKey")

ROUTES: list[Route] = [
    Route(
        "GET",
        "/run-as",
        run_as_choices,
        "listRunAsChoices",
        "What the caller may run a Crew of their own on, per kind, and the server's defaults",
        response={
            "type": "object",
            "properties": {
                "kinds": {
                    "type": "object",
                    "description": "Per Crew kind: {default, choices: [RunAsChoice]}.",
                    "additionalProperties": {
                        "type": "object",
                        "properties": {
                            "default": {"type": "string"},
                            "choices": {"type": "array", "items": ref("RunAsChoice")},
                            "owner_key_delivered": {
                                "type": "boolean",
                                "description": "Whether a Crew of this kind on its owner"
                                " gets the owner's stored Kiro API key; never a team Crew,"
                                " where teammates could read it.",
                            },
                        },
                    },
                },
                "kiro_key": _KEY_VIEW,
                "harness_credentials": {
                    "type": "array",
                    "description": "Each variable a service account's env may carry to sign"
                    " an agent harness in, and the harnesses (config ids) it signs in.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "env": {"type": "string"},
                            "harnesses": {"type": "array", "items": {"type": "string"}},
                        },
                    },
                },
            },
        },
    ),
    Route(
        "GET",
        "/me/kiro-key",
        get_kiro_key,
        "getKiroKey",
        "Whether the caller stored a Kiro API key for the Crews that run on them",
        tag="account",
        response=_KEY_VIEW,
    ),
    Route(
        "PUT",
        "/me/kiro-key",
        set_kiro_key,
        "setKiroKey",
        "Store or replace the caller's Kiro API key (sealed; never answered back)",
        description="Personal Crews that run on their owner use it from their next start;"
        " a team Crew never gets it, since teammates could read it there.",
        tag="account",
        body=KIRO_KEY_BODY,
        session_only=True,
        response=_KEY_VIEW,
    ),
    Route(
        "DELETE",
        "/me/kiro-key",
        delete_kiro_key,
        "deleteKiroKey",
        "Remove the caller's Kiro API key; their Crews then ask them to sign in inside",
        tag="account",
        session_only=True,
        status=204,
    ),
]
