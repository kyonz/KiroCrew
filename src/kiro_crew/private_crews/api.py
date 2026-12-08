"""The ``/api/v1`` JSON API: the boundary the portal and any embedding console build on.

:data:`ROUTES` is the whole API, one :class:`~api_common.Route` row per
operation. :func:`install` registers exactly these rows and serves
``GET /api/v1/openapi.json`` rendered from them, so the document and the router
cannot disagree (``test_private_crews_api`` asserts both directions).

The handlers live by subject: :mod:`.api_crews` (Crews, open links, shares),
:mod:`.api_account` (the caller, profiles, directory, API tokens),
:mod:`.api_admin` (members, runners, audit), :mod:`.api_settings` (settings
sections and local accounts, whose rows it keeps itself), :mod:`.api_run_as`
(what a Crew can run on and the caller's own Kiro key, rows kept there too) and :mod:`.setup`
(first boot) and :mod:`.connect` (a client's connect code exchange). Authentication, CSRF and the
member's status are checked before a handler runs, by
:func:`~kiro_crew.private_crews.web_auth.auth_middleware`; each row's ``access``
is checked by the wrapper :func:`api_common.register` puts around it.
"""

from __future__ import annotations

from aiohttp import web

from kiro_crew.private_crews import (
    api_account,
    api_admin,
    api_crews,
    api_run_as,
    api_settings,
    connect,
    setup,
)
from kiro_crew.private_crews.api_common import (
    ACCESS_ADMIN,
    ACCESS_PUBLIC,
    Route,
    api_errors,
    ctx_of,
    json_ok,
    register,
)
from kiro_crew.private_crews.api_openapi import document, list_of, ref, wrap
from kiro_crew.private_crews.context import ServerContext

_CREW = wrap("crew", ref("Crew"))
_PATH_ID = "/crews/{crew_id}"


async def openapi(request: web.Request) -> web.Response:
    return json_ok(document(ctx_of(request).config, ROUTES))


