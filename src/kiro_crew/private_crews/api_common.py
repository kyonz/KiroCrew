"""What every ``/api/v1`` handler shares: errors, body validation and the route table.

The route table is the single description of the API. :func:`register` adds its
routes to the router and :mod:`~kiro_crew.private_crews.api_openapi` renders the
same rows as the OpenAPI document, so the published contract cannot drift from
what the server answers. A request body is validated by the very JSON Schema the
document publishes (:func:`validate`, a strict subset: ``object`` with
``required`` and no extra keys (or ``additionalProperties: true`` for a document
another reader checks), ``string`` with lengths, ``enum`` and
``pattern``, ``integer`` with bounds, ``boolean``, ``array`` of one item shape).

Errors are always ``{"error": {"code", "message"}, "code"}`` with a stable ``code`` a
program branches on and a ``message`` a person reads; the top-level ``code``
repeats the nested one for clients written to the dashboard's error contract. A
refusal the caller can answer (a share that needs confirming) adds its facts to
``error`` under names of its own (:attr:`ApiError.detail`).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Mapping, Optional

from aiohttp import web

from kiro_crew.private_crews.context import (
    AUTH_KIND_KEY,
    MEMBER_KEY,
    ServerContext,
    context_of,
)
from kiro_crew.private_crews.store import Member, StoreError, is_busy
from kiro_crew.stream_capped_read import read_capped

logger = logging.getLogger(__name__)

API_PREFIX = "/api/v1"
#: The largest JSON body an API call reads.
MAX_BODY_BYTES = 64 * 1024

#: Who may call a route.
ACCESS_PUBLIC = "public"
ACCESS_MEMBER = "member"
ACCESS_ADMIN = "admin"

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]

_STATUS_FOR_STORE_CODE = {
    "not_found": 404,
    "crew_limit": 409,
    "last_admin": 409,
    "registration_refused": 403,
    "account_exists": 409,
    "already_set_up": 409,
    "token_limit": 409,
}
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


class ApiError(Exception):
    """An answer other than success: raised by a handler, rendered by the middleware."""

    def __init__(
        self, status: int, code: str, message: str, detail: Optional[Mapping[str, Any]] = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        #: More of the refusal for a program to act on; never ``code`` or ``message``.
        self.detail = dict(detail or {})


def error_response(
    status: int, code: str, message: str, detail: Optional[Mapping[str, Any]] = None
) -> web.Response:
    error = {**(detail or {}), "code": code, "message": message}
    return web.json_response({"error": error, "code": code}, status=status)


def not_found(what: str = "Crew") -> ApiError:
    return ApiError(404, "not_found", f"No such {what}.")


def from_store_error(exc: StoreError) -> ApiError:
    status = _STATUS_FOR_STORE_CODE.get(exc.code, 400)
    return ApiError(status, exc.code, str(exc))


def json_ok(payload: Any, *, created: bool = False) -> web.Response:
    """A success answer: 200, or 201 for a call that made a record."""
    headers = {"Cache-Control": "no-store"}
    if created:
        return web.json_response(payload, status=201, headers=headers)
    return web.json_response(payload, headers=headers)


# -- request helpers -------------------------------------------------------------------


def ctx_of(request: web.Request) -> ServerContext:
    return context_of(request.app)


def member_of(request: web.Request) -> Member:
    """The signed-in member; the sign-in middleware guarantees one on member routes."""
    member = request.get(MEMBER_KEY)
    if not isinstance(member, Member):
        raise ApiError(401, "unauthenticated", "Sign in first.")
    return member


def auth_kind_of(request: web.Request) -> str:
    return str(request.get(AUTH_KIND_KEY) or "")


async def call(ctx: ServerContext, method: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run a store method (or ``ctx.audit``) through :meth:`Store.call`, mapping its refusals.

    The method runs inline on the event loop (the store's module docstring says why).
    """
    try:
        return await ctx.store.call(method, *args, **kwargs)
    except StoreError as exc:
        raise from_store_error(exc) from None


async def read_body(request: web.Request, schema: Mapping[str, Any]) -> dict[str, Any]:
    """The request's JSON body, validated against ``schema``; ``{}`` when it has none."""
    if request.content_length is not None and request.content_length > MAX_BODY_BYTES:
        raise ApiError(413, "body_too_large", "The request body is too large.")
    raw = await read_capped(request.content, MAX_BODY_BYTES)
    if len(raw) > MAX_BODY_BYTES:
        raise ApiError(413, "body_too_large", "The request body is too large.")
    if not raw.strip():
        data: Any = {}
    else:
        if request.content_type != "application/json":
            raise ApiError(415, "unsupported_media_type", "Send the body as application/json.")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "invalid_json", "The body is not valid JSON.") from None
    return validate(data, schema, "body")


def query_int(request: web.Request, name: str, default: int, low: int, high: int) -> int:
    raw = request.query.get(name)
    if raw is None or raw == "":
        return default
    if not raw.isdigit() or not low <= int(raw) <= high:
        raise ApiError(
            400, "invalid_request", f"{name} must be a whole number from {low} to {high}."
        )
    return int(raw)


