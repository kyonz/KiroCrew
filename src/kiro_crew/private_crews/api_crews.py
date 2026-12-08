"""``/api/v1/crews``: Crews, their lifecycle, the one-time open link, and shares.

Who may do what (spec section 5):

* the **owner** and any **admin** read, rename, delete, start, stop and share a
  Crew;
* a **teammate** (a member a team Crew is shared with, directly or through a
  group: ``Store.can_open``) reads it, starts it and opens it;
* only someone who can open a Crew gets an ``open`` link: an admin manages any
  Crew but sees into one only when it is shared with them;
* what a Crew runs on (``run_as``) is chosen by its creator and changed by the
  owner or an admin under the rules of :mod:`~kiro_crew.private_crews.run_as`;
  a change applies at the next start, so the answer says ``restart_needed`` when
  the sandbox is up, and ``POST .../restart`` relaunches it.

An ``open`` that names an ``embed_origin`` (one of the server's
``embedding.allowed_origins``) and a ``component`` from the embed catalogue
lands on ``/embed/<component>`` and carries an :class:`~.store.EmbedGrant`
through its ticket to the viewer session, so that console may frame it.

A Crew the caller has no access to answers 404, never 403, so the API does not
confirm that an id exists. Each Crew object carries the caller's ``access``
(``owner``, ``admin`` or ``teammate``), ``can_open``, ``connected``, ``url`` and
``owner``; ``shared_with_you`` says a share names the caller or one of their
groups, which for an admin is apart from ``access`` (``admin`` is what they may do,
the share is why the Crew is theirs to use); ``run_as_label`` names what it runs on (the owner, or the service
account); ``share_count`` is included for the owner and admins. ``look`` is the
ghost face the portal draws for the Crew: the dashboard's name-seeded default
icon (``crew_avatar_seed``), so a name gets the same pose and tile there and here.
"""

from __future__ import annotations

from typing import Any, Optional
from urllib.parse import quote

from aiohttp import web

from kiro_crew.crew_avatar_seed import default_icon_avatar
from kiro_crew.embedding.catalog import COMPONENT_IDS, component_path
from kiro_crew.embedding.origins import OriginError, normalize_origin
from kiro_crew.private_crews import ids
from kiro_crew.private_crews import run_as as run_as_rules
from kiro_crew.private_crews import share_credentials
from kiro_crew.private_crews.api_common import (
    ApiError,
    call,
    ctx_of,
    json_ok,
    member_of,
    not_found,
    read_body,
)
from kiro_crew.private_crews.config import GROUP_KEY_SEP, group_key
from kiro_crew.private_crews.context import DrainingHub, ServerContext, end_viewer_access
from kiro_crew.private_crews.store import (
    DESIRED_RUNNING,
    DESIRED_STOPPED,
    GRANTEE_EMAIL,
    GRANTEE_GROUP,
    GRANTEE_MEMBER,
    Crew,
    EmbedGrant,
    Member,
    Share,
    Store,
)
from kiro_crew.private_crews.store_accounts import valid_email

TICKET_TTL_SECONDS = 60
MAX_OPEN_PATH_CHARS = 2048
#: A group as a provider sends it, plus the ``<provider>:`` that names the provider.
MAX_GROUP_CHARS = 256 + 64

ACCESS_OWNER = "owner"
ACCESS_ADMIN = "admin"
ACCESS_TEAMMATE = "teammate"
_MANAGERS = (ACCESS_OWNER, ACCESS_ADMIN)
#: Crew states in which the sandbox already has its launch environment.
_UP_STATES = ("provisioning", "starting", "running")