ROUTES: list[Route] = [
    # -- the server and the caller ------------------------------------------------------
    Route(
        "GET",
        "/info",
        api_account.info,
        "getInfo",
        "The server's name, look and sign-in providers",
        access=ACCESS_PUBLIC,
        tag="server",
    ),
    Route(
        "GET",
        "/openapi.json",
        openapi,
        "getOpenApi",
        "This document",
        access=ACCESS_PUBLIC,
        tag="server",
    ),
    Route(
        "GET",
        "/setup",
        setup.get_setup,
        "getSetup",
        "Whether the server still needs its first administrator, and whether a setup code is asked",
        access=ACCESS_PUBLIC,
        tag="server",
        response={
            "type": "object",
            "properties": {
                "required": {"type": "boolean"},
                "code_required": {"type": "boolean"},
                "password_min_length": {"type": "integer"},
            },
        },
    ),
    Route(
        "POST",
        "/setup",
        setup.complete_setup,
        "completeSetup",
        "Create the first administrator (a local account) and sign them in",
        description=(
            "Only while the server has no administrator. Needs the setup code serve "
            "printed, unless the request comes from loopback to a loopback server."
        ),
        access=ACCESS_PUBLIC,
        tag="server",
        body=setup.SETUP_BODY,
        response={
            "type": "object",
            "properties": {"member": ref("Member"), "csrf": {"type": "string"}},
        },
    ),
    Route(
        "GET",
        "/me",
        api_account.me,
        "getMe",
        "The signed-in member, how they signed in, and the CSRF value for writes",
        tag="account",
        response={
            "type": "object",
            "properties": {
                "member": ref("Member"),
                "auth": {"type": "string", "enum": ["session", "api_token"]},
                "csrf": {"type": ["string", "null"]},
            },
        },
    ),
    Route(
        "GET",
        "/profiles",
        api_account.profiles,
        "listProfiles",
        "The sandbox profiles a Crew can run on",
        tag="crews",
        response=list_of("profiles", "Profile"),
    ),
    Route(
        "GET",
        "/directory",
        api_account.directory,
        "searchDirectory",
        "People and groups to share a Crew with",
        tag="sharing",
        query=(("q", "string", "Text in a name, email or group"), ("limit", "integer", "1-100")),
        response={
            "type": "object",
            "properties": {
                "members": {"type": "array", "items": ref("Person")},
                "groups": {"type": "array", "items": {"type": "string"}},
            },
        },
    ),
    # -- crews ---------------------------------------------------------------------------
    Route(
        "GET",
        "/crews",
        api_crews.list_crews,
        "listCrews",
        "Crews the caller owns and Crews shared with them",
        query=(("scope", "string", "mine (default) or all; all is for admins"),),
        response=list_of("crews", "Crew"),
    ),
    Route(
        "POST",
        "/crews",
        api_crews.create_crew,
        "createCrew",
        "Create a Crew",
        body=api_crews.CREATE_CREW_BODY,
        response=_CREW,
        status=201,
    ),
    Route("GET", _PATH_ID, api_crews.get_crew, "getCrew", "Read a Crew", response=_CREW),
    Route(
        "PATCH",
        _PATH_ID,
        api_crews.update_crew,
        "updateCrew",
        "Rename a Crew or change what it runs on (owner or admin)",
        description=(
            "run_as owner can be chosen only by the Crew's owner. A run_as change applies at "
            "the next start; restart_needed is true when the sandbox is already up."
        ),
        body=api_crews.UPDATE_CREW_BODY,
        response={
            "type": "object",
            "properties": {"crew": ref("Crew"), "restart_needed": {"type": "boolean"}},
            "required": ["crew", "restart_needed"],
        },
    ),
    Route(
        "DELETE",
        _PATH_ID,
        api_crews.delete_crew,
        "deleteCrew",
        "Delete a Crew and its sandbox (owner or admin)",
        status=204,
    ),
    Route(
        "POST",
        _PATH_ID + "/start",
        api_crews.start_crew,
        "startCrew",
        "Ask for the Crew to run (owner, admin or teammate)",
        response=_CREW,
    ),
    Route(
        "POST",
        _PATH_ID + "/restart",
        api_crews.restart_crew,
        "restartCrew",
        "Stop the Crew's sandbox and start it again with its current settings (owner or admin)",
        response=_CREW,
    ),
    Route(
        "POST",
        _PATH_ID + "/stop",
        api_crews.stop_crew,
        "stopCrew",
        "Ask for the Crew to stop (owner or admin)",
        response=_CREW,
    ),
    Route(
        "POST",
        _PATH_ID + "/open",
        api_crews.open_crew,
        "openCrew",
        "A one-time link that opens the Crew in a browser, starting it if stopped",
        description=(
            "The link is valid for 60 seconds and works once. With path set to a "
            "session's path it opens that session: this is how a session is shared."
        ),
        body=api_crews.OPEN_CREW_BODY,
        response={
            "type": "object",
            "properties": {
                "url": {"type": "string", "format": "uri"},
                "expires_in": {"type": "integer"},
                "crew": ref("Crew"),
            },
        },
    ),
    # -- shares --------------------------------------------------------------------------
    Route(
        "GET",
        _PATH_ID + "/shares",
        api_crews.list_shares,
        "listShares",
        "Who a Crew is shared with (owner or admin)",
        tag="sharing",
        response=list_of("shares", "Share"),
    ),
    Route(
        "POST",
        _PATH_ID + "/shares",
        api_crews.add_share,
        "addShare",
        "Share a Crew with a member (by id or email) or a group (owner or admin)",
        description=(
            "A Crew that holds its owner's own credentials (getCrewCredentials) is "
            "shared only with confirm_personal_credentials: true; without it the answer "
            "is 409 personal_credentials_unconfirmed, whose error lists them under "
            "credentials."
        ),
        tag="sharing",
        body=api_crews.ADD_SHARE_BODY,
        response=wrap("share", ref("Share")),
        status=201,
    ),
    Route(
        "GET",
        _PATH_ID + "/credentials",
        api_crews.get_credentials,
        "getCrewCredentials",
        "What a teammate's agent could reach once the Crew is shared (owner or admin)",
        description=(
            "Labels only, never a value: the owner's stored Kiro key when the Crew runs "
            "on its owner, and what the Crew last reported holding (reported_at, null "
            "before its first report)."
        ),
        tag="sharing",
        response={
            "type": "object",
            "properties": {
                "credentials": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"id": {"type": "string"}, "harness": {"type": "string"}},
                    },
                },
                "reported_at": {"type": ["number", "null"]},
            },
        },
    ),
    Route(
        "DELETE",
        _PATH_ID + "/shares/{share_id}",
        api_crews.remove_share,
        "removeShare",
        "Stop sharing (owner or admin)",
        tag="sharing",
        status=204,
    ),
    # -- tokens --------------------------------------------------------------------------
    Route(
        "GET",
        "/tokens",
        api_account.list_tokens,
        "listTokens",
        "The caller's API tokens",
        tag="account",
        response=list_of("tokens", "Token"),
    ),
    Route(
        "POST",
        "/tokens",
        api_account.create_token,
        "createToken",
        "Make an API token; its secret is in this answer only",
        tag="account",
        body=api_account.CREATE_TOKEN_BODY,
        session_only=True,
        response={
            "type": "object",
            "properties": {"token": ref("Token"), "secret": {"type": "string"}},
        },
        status=201,
    ),
    Route(
        "DELETE",
        "/tokens/{token_id}",
        api_account.delete_token,
        "deleteToken",
        "Revoke one of the caller's API tokens",
        tag="account",
        status=204,
    ),
    # -- admin ---------------------------------------------------------------------------
    Route(
        "GET",
        "/admin/members",
        api_admin.list_members,
        "listMembers",
        "Every member",
        access=ACCESS_ADMIN,
        tag="admin",
        query=(("q", "string", "Text in a name or email"), ("limit", "integer", "1-1000")),
        response=list_of("members", "Member"),
    ),
    Route(
        "PATCH",
        "/admin/members/{member_id}",
        api_admin.update_member,
        "updateMember",
        "Change a member's role or status",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="admin",
        body=api_admin.UPDATE_MEMBER_BODY,
        response=wrap("member", ref("Member")),
    ),
    Route(
        "GET",
        "/admin/runners",
        api_admin.list_runners,
        "listRunners",
        "Registered runners, their load and whether they are online",
        access=ACCESS_ADMIN,
        tag="admin",
        response=list_of("runners", "Runner"),
    ),
    Route(
        "DELETE",
        "/admin/runners/{runner_id}",
        api_admin.delete_runner,
        "deleteRunner",
        "Remove a runner; its token stops working",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="admin",
        status=204,
    ),
    Route(
        "POST",
        "/admin/runners/registration-tokens",
        api_admin.create_registration_token,
        "createRegistrationToken",
        "A one-time token that registers a runner, with the command that uses it",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="admin",
        body=api_admin.REGISTRATION_TOKEN_BODY,
        response={
            "type": "object",
            "properties": {
                "token": {"type": "string"},
                "labels": {"type": "array", "items": {"type": "string"}},
                "expires_at": {"type": "number"},
                "command": {"type": "string"},
            },
        },
        status=201,
    ),
    Route(
        "GET",
        "/admin/audit",
        api_admin.audit_log,
        "listAudit",
        "The audit log, newest first",
        access=ACCESS_ADMIN,
        tag="admin",
        query=(
            ("before", "integer", "Entries older than this id (the previous page's next_before)"),
            ("limit", "integer", "1-500"),
            ("target", "string", "Only entries about this id"),
        ),
        response={
            "type": "object",
            "properties": {
                "entries": {"type": "array", "items": ref("AuditEntry")},
                "next_before": {"type": ["integer", "null"]},
            },
        },
    ),
]


ROUTES += api_settings.ROUTES
ROUTES += api_run_as.ROUTES
ROUTES += connect.ROUTES


def install(app: web.Application, ctx: ServerContext) -> None:
    """Register every row of :data:`ROUTES`. ``ctx`` is read per request, not here."""
    del ctx
    register(app, ROUTES)


__all__ = ["ROUTES", "api_errors", "install"]
