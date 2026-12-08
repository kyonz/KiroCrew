"""Signing a hosted Crew's agent harness in from a person's own browser.

A **hosted** Crew runs on a machine nobody who uses it sits at: a Private Shared
Crews server starts it in a sandbox (``kirocrew private-crews join``) and people
reach its dashboard only through the relay. Every harness sign-in therefore has to
finish from a browser on another machine, and the ones that need a browser, or a
loopback callback, on the Crew's own machine cannot. This module answers three
questions for such a Crew, and nothing for any other:

* **Which harnesses can be signed in here** (:func:`remote_sign_in`). Each harness
  declares the sign-ins that finish remotely
  (``agent_sdk.host_auth.AgentAuthDeclaration.remote_sign_in``); which of those
  this Crew offers follows from how it is hosted:

  ============== =============================================================
  method         offered when
  ============== =============================================================
  ``kiro_device`` the Crew does not run on a service account (the server owns
                 that identity, :func:`sign_in_refusal`)
  ``server_key`` the launch delivered one of the harness's own
                 ``server_credential_env`` variables (``KIRO_API_KEY`` for
                 Kiro, ``ANTHROPIC_API_KEY`` for Claude Code)
  ``harness_key`` always: the harness's own card stores the key
                 (``dashboard.handlers.harness_keys``)
  ``terminal``   the dashboard Terminal is on. Over the relay only the Crew's
                 owner reaches it (:func:`hosted_relay_owner`); a teammate never
                 does (``shared_crew.teammate_access``)
  ``limited_token`` the Crew does not run on a service account: its owner mints
                 a token the harness's vendor limits to running the model, from
                 Settings > Agent Harness (``hosted_limited_token``)
  ============== =============================================================

  A harness none of whose methods is offered is **not available** on this Crew:
  ``GET /api/acp-backends`` says so on its row and the config PATCH refuses to
  select it (:func:`selection_refusal`). Whatever the owner signs a harness in
  with sits in the Crew's home or environment, so once the Crew is shared every
  teammate's agent can reach it; the server asks the owner to confirm that when
  they share (``private_crews.share_credentials``), and the harness cards say so
  on a shared Crew.
* **Who may sign it in** (:func:`sign_in_refusal`). The Crew's owner, and only
  them: the relay makes every person it delivers a teammate except the one whose
  relay user ID the launch names (``KIROCREW_PRIVATE_CREWS_OWNER``), whom the
  relay ingress binds as the owner (:func:`hosted_relay_owner`). A teammate works
  in the Crew on the owner's sign-in and cannot replace it, sign it out or point
  the harness at another key. On a Crew that runs on a service account the Kiro
  identity is the organization's, delivered by the server, so nobody signs in to
  Kiro inside it.
* **What to call the host** in a sentence (:attr:`Hosting.server_name`).

Hosted is read from the launch contract (``KIROCREW_PRIVATE_CREWS_URL`` in the
gateway's environment), never from a request: a request decides who is asking,
the environment decides what this Crew is.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Mapping, NamedTuple, Optional, Tuple
from urllib.parse import urlsplit

from kiro_crew.agent_sdk.host_auth import (
    REMOTE_SIGN_IN_HARNESS_KEY,
    REMOTE_SIGN_IN_KIRO_DEVICE,
    REMOTE_SIGN_IN_LIMITED_TOKEN,
    REMOTE_SIGN_IN_SERVER_KEY,
    REMOTE_SIGN_IN_TERMINAL,
    declaration_for,
)
from kiro_crew.agent_sdk.host_auth_remote import server_credential_env_names

#: The launch contract's names (``private_crews.sandboxes.base``), repeated rather
#: than imported so a gateway that is not hosted imports nothing of the server.
ENV_SERVER_URL = "KIROCREW_PRIVATE_CREWS_URL"
ENV_RUN_AS = "KIROCREW_PRIVATE_CREWS_RUN_AS"
ENV_OWNER = "KIROCREW_PRIVATE_CREWS_OWNER"

_RUN_AS_SERVICE_PREFIX = "service:"
_MAX_VALUE_CHARS = 256

#: Why a harness is not available on a hosted Crew; the dashboard words each.
#: Its only sign-in needs a browser on the Crew's own machine.
REASON_LOCAL_BROWSER_ONLY = "local_browser_only"
#: Its sign-in runs in a terminal, and this Crew offers none over the relay.
REASON_NO_TERMINAL = "no_terminal"
#: It signs in to Kiro, and the server owns this Crew's Kiro identity without
#: delivering one this harness can use.
REASON_SERVER_MANAGED = "server_managed"
#: A Crew on its owner: the harness needs a key the server delivers, which only a
#: service account carries; an admin can add one and the owner can move the Crew
#: onto it.
REASON_NEEDS_SERVICE_ACCOUNT = "needs_service_account"
#: The service account this Crew runs on carries none of the harness's keys; an
#: admin can add one to it.
REASON_SERVICE_ACCOUNT_LACKS_KEY = "service_account_lacks_key"

#: The config paths that pick the harness a session runs on.
HARNESS_PICK_PATHS = frozenset(
    {"agent.acp_backend", "agent.member_acp_backend", "knowledge.extraction_backend"}
)

CODE_HARNESS_UNAVAILABLE = "harness_unavailable_hosted"
CODE_OWNER_ONLY = "sign_in_owner_only"
CODE_SERVER_MANAGED = "sign_in_managed_by_server"


@dataclass(frozen=True)
class Hosting:
    """How this Crew is hosted, from its launch environment."""

    server_url: str
    #: ``owner:<member id>`` or ``service:<id>``.
    run_as: str = ""
    #: The owner's relay user ID, or ``""`` when the launch did not name one.
    owner_user_id: str = ""
    #: The harness credentials (``AgentAuthDeclaration.server_credential_env``) that
    #: reached the gateway with the launch.
    server_credentials: FrozenSet[str] = frozenset()

    @property
    def server_host(self) -> str:
        return urlsplit(self.server_url).hostname or self.server_url

    @property
    def service_account(self) -> bool:
        return self.run_as.startswith(_RUN_AS_SERVICE_PREFIX)



def _value(environ: Mapping[str, str], name: str) -> str:
    return str(environ.get(name) or "").strip()[:_MAX_VALUE_CHARS]


def hosting(environ: Optional[Mapping[str, str]] = None) -> Optional[Hosting]:
    """This Crew's hosting, or ``None`` when it is not hosted. Reads the environment only."""
    env = os.environ if environ is None else environ
    url = _value(env, ENV_SERVER_URL)
    if not url:
        return None
    return Hosting(
        server_url=url,
        run_as=_value(env, ENV_RUN_AS),
        owner_user_id=_value(env, ENV_OWNER),
        server_credentials=frozenset(
            name for name in server_credential_env_names() if _value(env, name)
        ),
    )