NAME_SCHEMA: dict[str, Any] = {
    "type": "string",
    "minLength": 1,
    "maxLength": 64,
    "x-trim": True,
    "description": "1 to 64 characters, no control characters.",
}
RUN_AS_SCHEMA: dict[str, Any] = {
    "type": "string",
    "pattern": r"owner|service:[a-z0-9][a-z0-9_-]{0,62}",
    "description": (
        "Whose Kiro identity the Crew runs on: owner (the owner's own key or sign-in) or "
        "service:<id>, one of GET /api/v1/run-as's choices. The server's default when "
        "left out."
    ),
}
CREATE_CREW_BODY: dict[str, Any] = {
    "type": "object",
    "required": ["name"],
    "additionalProperties": False,
    "properties": {
        "name": NAME_SCHEMA,
        "profile_id": {
            "type": "string",
            "maxLength": 63,
            "description": "A sandbox profile id; the server's default when left out.",
        },
        "run_as": RUN_AS_SCHEMA,
    },
}
UPDATE_CREW_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "description": "At least one of name or run_as.",
    "properties": {"name": NAME_SCHEMA, "run_as": RUN_AS_SCHEMA},
}
OPEN_CREW_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "path": {
            "type": "string",
            "maxLength": MAX_OPEN_PATH_CHARS,
            "description": "Where in the Crew to land, such as a session's path. Default /.",
        },
        "embed_origin": {
            "type": "string",
            "maxLength": 255,
            "description": (
                "The console origin that will frame the Crew, one of the server's "
                "embedding.allowed_origins. The link then lands on /embed/<component>."
            ),
        },
        "component": {
            "type": "string",
            "enum": list(COMPONENT_IDS),
            "description": "The embedded component to land on (with embed_origin). Default chat.",
        },
        "components": {
            "type": "array",
            "maxItems": len(COMPONENT_IDS),
            "items": {"type": "string", "enum": list(COMPONENT_IDS)},
            "description": "More components the frame may navigate to (with embed_origin).",
        },
    },
}
ADD_SHARE_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "description": "Exactly one of member_id, email or group.",
    "properties": {
        "member_id": {"type": "string", "pattern": ids.MEMBER_ID_RE.pattern},
        "email": {"type": "string", "minLength": 3, "maxLength": 254, "x-trim": True},
        "group": {
            "type": "string",
            "minLength": 1,
            "maxLength": MAX_GROUP_CHARS,
            "x-trim": True,
            "description": "provider:group, or a bare group name when one provider is set.",
        },
        share_credentials.CONFIRM_FIELD: {
            "type": "boolean",
            "description": "The person sharing read what teammates' agents could reach"
            " (GET .../credentials) and agrees; required when the Crew holds any.",
        },
    },
}


# -- views -----------------------------------------------------------------------------


def access_for(store: Store, member: Member, crew: Crew) -> tuple[Optional[str], bool]:
    """The caller's ``access`` to ``crew`` (or ``None``) and whether they can open it."""
    if crew.owner_id == member.id:
        return ACCESS_OWNER, member.is_active
    opens = store.can_open(member, crew)
    if member.is_admin:
        return ACCESS_ADMIN, opens
    return (ACCESS_TEAMMATE, True) if opens else (None, False)


def person(member: Optional[Member], member_id: str = "") -> dict[str, Any]:
    """The public label of a member: never their provider, subject or groups.

    The email only when it is verified, so no one shows as a colleague by an
    address they only claimed.
    """
    if member is None:
        return {"id": member_id, "name": "", "email": ""}
    return {"id": member.id, "name": member.name, "email": member.verified_email}


def crew_look(name: str) -> dict[str, str]:
    """The pose and tile colour the portal draws ``name``'s ghost face with."""
    icon = default_icon_avatar(name)
    return {"pose": icon["pose"], "bg": icon["bg"]}


def _crew_view_sync(
    ctx: ServerContext, member: Member, crew: Crew, access: str, can_open: bool
) -> dict[str, Any]:
    view = crew.to_public()
    owner = ctx.store.member(crew.owner_id)
    view.update(
        access=access,
        can_open=can_open,
        # Every non-owner who can open a Crew holds a share: an admin's access
        # alone reads and manages it but never opens it.
        shared_with_you=access != ACCESS_OWNER and can_open,
        url=ctx.config.crew_url(crew.endpoint_id),
        owner=person(owner, crew.owner_id),
        look=crew_look(crew.name),
        run_as_label=run_as_rules.label_for(ctx.config, crew, owner),
    )
    if access in _MANAGERS:
        view["share_count"] = len(ctx.store.shares(crew.id))
    return view