def query_text(request: web.Request, name: str, limit: int = 128) -> str:
    value = request.query.get(name, "").strip()
    if len(value) > limit or _CONTROL_RE.search(value):
        raise ApiError(400, "invalid_request", f"{name} must be at most {limit} characters.")
    return value


# -- validation ------------------------------------------------------------------------


def _invalid(where: str, message: str) -> ApiError:
    return ApiError(400, "invalid_request", f"{where} {message}.")


def validate(value: Any, schema: Mapping[str, Any], where: str) -> Any:
    """``value`` checked against ``schema``; strings marked ``x-trim`` come back trimmed."""
    kind = schema.get("type")
    if kind == "object":
        if not isinstance(value, dict):
            raise _invalid(where, "must be an object")
        if schema.get("additionalProperties") is True:
            # A free-form document, checked by the reader it is handed to.
            return value
        props: Mapping[str, Any] = schema.get("properties", {})
        unknown = sorted(set(value) - set(props))
        if unknown:
            raise _invalid(where, f"has unknown fields: {', '.join(unknown)}")
        missing = [k for k in schema.get("required", ()) if k not in value]
        if missing:
            raise _invalid(where, f"is missing: {', '.join(missing)}")
        return {k: validate(v, props[k], f"{k}") for k, v in value.items()}
    if kind == "string":
        if not isinstance(value, str):
            raise _invalid(where, "must be a string")
        if schema.get("x-trim"):
            value = value.strip()
        if _CONTROL_RE.search(value):
            raise _invalid(where, "must not contain control characters")
        if len(value) < schema.get("minLength", 0):
            raise _invalid(where, f"must be at least {schema['minLength']} characters")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            raise _invalid(where, f"must be at most {schema['maxLength']} characters")
        if "enum" in schema and value not in schema["enum"]:
            raise _invalid(where, f"must be one of {', '.join(schema['enum'])}")
        if "pattern" in schema and not re.fullmatch(schema["pattern"], value):
            raise _invalid(where, "is not in the expected form")
        return value
    if kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise _invalid(where, "must be a whole number")
        low, high = schema.get("minimum"), schema.get("maximum")
        if (low is not None and value < low) or (high is not None and value > high):
            raise _invalid(where, f"must be from {low} to {high}")
        return value
    if kind == "boolean":
        if not isinstance(value, bool):
            raise _invalid(where, "must be true or false")
        return value
    if kind == "array":
        if not isinstance(value, list):
            raise _invalid(where, "must be a list")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise _invalid(where, f"holds at most {schema['maxItems']} items")
        return [validate(v, schema["items"], f"{where}[{i}]") for i, v in enumerate(value)]
    raise ValueError(f"unsupported schema type {kind!r}")  # a bug in a route table row


# -- the route table -------------------------------------------------------------------


@dataclass(frozen=True)
class Route:
    """One API operation: what the router serves and what the document says."""

    method: str
    path: str
    handler: Handler
    operation_id: str
    summary: str
    access: str = ACCESS_MEMBER
    tag: str = "crews"
    body: Optional[Mapping[str, Any]] = None
    response: Optional[Mapping[str, Any]] = None
    status: int = 200
    query: tuple[tuple[str, str, str], ...] = ()
    #: Only a browser session may call it, never an API token.
    session_only: bool = False
    description: str = ""
    extra: Mapping[str, Any] = field(default_factory=dict)

    @property
    def full_path(self) -> str:
        return API_PREFIX + self.path


ROUTE_KEY = "private_crews_route"


def register(app: web.Application, routes: list[Route]) -> None:
    """Add every row to ``app``'s router, each wrapped to enforce its own access."""
    for route in routes:
        app.router.add_route(route.method, route.full_path, _guarded(route))


def _guarded(route: Route) -> Handler:
    async def handler(request: web.Request) -> web.StreamResponse:
        request[ROUTE_KEY] = route
        if route.access != ACCESS_PUBLIC:
            member = member_of(request)
            if route.access == ACCESS_ADMIN and not member.is_admin:
                raise ApiError(403, "forbidden", "Only an admin may do this.")
            if route.session_only and auth_kind_of(request) != "session":
                raise ApiError(
                    403, "session_required", "Sign in with a browser to do this, not a token."
                )
        return await route.handler(request)

    handler.__name__ = route.operation_id
    return handler


@web.middleware
async def api_errors(request: web.Request, handler: Handler) -> web.StreamResponse:
    """Render every failure under ``/api/v1`` as the uniform error body."""
    if not request.path.startswith(API_PREFIX + "/") and request.path != API_PREFIX:
        return await handler(request)
    try:
        return await handler(request)
    except ApiError as exc:
        return error_response(exc.status, exc.code, exc.message, exc.detail)
    except web.HTTPException as exc:
        if exc.status < 400:
            raise
        code = {
            404: "not_found",
            405: "method_not_allowed",
            413: "body_too_large",
        }.get(exc.status, "http_error")
        return error_response(exc.status, code, exc.reason)
    except Exception as exc:  # noqa: BLE001 - every failure answers the uniform body
        if is_busy(exc):
            return error_response(503, "busy", "The server is busy. Try again.")
        logger.exception("private crews api: %s %s failed", request.method, request.path)
        return error_response(500, "internal_error", "Something went wrong on the server.")