def offered_methods(backend: str, host: Hosting, *, terminal_on: bool) -> Tuple[str, ...]:
    """The remote sign-ins of *backend* that this hosted Crew offers, in declared order."""
    declaration = declaration_for(backend)
    offered = {
        REMOTE_SIGN_IN_KIRO_DEVICE: not host.service_account,
        REMOTE_SIGN_IN_SERVER_KEY: any(
            name in host.server_credentials for name in declaration.server_credential_env
        ),
        REMOTE_SIGN_IN_HARNESS_KEY: True,
        REMOTE_SIGN_IN_TERMINAL: terminal_on,
        # A service account's Crew runs on the organization's credentials, never
        # on a token of one person's account.
        REMOTE_SIGN_IN_LIMITED_TOKEN: not host.service_account,
    }
    return tuple(m for m in declaration.remote_sign_in if offered.get(m, False))


def remote_sign_in(backend: str, host: Hosting, *, terminal_on: bool) -> Dict[str, Any]:
    """*backend*'s row field on a hosted Crew: ``supported``, the offered ``methods``,
    the ``server_credential`` the server could deliver for it (``""`` when none) and,
    when it is not supported, the ``reason`` code."""
    declaration = declaration_for(backend)
    credential = declaration.server_credential_env[0] if declaration.server_credential_env else ""
    methods = offered_methods(backend, host, terminal_on=terminal_on)
    if methods:
        return {
            "supported": True,
            "methods": list(methods),
            "reason": "",
            "server_credential": credential,
        }
    return {
        "supported": False,
        "methods": [],
        "reason": _unavailable_reason(declaration.remote_sign_in, host),
        "server_credential": credential,
    }


def _unavailable_reason(declared: Tuple[str, ...], host: Hosting) -> str:
    """Why none of *declared* is offered on *host*, as the remedy a person can take.

    On a service account the organization's key is the way in, so a harness that
    takes one is pointed at the account that should carry it. Otherwise a harness
    that signs in from a terminal is pointed at the Terminal, which the owner can
    turn on, and one that takes a delivered key at the service account that would
    carry it.
    """
    if not declared:
        return REASON_LOCAL_BROWSER_ONLY
    if REMOTE_SIGN_IN_SERVER_KEY in declared and host.service_account:
        return REASON_SERVICE_ACCOUNT_LACKS_KEY
    if REMOTE_SIGN_IN_TERMINAL in declared:
        return REASON_NO_TERMINAL
    if REMOTE_SIGN_IN_SERVER_KEY in declared:
        return REASON_NEEDS_SERVICE_ACCOUNT
    return REASON_SERVER_MANAGED