def _with_hub(ctx: ServerContext, view: dict[str, Any]) -> dict[str, Any]:
    view["connected"] = bool(ctx.hub is not None and ctx.hub.is_connected(view["endpoint_id"]))
    # Restarting: draining toward a restart, or between the old sandbox and the new.
    view["restarting"] = view.get("desired") == DESIRED_RUNNING and (
        view.get("state") == "draining"
        or (isinstance(ctx.hub, DrainingHub) and ctx.hub.restarting(view["endpoint_id"]))
    )
    return view


async def crew_view(ctx: ServerContext, member: Member, crew: Crew) -> dict[str, Any]:
    access, can_open = await call(ctx, access_for, ctx.store, member, crew)
    view = await call(ctx, _crew_view_sync, ctx, member, crew, access or "", can_open)
    return _with_hub(ctx, view)


def _list_views_sync(ctx: ServerContext, member: Member, everything: bool) -> list[dict[str, Any]]:
    crews = ctx.store.all_crews() if everything else ctx.store.crews_visible_to(member)
    views = []
    for crew in crews:
        access, can_open = access_for(ctx.store, member, crew)
        if access is not None:
            views.append(_crew_view_sync(ctx, member, crew, access, can_open))
    return views


async def load_crew(request: web.Request, *, need: str) -> tuple[Crew, str, bool]:
    """The path's Crew, if the caller may ``need`` it (``read``, ``start``, ``manage``, ``open``)."""
    ctx = ctx_of(request)
    member = member_of(request)
    crew_id = request.match_info.get("crew_id", "")
    crew = await call(ctx, ctx.store.crew, crew_id) if ids.CREW_ID_RE.fullmatch(crew_id) else None
    if crew is None:
        raise not_found()
    access, can_open = await call(ctx, access_for, ctx.store, member, crew)
    if access is None:
        raise not_found()
    allowed = {
        "read": True,
        "start": True,
        "manage": access in _MANAGERS,
        "open": can_open,
    }[need]
    if not allowed:
        raise ApiError(403, "forbidden", "Only the Crew's owner or an admin may do this.")
    return crew, access, can_open


# -- crews -----------------------------------------------------------------------------


