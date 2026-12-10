"""The lease service: the awsJson 1.0 calls a hosted Crew and a relay viewer make.

``POST <public_url>/cps`` speaks the Kiro control plane's bearer service, the shape
the relay client's lease source (``relay_client.lease``) and the Crew's own relay
viewer (``relay_viewer.cps``) already call: the operation in ``X-Amz-Target``, the
bearer in ``Authorization``, a JSON body, and a refusal as ``__type`` plus
``message`` (and ``reason`` on an access refusal). The answers and refusals follow
``test/fixtures/relay_protocol_v1/backend/``.

* ``RenewCrewLease`` and ``ReleaseCrewInstanceLease`` take the Crew's crew key, sent
  as is with ``TokenType: API_KEY``. One instance (``crewInstanceId``) holds a
  Crew's lease for :data:`LEASE_SECONDS`; another instance's renewal while it holds
  is ``IdentityInUseException``. A host token is minted when the call leaves out
  ``leaseVersion`` or the held one has less than :data:`MINT_THRESHOLD_SECONDS` left.
* ``ListCrewEndpoints`` and ``CreateCrewAccessToken`` take a member API token and
  never a ``TokenType``: the Crews the member can open, and an access token for one.

Every time on the wire, ``Date`` included, is read from the server's injected
clock, so ``takeoverAfter`` minus ``Date`` is the service's own difference. No
credential is logged, echoed or put in an audit row.
"""

from __future__ import annotations

import json
import logging
import math
import random
from collections import deque
from dataclasses import dataclass
from email.utils import formatdate
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import urlsplit, urlunsplit

from aiohttp import web

from kiro_crew.hosted_credentials import REPORT_TARGET as HOSTED_REPORT_TARGET
from kiro_crew.hosted_schedule import REPORT_TARGET as HOSTED_SCHEDULE_TARGET
from kiro_crew.private_crews import ids
from kiro_crew.private_crews.context import ServerContext, context_of
from kiro_crew.private_crews.store import (
    DESIRED_RUNNING,
    Crew,
    Member,
    Store,
)
from kiro_crew.relay_client.lease import (
    AWS_JSON_CONTENT_TYPE,
    RELEASE_TARGET,
    RENEW_TARGET,
    SERVICE_NAME,
    TOKEN_TYPE_API_KEY,
)
from kiro_crew.relay_client.protocol import ENDPOINT_ID_RE
from kiro_crew.stream_capped_read import read_capped

logger = logging.getLogger(__name__)

#: Both spellings are routed: the lease client posts to ``<lease_url>/``.
LEASE_PATHS = ("/cps", "/cps/")
LIST_TARGET = f"{SERVICE_NAME}.ListCrewEndpoints"
MINT_TARGET = f"{SERVICE_NAME}.CreateCrewAccessToken"
#: This server's own operation, never Kiro's: a hosted Crew names the credentials
#: it holds (``kiro_crew.hosted_credentials``), by label, for the share warning.
REPORT_TARGET = HOSTED_REPORT_TARGET
#: Also this server's own: when the Crew's next cron job runs (``kiro_crew.hosted_schedule``).
SCHEDULE_TARGET = HOSTED_SCHEDULE_TARGET
#: The furthest ahead a reported run is kept (a year): anything later is a bad clock.
MAX_SCHEDULE_AHEAD_SECONDS = 366 * 86400

#: How long one renewal holds the lease (contract section 11.1).
LEASE_SECONDS = 300
#: A renewal that finds less than this left on the held host token gets a new
#: one; above the 60-second renewal interval so a call with its spread never
#: arrives too late (fixture ``timing/renewal.json``).
MINT_THRESHOLD_SECONDS = 90
#: ``renewInSeconds``: the renewal interval minus a random spread, so Crews that
#: started together do not renew in the same second.
RENEW_SECONDS = 60
RENEW_SPREAD_SECONDS = 6
#: ``renewInSeconds`` of an access token answer, with its own spread.
ACCESS_RENEW_SECONDS = 240
ACCESS_RENEW_SPREAD_SECONDS = 15
#: Access tokens one member may mint in :data:`MINT_WINDOW_SECONDS`.
MINT_LIMIT = 30
MINT_WINDOW_SECONDS = 60.0
#: Members whose mint history is kept; the oldest is dropped past it.
MINT_TRACKED_MEMBERS = 10_000
#: The largest request body read.
REQUEST_MAX_BYTES = 64 * 1024
#: Crews one ``ListCrewEndpoints`` page names.
LIST_PAGE_SIZE = 100
_NEXT_TOKEN_PREFIX = "p"
_MAX_PROTOCOL_VERSION_CHARS = 8