def terminal_on() -> bool:
    """Whether the dashboard Terminal is on here: config and security policy. Blocking."""
    from kiro_crew.dashboard.handlers.terminal_session import terminal_on as read_terminal_on

    return read_terminal_on()


def product_name() -> str:
    """The branded product name this Crew shows, ``""`` for the stock one. Blocking."""
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        return str(KiroCrewConfig.load().dashboard.white_label.product_name or "")
    except Exception:  # noqa: BLE001 - the host name stands in
        return ""


def server_name(host: Hosting, product_name: str = "") -> str:
    """What to call the host in a sentence: its branded product name, else its host name."""
    return product_name.strip() or host.server_host


class Refusal(NamedTuple):
    """A refused request: the HTTP status, the error code and the advisory sentence."""

    status: int
    code: str
    message: str


def selection_refusal(
    backend: str, host: Optional[Hosting], *, terminal_on: bool
) -> Optional[Refusal]:
    """Why picking *backend* (a runtime id) is refused on this Crew, or ``None``."""
    if host is None or remote_sign_in(backend, host, terminal_on=terminal_on)["supported"]:
        return None
    return Refusal(
        409,
        CODE_HARNESS_UNAVAILABLE,
        "This agent harness can't be signed in on this hosted Crew.",
    )


def _relay_caller(request: Any) -> Any:
    from kiro_crew.dashboard.kiro_relay.caller import published_relay_caller

    return published_relay_caller(request)


def browser_is_remote(request: Any) -> bool:
    """Whether *request* came through the Kiro relay, from a browser on another machine."""
    return _relay_caller(request) is not None


def _origin(url: str) -> str:
    parts = urlsplit(url.strip())
    return f"{parts.scheme.lower()}://{(parts.netloc or '').lower()}"


def hosted_relay_owner(issuer: str, environ: Optional[Mapping[str, str]] = None) -> str:
    """The relay user ID to bind as owner of a team host connection *issuer* issued.

    Answers the launch's owner (``KIROCREW_PRIVATE_CREWS_OWNER``) only when this
    Crew is hosted and *issuer*, the host token's ``iss``, is the very server
    that launched it, so the owner is told apart only on a connection that
    server holds. Any other connection (the Kiro relay's, above all) answers
    ``""`` and keeps every relayed person a teammate. Reads the environment only.
    """
    from kiro_crew.dashboard.kiro_relay.caller import is_kiro_user_id

    host = hosting(environ)
    if host is None or not isinstance(issuer, str) or not issuer:
        return ""
    if _origin(issuer) != _origin(host.server_url):
        return ""
    return host.owner_user_id if is_kiro_user_id(host.owner_user_id) else ""


def is_crew_owner(request: Any, host: Hosting) -> bool:
    """Whether the relayed caller of *request* is this hosted Crew's owner.

    The relay ingress decides it once, when it binds the host connection
    (:func:`hosted_relay_owner`), so every surface reads the same answer. A
    request that did not come through the relay is not asked here: it is someone
    on the Crew's own machine, whom the dashboard's own owner gates already decide.
    """
    caller = _relay_caller(request)
    return caller is not None and caller.is_owner


def sign_in_refusal(request: Any, *, kiro_identity: bool = False) -> Optional[Refusal]:
    """Why *request* may not sign this Crew's harness in, or ``None`` when it may.

    ``None`` on a Crew that is not hosted and for a request that did not come
    through the relay: the route's own owner gate decides those.
    *kiro_identity* marks a Kiro sign-in or sign-out, which a Crew on a service
    account refuses to everyone.
    """
    host = hosting()
    if host is None or not browser_is_remote(request):
        return None
    if kiro_identity and host.service_account:
        return Refusal(
            409,
            CODE_SERVER_MANAGED,
            "This Crew runs on an account its server manages, so nobody signs in to Kiro here.",
        )
    if not is_crew_owner(request, host):
        return Refusal(403, CODE_OWNER_ONLY, "Only this Crew's owner can sign its agent in.")
    return None


def may_manage_sign_in(request: Any) -> bool:
    """Whether *request* may store a harness credential: the machine owner, or a
    hosted Crew's owner reaching it through the relay."""
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request

    host = hosting()
    if host is not None and browser_is_remote(request):
        return is_crew_owner(request, host)
    return is_host_owner_dashboard_request(request)


def hosted_payload(request: Any, host: Hosting, product_name: str = "") -> Dict[str, Any]:
    """The ``hosted`` object ``GET /api/acp-backends`` sends on a hosted Crew."""
    return {
        "server_name": server_name(host, product_name),
        "service_account": host.service_account,
        "may_sign_in": sign_in_refusal(request) is None,
    }