async def list_crews(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    scope = request.query.get("scope", "mine")
    if scope not in ("mine", "all"):
        raise ApiError(400, "invalid_request", "scope must be mine or all.")
    if scope == "all" and not member.is_admin:
        raise ApiError(403, "forbidden", "Only an admin may list every Crew.")
    views = await call(ctx, _list_views_sync, ctx, member, scope == "all")
    return json_ok({"crews": [_with_hub(ctx, v) for v in views]})


def checked_run_as(ctx: ServerContext, actor: Member, owner_id: str, value: str) -> str:
    """``value`` if ``actor`` may choose it for the Crew; the API's refusal otherwise."""
    try:
        return run_as_rules.check_choice(ctx.config.run_as, actor, owner_id, value)
    except run_as_rules.RunAsRefused as exc:
        raise ApiError(exc.status, exc.code, str(exc)) from None


async def create_crew(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    body = await read_body(request, CREATE_CREW_BODY)
    profile_id = body.get("profile_id") or ctx.config.default_profile
    if not profile_id or ctx.config.profile(profile_id) is None:
        raise ApiError(400, "invalid_profile", "Choose one of the server's sandbox profiles.")
    run_as = checked_run_as(
        ctx, member, member.id, body.get("run_as") or ctx.config.run_as.default
    )
    crew = await call(
        ctx,
        ctx.store.create_crew,
        name=body["name"],
        owner_id=member.id,
        profile_id=profile_id,
        max_per_owner=ctx.config.crews_per_member,
        run_as=run_as,
    )
    await call(
        ctx,
        ctx.audit,
        member,
        "crew.create",
        crew.id,
        profile=profile_id,
        run_as=run_as,
    )
    return json_ok({"crew": await crew_view(ctx, member, crew)}, created=True)


async def get_crew(request: web.Request) -> web.Response:
    crew, _access, _ = await load_crew(request, need="read")
    ctx = ctx_of(request)
    return json_ok({"crew": await crew_view(ctx, member_of(request), crew)})


async def update_crew(request: web.Request) -> web.Response:
    crew, _access, _ = await load_crew(request, need="manage")
    ctx = ctx_of(request)
    member = member_of(request)
    body = await read_body(request, UPDATE_CREW_BODY)
    if not body:
        raise ApiError(400, "invalid_request", "Name at least one of name or run_as.")
    fields: dict[str, Any] = {}
    if "name" in body:
        fields["name"] = body["name"]
    run_as = body.get("run_as")
    if run_as is not None and run_as != crew.run_as:
        fields["run_as"] = checked_run_as(ctx, member, crew.owner_id, run_as)
    updated = await call(ctx, ctx.store.update_crew, crew.id, **fields) if fields else crew
    if updated is None:
        raise not_found()
    if "name" in fields:
        await call(ctx, ctx.audit, member, "crew.rename", crew.id)
    if "run_as" in fields:
        await call(ctx, ctx.audit, member, "crew.run_as", crew.id, before=crew.run_as, after=run_as)
    return json_ok(
        {
            "crew": await crew_view(ctx, member, updated),
            "restart_needed": "run_as" in fields and updated.state in _UP_STATES,
        }
    )


async def delete_crew(request: web.Request) -> web.Response:
    crew, _access, _ = await load_crew(request, need="manage")
    ctx = ctx_of(request)
    member = member_of(request)
    if ctx.orchestrator is not None:
        await ctx.orchestrator.destroy(crew, actor=member.id)
    else:
        await call(ctx, ctx.store.revoke_crew_key, crew.id)
        await call(ctx, ctx.store.delete_crew, crew.id)
    await call(ctx, ctx.audit, member, "crew.delete", crew.id)
    return web.Response(status=204)


async def set_desired(ctx: ServerContext, crew: Crew, desired: str, actor: str) -> Crew:
    """Ask for ``desired``: through the orchestrator when the server has one."""
    if ctx.orchestrator is not None:
        if desired == DESIRED_RUNNING:
            return await ctx.orchestrator.start(crew, actor=actor)
        return await ctx.orchestrator.stop(crew, actor=actor)
    updated = await call(ctx, ctx.store.update_crew, crew.id, desired=desired)
    if updated is None:
        raise not_found()
    return updated


async def start_crew(request: web.Request) -> web.Response:
    crew, _access, _ = await load_crew(request, need="start")
    ctx = ctx_of(request)
    member = member_of(request)
    crew = await set_desired(ctx, crew, DESIRED_RUNNING, member.id)
    await call(ctx, ctx.audit, member, "crew.start", crew.id)
    return json_ok({"crew": await crew_view(ctx, member, crew)})


async def restart_crew(request: web.Request) -> web.Response:
    crew, _access, _ = await load_crew(request, need="manage")
    ctx = ctx_of(request)
    member = member_of(request)
    if ctx.orchestrator is not None:
        crew = await ctx.orchestrator.restart(crew, actor=member.id)
    else:
        crew = await set_desired(ctx, crew, DESIRED_RUNNING, member.id)
        await call(ctx, ctx.audit, member, "crew.restart", crew.id)
    return json_ok({"crew": await crew_view(ctx, member, crew)})


async def stop_crew(request: web.Request) -> web.Response:
    crew, _access, _ = await load_crew(request, need="manage")
    ctx = ctx_of(request)
    member = member_of(request)
    crew = await set_desired(ctx, crew, DESIRED_STOPPED, member.id)
    await call(ctx, ctx.audit, member, "crew.stop", crew.id)
    return json_ok({"crew": await crew_view(ctx, member, crew)})


def open_path(value: Optional[str]) -> str:
    """The in-Crew path a ticket lands on: a plain absolute path, never the relay's own."""
    path = value or "/"
    if (
        not path.startswith("/")
        or path.startswith("//")
        or "\\" in path
        or any(ord(c) < 32 or ord(c) == 127 for c in path)
        or path.lower() == "/_kiro"
        or path.lower().startswith("/_kiro/")
    ):
        raise ApiError(
            400,
            "invalid_request",
            "path must start with / and must not be // or under /_kiro/.",
        )
    return path


def embed_grant(ctx: ServerContext, body: dict[str, Any]) -> Optional[EmbedGrant]:
    """The embed grant an ``open`` body asks for, or ``None`` for an ordinary open.

    ``embed_origin`` must be one of the server's ``embedding.allowed_origins``
    (403 ``origin_not_allowed``); ``component`` and ``components`` need it, and
    ``path`` cannot go with it: an embedded open lands on its component.
    """
    raw_origin = body.get("embed_origin")
    if raw_origin is None:
        if "component" in body or "components" in body:
            raise ApiError(400, "invalid_request", "component needs embed_origin.")
        return None
    if "path" in body:
        raise ApiError(400, "invalid_request", "An embedded open lands on its component.")
    try:
        origin = normalize_origin(raw_origin)
    except OriginError as exc:
        raise ApiError(400, "invalid_origin", str(exc)) from None
    if origin not in ctx.config.embedding.allowed_origins:
        raise ApiError(
            403, "origin_not_allowed", "That console is not allowed to embed this server's Crews."
        )
    components = [body.get("component") or COMPONENT_IDS[0]]
    for extra in body.get("components") or ():
        if extra not in components:
            components.append(extra)
    return EmbedGrant(origin=origin, components=tuple(components))


async def mint_open(
    ctx: ServerContext,
    member: Member,
    crew: Crew,
    path: str,
    embed: Optional[EmbedGrant] = None,
    **audit_detail: Any,
) -> tuple[Crew, str]:
    """Start *crew* when it is stopped and mint *member*'s one-time link into it.

    The caller has checked that *member* may open *crew*. The link is the Crew
    host's ``redeem`` URL with a single-use ticket for *path*; the portal's
    ``open`` answers it as JSON, and the relay's own Crew switcher answers it as a
    redirect, so no page on a Crew's origin ever reads it.
    """
    if crew.desired != DESIRED_RUNNING:
        crew = await set_desired(ctx, crew, DESIRED_RUNNING, member.id)
    ticket = await call(
        ctx, ctx.store.create_ticket, member.id, crew.id, path, TICKET_TTL_SECONDS, embed
    )
    url = f"{ctx.config.crew_url(crew.endpoint_id)}/_kiro/relay/redeem?ticket={quote(ticket)}"
    if embed is not None:
        audit_detail.update(embed_origin=embed.origin, components=list(embed.components))
    await call(ctx, ctx.audit, member, "crew.open", crew.id, **audit_detail)
    return crew, url


async def open_crew(request: web.Request) -> web.Response:
    crew, _access, _ = await load_crew(request, need="open")
    ctx = ctx_of(request)
    member = member_of(request)
    body = await read_body(request, OPEN_CREW_BODY)
    embed = embed_grant(ctx, body)
    path = component_path(embed.components[0]) if embed else open_path(body.get("path"))
    crew, url = await mint_open(ctx, member, crew, path, embed)
    return json_ok(
        {
            "url": url,
            "expires_in": TICKET_TTL_SECONDS,
            "crew": await crew_view(ctx, member, crew),
        }
    )


# -- shares ----------------------------------------------------------------------------


def _share_view_sync(store: Store, share: Share) -> dict[str, Any]:
    view = share.to_public()
    if share.grantee_type == GRANTEE_MEMBER:
        grantee = store.member(share.grantee)
        view["member"] = person(grantee, share.grantee)
        view["label"] = grantee.label if grantee is not None else share.grantee
    else:
        view["label"] = share.grantee
    return view


def _share_views_sync(store: Store, crew_id: str) -> list[dict[str, Any]]:
    return [_share_view_sync(store, s) for s in store.shares(crew_id)]


async def list_shares(request: web.Request) -> web.Response:
    crew, _access, _ = await load_crew(request, need="manage")
    ctx = ctx_of(request)
    return json_ok({"shares": await call(ctx, _share_views_sync, ctx.store, crew.id)})


def _group_grantee(ctx: ServerContext, group: str) -> str:
    """``group`` as ``<provider>:<group>``: a share holds only the provider's group it means.

    Two identity providers can each send a group with the same name, so a bare
    name is read as the only provider's group and refused when there are several.
    """
    provider_ids = [p.id for p in ctx.config.auth.providers]
    provider, sep, _ = group.partition(GROUP_KEY_SEP)
    if sep and provider in provider_ids:
        return group
    if len(provider_ids) == 1:
        return group_key(provider_ids[0], group)
    raise ApiError(
        400,
        "group_needs_provider",
        "Name the group with its identity provider, as provider:group.",
    )


async def _grantee(ctx: ServerContext, crew: Crew, body: dict[str, Any]) -> tuple[str, str]:
    given = [k for k in ("member_id", "email", "group") if body.get(k)]
    if len(given) != 1:
        raise ApiError(400, "invalid_request", "Name exactly one of member_id, email or group.")
    if given == ["group"]:
        return GRANTEE_GROUP, _group_grantee(ctx, body["group"])
    if given == ["member_id"]:
        grantee = await call(ctx, ctx.store.member, body["member_id"])
    else:
        matches = await call(ctx, ctx.store.members_by_email, body["email"])
        if len(matches) > 1:
            raise ApiError(
                409,
                "ambiguous_email",
                "More than one person signs in with that email; share by member_id.",
            )
        grantee = matches[0] if matches else None
        if grantee is None:
            # Nobody signs in with that address yet: the share waits for them and
            # grants nothing until a sign-in whose verified email it is claims it.
            email = str(body["email"]).strip().lower()
            if not valid_email(email):
                raise ApiError(400, "invalid_email", "That is not an email address.")
            return GRANTEE_EMAIL, email
    if grantee is None:
        raise ApiError(404, "member_not_found", "No member with that id.")
    if grantee.id == crew.owner_id:
        raise ApiError(400, "owner_share", "The owner already has the Crew.")
    return GRANTEE_MEMBER, grantee.id


async def add_share(request: web.Request) -> web.Response:
    crew, _access, _ = await load_crew(request, need="manage")
    ctx = ctx_of(request)
    member = member_of(request)
    body = await read_body(request, ADD_SHARE_BODY)
    grantee_type, grantee = await _grantee(ctx, crew, body)
    refusal = await call(
        ctx,
        share_credentials.share_refusal,
        ctx.store,
        crew,
        body.get(share_credentials.CONFIRM_FIELD) is True,
    )
    if refusal is not None:
        raise ApiError(
            409,
            share_credentials.CODE_UNCONFIRMED,
            "This Crew holds sign-ins of its owner's that the people you share it with"
            " could use. Confirm to share it anyway.",
            refusal,
        )
    share = await call(ctx, ctx.store.add_share, crew.id, grantee_type, grantee, member.id)
    await call(
        ctx,
        ctx.audit,
        member,
        "share.add",
        crew.id,
        grantee_type=grantee_type,
        grantee=grantee,
        credentials_confirmed=body.get(share_credentials.CONFIRM_FIELD) is True,
    )
    return json_ok({"share": await call(ctx, _share_view_sync, ctx.store, share)}, created=True)


async def get_credentials(request: web.Request) -> web.Response:
    crew, _access, _ = await load_crew(request, need="manage")
    ctx = ctx_of(request)
    return json_ok(await call(ctx, share_credentials.credentials_view, ctx.store, crew))


async def remove_share(request: web.Request) -> web.Response:
    crew, _access, _ = await load_crew(request, need="manage")
    ctx = ctx_of(request)
    member = member_of(request)
    share_id = request.match_info.get("share_id", "")
    share = (
        await call(ctx, ctx.store.remove_share, crew.id, share_id)
        if ids.SHARE_ID_RE.fullmatch(share_id)
        else None
    )
    if share is None:
        raise not_found("share")
    await call(
        ctx,
        ctx.audit,
        member,
        "share.remove",
        crew.id,
        grantee_type=share.grantee_type,
        grantee=share.grantee,
    )
    # Whoever the share admitted, and no other share still does, leaves now.
    await end_viewer_access(ctx, crew_id=crew.id)
    return web.Response(status=204)
