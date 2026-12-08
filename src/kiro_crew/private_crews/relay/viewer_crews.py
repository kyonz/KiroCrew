"""The relay's own Crew switcher: a viewer's other Crews, from inside a Crew.

Two paths on every Crew host, under the relay's reserved prefix, so the viewer leg
answers them itself and never relays them (the Crew's relay client refuses that
prefix too, so a Crew can neither receive nor answer them):

* ``GET /_kiro/relay/crews`` lists the Crews the viewer may open on this server:
  their own and the Crews shared with them, each with its state and whether it is shared, plus the
  server's name, the portal's Crews page and which of them is the one on screen,
  with the viewer's role in it (``owner`` or ``teammate``). The dashboard reads it
  to say where the person is and to fill its Crew switcher.
* ``POST /_kiro/relay/open`` (a form field ``crew``) opens one of them: it checks
  access again, starts a stopped Crew, mints the one-time link the portal's
  ``open`` mints and answers a small page that carries the browser on to it
  (:func:`handoff_page`). That page is sandboxed into an opaque origin and may not
  be framed, so the link (a bearer ticket) is never readable by a page on the
  Crew's origin: a Crew's own code could only make the browser open a Crew the
  person may open anyway.

Both are answered for a **viewer session** alone, from the cookie the relay set
(``viewer_leg.authenticate``): the Crew is never handed the person's portal
session, an API token or a ticket. A machine viewer's bearer and an embedded
session are refused (the embedding console decides what its frame shows). A read
whose ``Origin`` is another site is refused; the open needs this Crew's own
``Origin`` and a form body, as every other cookie-borne write does.
"""

from __future__ import annotations

import html
import json
import secrets
from typing import Any, Optional, Union
from urllib.parse import parse_qs

from aiohttp import web

from kiro_crew.private_crews import ids
from kiro_crew.private_crews.api_crews import mint_open
from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_crews.relay.viewer_leg import (
    MACHINE_AUTH_HEADER,
    _json_error,
    _page,
    authenticate,
    crew_origin,
)
from kiro_crew.private_crews.store import Crew, Member
from kiro_crew.relay_client.protocol import RESERVED_PATH_PREFIX

CREWS_PATH = RESERVED_PATH_PREFIX + "crews"
OPEN_PATH = RESERVED_PATH_PREFIX + "open"
PATHS = frozenset({CREWS_PATH, OPEN_PATH})
#: The open form's whole body: one crew id and its name.
OPEN_BODY_MAX_BYTES = 256
ROLE_OWNER = "owner"
ROLE_TEAMMATE = "teammate"
_FORM_TYPE = "application/x-www-form-urlencoded"
#: ``Sec-Fetch-Site`` values a request from the Crew's own page carries.
_OWN_SITE = frozenset({"same-origin", "none"})


def _foreign(request: web.Request, ctx: ServerContext, crew: Crew, *, write: bool) -> bool:
    """Whether the request came from a page that is not this Crew's own."""
    site = request.headers.get("Sec-Fetch-Site")
    if site is not None and site.lower() not in _OWN_SITE:
        return True
    origin = request.headers.get("Origin")
    if origin is None:
        # A browser sends Origin on every POST; a read without one is same-origin.
        return write
    return origin.lower() != crew_origin(ctx.config, crew.endpoint_id).lower()


def _crews(ctx: ServerContext, member: Member, current: Crew) -> list[tuple[Crew, str, bool]]:
    """The Crews *member* may open now, the one on screen always among them, each
    with its owner's name and whether it has any share."""
    crews = [
        crew for crew in ctx.store.crews_visible_to(member) if ctx.store.can_open(member, crew)
    ]
    if all(crew.id != current.id for crew in crews):
        crews.insert(0, current)
    named = []
    for crew in crews:
        owner = member if crew.owner_id == member.id else ctx.store.member(crew.owner_id)
        shared = bool(ctx.store.shares(crew.id))
        named.append((crew, owner.name if owner is not None else "", shared))
    return named


def _row(
    member: Member, crew: Crew, owner_name: str, shared: bool, current: Crew, connected: bool
) -> dict[str, Any]:
    mine = crew.owner_id == member.id
    row: dict[str, Any] = {
        "id": crew.id,
        "name": crew.name,
        "shared": shared,
        "role": ROLE_OWNER if mine else ROLE_TEAMMATE,
        "state": crew.state,
        "connected": connected,
        "current": crew.id == current.id,
    }
    if not mine:
        # A name only, as the portal's share list shows it: never an email.
        row["ownerName"] = owner_name[:128]
    return row