# awsJson error types, as the fixtures name them.
ACCESS_DENIED = "AccessDeniedException"
IDENTITY_IN_USE = "IdentityInUseException"
CREW_OFFLINE = "CrewOfflineException"
THROTTLED = "ThrottlingException"
VALIDATION = "ValidationException"
INTERNAL = "InternalServerException"
UNKNOWN_OPERATION = "UnknownOperationException"
REASON_NOT_GRANTED = "CREW_ACCESS_NOT_GRANTED"


class Refusal(Exception):
    """An awsJson refusal: HTTP status, error type, and an optional reason."""

    def __init__(
        self,
        status: int,
        kind: Optional[str],
        message: str,
        *,
        reason: str = "",
        extra: Optional[dict[str, Any]] = None,
        headers: Optional[dict[str, str]] = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.kind = kind
        self.message = message
        self.reason = reason
        self.extra = extra or {}
        self.headers = headers or {}


def _signed_out() -> Refusal:
    # Any 401 is a sign-in failure to both callers, whatever its body.
    return Refusal(401, None, "Unauthorized.")


def _not_granted() -> Refusal:
    return Refusal(403, ACCESS_DENIED, "Access denied.", reason=REASON_NOT_GRANTED)


def _invalid(message: str = "Invalid request.") -> Refusal:
    return Refusal(400, VALIDATION, message, reason="FieldValidationFailed")


def https_url(url: str) -> str:
    """*url* with ``wss``/``ws`` spelled as ``https``/``http``, the model's URL type."""
    parts = urlsplit(url)
    scheme = {"wss": "https", "ws": "http"}.get(parts.scheme, parts.scheme)
    return urlunsplit((scheme,) + tuple(parts[1:]))  # type: ignore[arg-type]


def advertised_crew_url(ctx: ServerContext, endpoint_id: str) -> str:
    """The Crew's relay URL as a lease or list answer names it: always ``https``.

    Both callers accept only an ``https://`` origin. On a loopback ``http`` dev
    server the browser's origin is the ``http`` spelling: the Crew lists that one
    among its allowed origins itself, because its lease service is a loopback
    ``http`` URL (``relay_client.protocol.crew_origin``).
    """
    parts = urlsplit(ctx.config.crew_url(endpoint_id))
    return urlunsplit(("https",) + tuple(parts[1:]))  # type: ignore[arg-type]


def host_token_subject(crew: Crew) -> str:
    """A host token's ``sub``: the Crew's id, as the relay names a team Crew's host."""
    return crew.id


@dataclass(frozen=True)
class _Renewal:
    crew: Crew
    lease_version: int
    lease_expires_at: float
    started: bool
    token: Optional[str]
    token_expires_at: float


class LeaseService:
    """The ``/cps`` handler and its per-process state (the mint rate window)."""

    def __init__(self, *, rng: Optional[random.Random] = None) -> None:
        self._rng = rng or random.SystemRandom()
        self._mints: dict[str, deque[float]] = {}

    # -- HTTP ----------------------------------------------------------------------
    async def handle(self, request: web.Request) -> web.Response:
        ctx = context_of(request.app)
        target = request.headers.get("X-Amz-Target", "")
        operations: dict[str, Callable[[web.Request, ServerContext], Awaitable[dict]]] = {
            RENEW_TARGET: self._renew,
            RELEASE_TARGET: self._release,
            LIST_TARGET: self._list,
            MINT_TARGET: self._mint,
            REPORT_TARGET: self._report,
            SCHEDULE_TARGET: self._report_schedule,
        }
        operation = operations.get(target)
        try:
            if operation is None:
                raise Refusal(400, UNKNOWN_OPERATION, "Unknown operation.")
            answer = await operation(request, ctx)
        except Refusal as refusal:
            return self._refusal(ctx, refusal)
        except Exception:
            logger.exception("lease service: %s failed", target.rsplit(".", 1)[-1])
            return self._refusal(ctx, Refusal(500, INTERNAL, "Internal error."))
        return self._answer(ctx, 200, answer)

    def _answer(
        self,
        ctx: ServerContext,
        status: int,
        body: dict[str, Any],
        headers: Optional[dict[str, str]] = None,
    ) -> web.Response:
        response = web.Response(
            status=status,
            body=json.dumps(body, separators=(",", ":")).encode("utf-8"),
            content_type=AWS_JSON_CONTENT_TYPE,
        )
        response.headers["Date"] = formatdate(ctx.clock(), usegmt=True)
        response.headers["Cache-Control"] = "no-store"
        for name, value in (headers or {}).items():
            response.headers[name] = value
        return response

    def _refusal(self, ctx: ServerContext, refusal: Refusal) -> web.Response:
        body: dict[str, Any] = {"message": refusal.message}
        headers = dict(refusal.headers)
        if refusal.kind is not None:
            body["__type"] = refusal.kind
            headers["X-Amzn-ErrorType"] = refusal.kind
        if refusal.reason:
            body["reason"] = refusal.reason
        body.update(refusal.extra)
        return self._answer(ctx, refusal.status, body, headers)

    @staticmethod
    async def _body(request: web.Request) -> dict[str, Any]:
        if request.content_length is not None and request.content_length > REQUEST_MAX_BYTES:
            raise _invalid("The request is too large.")
        raw = await read_capped(request.content, REQUEST_MAX_BYTES)
        if len(raw) > REQUEST_MAX_BYTES:
            raise _invalid("The request is too large.")
        if not raw:
            return {}
        try:
            body = json.loads(raw)
        except (ValueError, RecursionError):
            raise _invalid() from None
        if not isinstance(body, dict):
            raise _invalid()
        return body

    @staticmethod
    def _bearer(request: web.Request) -> str:
        value = request.headers.get("Authorization", "")
        if not value.startswith("Bearer "):
            raise _signed_out()
        bearer = value[len("Bearer ") :].strip()
        if not bearer or len(bearer) > 4096:
            raise _signed_out()
        return bearer

    # -- the Crew's calls ---------------------------------------------------------------
    async def _crew_for_key(self, request: web.Request, ctx: ServerContext) -> Crew:
        # Matched case-sensitively; any other value counts as no header at all.
        if request.headers.get("TokenType") != TOKEN_TYPE_API_KEY:
            raise _signed_out()
        key = self._bearer(request)
        crew = await ctx.store.call(ctx.store.crew_for_key, key)
        if crew is None:
            # A key that names no Crew was rotated or revoked, or never existed.
            raise _not_granted()
        return crew

    @staticmethod
    def _instance_id(body: dict[str, Any]) -> str:
        instance = body.get("crewInstanceId")
        if not isinstance(instance, str) or not ids.INSTANCE_ID_RE.fullmatch(instance):
            raise _invalid("crewInstanceId is missing or malformed.")
        return instance

    async def _renew(self, request: web.Request, ctx: ServerContext) -> dict[str, Any]:
        crew = await self._crew_for_key(request, ctx)
        body = await self._body(request)
        instance = self._instance_id(body)
        version = body.get("leaseVersion")
        if version is not None and (not isinstance(version, int) or isinstance(version, bool)):
            raise _invalid("leaseVersion must be an integer.")
        relay = body.get("relay", {})
        if not isinstance(relay, dict):
            raise _invalid("relay must be an object.")
        endpoint = relay.get("endpointId")
        if endpoint is not None and endpoint != crew.endpoint_id:
            # The Crew drops its stored endpoint and renews once without it.
            raise _invalid("relay.endpointId is not this Crew's endpoint.")
        protocol = body.get("protocolVersion", "1")
        if (
            not isinstance(protocol, str)
            or len(protocol) > _MAX_PROTOCOL_VERSION_CHARS
            or not protocol.isdigit()
            or int(protocol) < 1
        ):
            raise _invalid("protocolVersion is not one this service speaks.")
        renewal = await ctx.store.call(_renew_lease, ctx, crew.id, instance, mint=version is None)
        if renewal.started:
            ctx.audit("relay", "crew.lease.start", renewal.crew.id, instance=instance)
        answer: dict[str, Any] = {
            "endpointId": renewal.crew.endpoint_id,
            "hostUrl": https_url(ctx.config.host_url),
            "crewUrl": advertised_crew_url(ctx, renewal.crew.endpoint_id),
            "leaseVersion": renewal.lease_version,
            "leaseExpiresAt": int(math.floor(renewal.lease_expires_at)),
            "renewInSeconds": RENEW_SECONDS - self._rng.randint(0, RENEW_SPREAD_SECONDS),
        }
        if renewal.token is not None:
            answer["hostToken"] = renewal.token
            answer["hostTokenExpiresAt"] = int(renewal.token_expires_at)
        return answer

    async def _release(self, request: web.Request, ctx: ServerContext) -> dict[str, Any]:
        crew = await self._crew_for_key(request, ctx)
        instance = self._instance_id(await self._body(request))
        released = await ctx.store.call(ctx.store.release_lease, crew.id, instance)
        if released:
            ctx.audit("relay", "crew.lease.release", crew.id, instance=instance)
        return {}

    async def _report(self, request: web.Request, ctx: ServerContext) -> dict[str, Any]:
        from kiro_crew.private_crews.share_credentials import clean_report

        crew = await self._crew_for_key(request, ctx)
        labels = clean_report((await self._body(request)).get("credentials"))
        if labels is None:
            raise _invalid("credentials must be a list of known labels.")
        if labels != crew.credentials or not crew.credentials_at:
            await ctx.store.call(
                ctx.store.update_crew, crew.id, credentials=labels, credentials_at=ctx.clock()
            )
        return {}

    async def _report_schedule(self, request: web.Request, ctx: ServerContext) -> dict[str, Any]:
        """``ReportCrewSchedule``: when the Crew's next cron job runs (``hosted_schedule``)."""
        crew = await self._crew_for_key(request, ctx)
        value = (await self._body(request)).get("nextWakeAt")
        if value is None:
            at = 0.0
        elif isinstance(value, bool) or not isinstance(value, (int, float)):
            raise _invalid("nextWakeAt must be a UNIX time or null.")
        else:
            at = float(value)
            if not math.isfinite(at) or at < 0 or at > ctx.clock() + MAX_SCHEDULE_AHEAD_SECONDS:
                raise _invalid("nextWakeAt is out of range.")
        if at != crew.next_wake_at:
            await ctx.store.call(ctx.store.update_crew, crew.id, next_wake_at=at)
        return {}

    # -- a viewer's calls ---------------------------------------------------------------
    async def _member(self, request: web.Request, ctx: ServerContext) -> Member:
        # A person's API token is never a crew key, so a TokenType is refused here.
        if "TokenType" in request.headers:
            raise _signed_out()
        member = await ctx.store.call(ctx.store.member_for_api_token, self._bearer(request))
        if member is None:
            raise _signed_out()
        if not member.is_active:
            raise Refusal(403, ACCESS_DENIED, "User is not authorized.")
        return member

    async def _list(self, request: web.Request, ctx: ServerContext) -> dict[str, Any]:
        member = await self._member(request, ctx)
        body = await self._body(request)
        start = _page_start(body.get("nextToken"))
        crews = await ctx.store.call(_openable_crews, ctx.store, member)
        if start > len(crews):
            raise _invalid("nextToken is stale.")
        page = crews[start : start + LIST_PAGE_SIZE]
        answer: dict[str, Any] = {
            "crewEndpoints": [self._entry(ctx, crew) for crew in page],
            "remoteAccessAllowed": True,
        }
        if start + LIST_PAGE_SIZE < len(crews):
            answer["nextToken"] = f"{_NEXT_TOKEN_PREFIX}{start + LIST_PAGE_SIZE}"
        return answer

    @staticmethod
    def _entry(ctx: ServerContext, crew: Crew) -> dict[str, Any]:
        connected = ctx.hub is not None and ctx.hub.is_connected(crew.endpoint_id)
        status = "CONNECTED" if connected else "NOT_CONNECTED"
        entry: dict[str, Any] = {
            "endpointId": crew.endpoint_id,
            "crewUrl": advertised_crew_url(ctx, crew.endpoint_id),
            "name": crew.name,
            # Every Crew here can be shared, so each is the relay's team type.
            "crewType": "TEAM",
            "presence": status if connected or crew.connected_at else "NEVER_CONNECTED",
            "relayConnectionStatus": status,
            "protocolVersion": "1",
        }
        if crew.connected_at:
            entry["lastSeenAt"] = int(crew.connected_at)
        return entry

    async def _mint(self, request: web.Request, ctx: ServerContext) -> dict[str, Any]:
        member = await self._member(request, ctx)
        body = await self._body(request)
        endpoint = body.get("endpointId")
        if not isinstance(endpoint, str) or not ENDPOINT_ID_RE.match(endpoint):
            raise _invalid("endpointId is missing or malformed.")
        crew = await ctx.store.call(_openable_crew, ctx.store, member, endpoint)
        if crew is None:
            raise _not_granted()
        if ctx.hub is None or not ctx.hub.is_connected(crew.endpoint_id):
            raise Refusal(409, CREW_OFFLINE, "The Crew is offline.")
        if ctx.cluster is not None:
            await self._charge_mint_shared(ctx, member.id)
        else:
            self._charge_mint(member.id, ctx.clock())
        token, expires_at = ctx.signer.mint_access_token(
            user=ids.relay_user_id(member.id), endpoint_id=crew.endpoint_id
        )
        return {
            "accessToken": token,
            "expiresAt": int(expires_at),
            "renewInSeconds": ACCESS_RENEW_SECONDS
            - self._rng.randint(0, ACCESS_RENEW_SPREAD_SECONDS),
        }

    @staticmethod
    async def _charge_mint_shared(ctx: ServerContext, member_id: str) -> None:
        """:meth:`_charge_mint` across every replica of a cluster."""
        store = ctx.store
        counted, oldest = await store.call(
            store.rate_add, "access-mint", member_id, MINT_LIMIT, MINT_WINDOW_SECONDS
        )
        if not counted:
            wait = max(1, math.ceil(MINT_WINDOW_SECONDS - (ctx.clock() - oldest)))
            raise Refusal(429, THROTTLED, "Rate exceeded.", headers={"Retry-After": str(wait)})

    def _charge_mint(self, member_id: str, now: float) -> None:
        window = self._mints.pop(member_id, None) or deque()
        while window and now - window[0] >= MINT_WINDOW_SECONDS:
            window.popleft()
        # Re-inserted last, so the dict's order is least recently used first.
        self._mints[member_id] = window
        while len(self._mints) > MINT_TRACKED_MEMBERS:
            self._mints.pop(next(iter(self._mints)))
        if len(window) >= MINT_LIMIT:
            wait = max(1, math.ceil(MINT_WINDOW_SECONDS - (now - window[0])))
            raise Refusal(429, THROTTLED, "Rate exceeded.", headers={"Retry-After": str(wait)})
        window.append(now)


def _page_start(token: Any) -> int:
    if token is None:
        return 0
    if (
        not isinstance(token, str)
        or not token.startswith(_NEXT_TOKEN_PREFIX)
        or not token[1:].isdigit()
        or len(token) > 12
    ):
        raise _invalid("nextToken is not one this service issued.")
    return int(token[1:])


def _owner_active(store: Store, crew: Crew) -> bool:
    owner = store.member(crew.owner_id)
    return owner is not None and owner.is_active


def _renew_lease(ctx: ServerContext, crew_id: str, instance: str, *, mint: bool) -> _Renewal:
    """Check the Crew may run, hold its lease, and mint a host token when one is due.

    Runs as one store call with no ``await`` between the reads and the hold, so
    they see one moment.
    """
    store = ctx.store
    crew = store.crew(crew_id)
    if crew is None or crew.desired != DESIRED_RUNNING or not _owner_active(store, crew):
        raise _not_granted()
    now = ctx.clock()
    before = store.lease(crew.id)
    held, blocking = store.hold_lease(crew.id, instance, LEASE_SECONDS)
    if held is None:
        assert blocking is not None
        raise Refusal(
            409,
            IDENTITY_IN_USE,
            "Another instance holds the lease.",
            extra={"takeoverAfter": int(math.ceil(blocking.expires_at))},
        )
    started = before is None or before.instance_id != instance or before.expires_at <= now
    token: Optional[str] = None
    token_expires = 0.0
    if mint or not held.host_token_jti or held.host_token_exp - now < MINT_THRESHOLD_SECONDS:
        token, claims = ctx.signer.mint_host_token(
            endpoint_id=crew.endpoint_id,
            subject=host_token_subject(crew),
            instance_id=instance,
        )
        store.record_host_token(crew.id, instance, claims.jti, claims.expires_at)
        token_expires = claims.expires_at
    return _Renewal(
        crew=crew,
        lease_version=held.lease_version,
        lease_expires_at=held.expires_at,
        started=started,
        token=token,
        token_expires_at=token_expires,
    )


def _openable_crews(store: Store, member: Member) -> list[Crew]:
    """Crews shared with *member* first, then their own, each group by name."""
    crews = [c for c in store.crews_visible_to(member) if store.can_open(member, c)]
    return sorted(crews, key=lambda c: (c.owner_id == member.id, c.name, c.id))


def _openable_crew(store: Store, member: Member, endpoint_id: str) -> Optional[Crew]:
    crew = store.crew_by_endpoint(endpoint_id)
    if crew is None or crew.desired != DESIRED_RUNNING or not store.can_open(member, crew):
        return None
    return crew


SERVICE_KEY: web.AppKey[LeaseService] = web.AppKey("private_crews_lease_service", LeaseService)


def install(app: web.Application, service: Optional[LeaseService] = None) -> LeaseService:
    """Route ``POST /cps`` (both spellings) to one :class:`LeaseService`."""
    service = service or LeaseService()
    app[SERVICE_KEY] = service
    for path in LEASE_PATHS:
        app.router.add_post(path, service.handle)
    return service