async def _list(ctx: ServerContext, member: Member, crew: Crew) -> web.Response:
    named = await ctx.store.call(_crews, ctx, member, crew)
    hub = ctx.hub
    rows = [
        _row(member, c, owner, shared, crew, hub is not None and hub.is_connected(c.endpoint_id))
        for c, owner, shared in named
    ]
    config = ctx.config
    body = {
        "server": {
            "name": config.branding.product_name,
            # The portal's Crews page, where every Crew is listed and made; none
            # when the server serves no page of its own (``hosted_ui`` off).
            "portalUrl": config.public_url + "/crews" if config.hosted_ui else None,
        },
        "current": next(row for row in rows if row["current"]),
        "crews": rows,
    }
    response = web.json_response(body)
    response.headers["Cache-Control"] = "no-store"
    return response


def _target(ctx: ServerContext, member: Member, crew_id: str) -> Optional[Crew]:
    crew = ctx.store.crew(crew_id) if ids.CREW_ID_RE.fullmatch(crew_id) else None
    if crew is None or not member.is_active or not ctx.store.can_open(member, crew):
        return None
    return crew


async def _read_crew_field(request: web.Request) -> Optional[str]:
    if request.content_type != _FORM_TYPE:
        return None
    raw = await request.content.read(OPEN_BODY_MAX_BYTES + 1)
    if len(raw) > OPEN_BODY_MAX_BYTES:
        return None
    try:
        fields = parse_qs(raw.decode("ascii"), strict_parsing=False)
    except UnicodeDecodeError:
        return None
    values = fields.get("crew", [])
    return values[0] if len(values) == 1 else None


async def _open(
    request: web.Request, ctx: ServerContext, member: Member, crew: Crew
) -> web.StreamResponse:
    crew_id = await _read_crew_field(request)
    if crew_id is None:
        return _json_error(400, "invalid_request", "Name one Crew in the form field crew.")
    target = await ctx.store.call(_target, ctx, member, crew_id)
    if target is None:
        # One answer for a Crew that does not exist and one the viewer may not
        # open, so the switcher confirms no id it did not list.
        return _page(ctx, 404, "Crew not available", "You can't open that Crew from here.")
    target, url = await mint_open(ctx, member, target, "/", from_crew=crew.id)
    return handoff_page(ctx, target.name, url)


def handoff_page(ctx: ServerContext, crew_name: str, url: str) -> web.Response:
    """The page that carries the browser on to *url*, the other Crew's one-time link.

    Not a redirect: the Crew's dashboard allows a form to post only to its own
    origin (``form-action 'self'``), and a browser applies that to every
    redirect after the post as well. The page is sandboxed into an opaque origin
    and may not be framed, so no page on the Crew's origin can read the link it
    holds: its one script, allowed by a per-response nonce, replaces it with the
    link, and a meta refresh and a plain link do the same without scripts.
    """
    nonce = secrets.token_urlsafe(18)
    product = html.escape(ctx.config.branding.product_name)
    name = html.escape(crew_name)
    href = html.escape(url, quote=True)
    body = (
        "<!DOCTYPE html><html lang=en><head><meta charset=utf-8>"
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<meta http-equiv="refresh" content="0;url={href}">'
        f"<title>Opening {name} - {product}</title>"
        "<style>body{font:16px/1.5 system-ui,sans-serif;max-width:32rem;margin:15vh auto;"
        "padding:0 1rem;color:#222}a{color:inherit}</style></head><body>"
        f"<h1>Opening {name}</h1><p>Taking you to this Crew on {product}.</p>"
        f'<p><a href="{href}">Continue</a></p>'
        f'<script nonce="{nonce}">location.replace({json.dumps(url)})</script>'
        "</body></html>"
    )
    response = web.Response(status=200, text=body, content_type="text/html")
    response.headers["Content-Security-Policy"] = (
        f"sandbox allow-scripts; default-src 'none'; script-src 'nonce-{nonce}'; "
        "style-src 'unsafe-inline'; frame-ancestors 'none'; form-action 'none'; base-uri 'none'"
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


async def serve(
    request: web.Request, ctx: ServerContext, endpoint_id: str
) -> Union[web.StreamResponse, web.Response]:
    """Answer one of :data:`PATHS` for the viewer session the request carries."""
    write = request.path == OPEN_PATH
    if request.method not in (("POST",) if write else ("GET", "HEAD")):
        return _json_error(405, "method_not_allowed", "The method is not allowed.")
    if MACHINE_AUTH_HEADER in request.headers:
        return _json_error(
            403, "viewer_session_required", "Only a person's browser session can switch Crews."
        )
    viewer = await authenticate(request, ctx, endpoint_id)
    if isinstance(viewer, web.Response):
        return viewer
    if viewer.embed is not None:
        return _json_error(
            403, "embedded_session", "An embedded Crew is switched by the console it is in."
        )
    if _foreign(request, ctx, viewer.crew, write=write):
        return _json_error(403, "origin_refused", "The request's origin is not this Crew.")
    if write:
        return await _open(request, ctx, viewer.member, viewer.crew)
    return await _list(ctx, viewer.member, viewer.crew)
