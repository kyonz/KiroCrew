"""Whose Kiro identity a Crew runs on: who may choose it, and what a launch hands over.

A Crew's ``run_as`` is one of:

* ``owner``: the Crew runs on its owner. A personal Crew gets the Kiro API key
  the owner stored (``PUT /api/v1/me/kiro-key``, sealed in
  ``member_credentials`` under the context ``member-kiro-key:<member id>``) as
  ``KIRO_API_KEY``. A team Crew never gets it (:func:`delivers_owner_key`): the
  key reaches the agent's environment, where every teammate's commands could
  read a durable credential of the owner's, so the owner signs in inside the
  Crew's own dashboard instead, as they do without a stored key. That sign-in
  stays on the Crew's volume in a store the agent sandbox masks. On a team Crew
  every teammate's work then runs on the owner's account.
* ``service:<id>``: one of the server's ``run_as.service_accounts``, an identity
  the organization owns; the launch delivers its environment, every value a
  secret reference resolved at that moment. Everyone who can work in a Crew on
  it can read that environment through the agent: ``groups`` limits who may
  choose the account, not who reads it. Its environment may carry any agent
  harness's model credential, each harness declaring the variables it signs in
  with (``AgentAuthDeclaration.server_credential_env``: ``KIRO_API_KEY`` for Kiro,
  ``ANTHROPIC_API_KEY`` for Claude Code), so a service account is also how a
  harness that otherwise signs in from a terminal reaches a team Crew
  (:func:`harnesses_of`). A person's own full sign-in of such a harness never
  does: a team Crew has no Terminal over the relay, and the owner stores no key
  on this server but Kiro's, which a team Crew never gets. The only personal way
  in is a harness's limited token, which the Crew's owner makes inside the Crew
  (``kiro_crew.hosted_limited_token``) and this server never sees.

Who may choose (:func:`check_choice`): the creator at creation, later the
Crew's owner or an admin. ``owner`` only by the owner themselves, so an admin
cannot put a Crew onto someone else's credential; a service account only for
the Crew kinds it lists, and, when it names ``groups``, only by a member of one
of them (admins always may). A change applies at the Crew's next start.

What a launch hands over (:func:`identity_env`) is part of the launch's secret
half only, the one place both delivery paths (a backend calling
``LaunchSpec.secrets`` and a runner claiming a ``start``) take it from, so it
never sits in a runner's work queue or a stored sandbox reference. A launch
whose identity cannot be resolved fails with a detail the owner reads.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Optional

from kiro_crew.agent_sdk.backends import backend_to_stored
from kiro_crew.agent_sdk.host_auth_remote import backends_signed_in_by, credentials_by_env
from kiro_crew.private_crews.config import (
    RUN_AS_OWNER,
    RUN_AS_SERVICE_PREFIX,
    ConfigError,
    RunAsConfig,
    ServerConfig,
    ServiceAccount,
    resolve_secret,
)
from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_crews.sandboxes.base import SandboxError
from kiro_crew.private_crews.secret_box import SecretBox, SecretBoxError
from kiro_crew.private_crews.store import KIND_PERSONAL, Crew, Member, Store
from kiro_crew.private_crews.store_credentials import KIRO_API_KEY_KIND

ENV_KIRO_API_KEY = "KIRO_API_KEY"
MODE_OWNER = "owner"
MODE_SERVICE = "service"
_BOX_KEY = "private_crews.run_as.box"


class RunAsRefused(Exception):
    """A choice the caller may not make; ``code`` and ``status`` are the API's."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def delivers_owner_key(kind: str) -> bool:
    """Whether a ``kind`` Crew on its owner gets the owner's stored Kiro API key.

    Only a personal Crew, which no one but its owner works in: the key lands in the
    agent's environment, so on a team Crew any teammate could read it.
    """
    return kind == KIND_PERSONAL


def member_key_context(member_id: str) -> str:
    """The sealing context of ``member_id``'s Kiro API key: a copy in another row never opens."""
    return f"member-kiro-key:{member_id}"


def service_id_of(value: str) -> str:
    """The service account id ``value`` names, or ``""`` for ``owner`` and anything else."""
    return value[len(RUN_AS_SERVICE_PREFIX) :] if value.startswith(RUN_AS_SERVICE_PREFIX) else ""


def mode_of(value: str) -> str:
    return MODE_OWNER if value == RUN_AS_OWNER else MODE_SERVICE


def harnesses_of(account: ServiceAccount) -> tuple[str, ...]:
    """The agent harnesses (config ids, ``kiro`` for Kiro CLI) whose own credential
    ``account``'s environment carries, so a Crew on it runs them with no sign-in."""
    return tuple(backend_to_stored(b) for b in backends_signed_in_by(account.env))


def harness_credentials() -> list[dict[str, Any]]:
    """Each variable a service account may carry to sign a harness in, with the
    harnesses (config ids) it signs in, in the harness table's order."""
    return [
        {"env": name, "harnesses": [backend_to_stored(b) for b in backends]}
        for name, backends in credentials_by_env()
    ]


# -- choosing -------------------------------------------------------------------------


def _in_groups(member: Member, account: ServiceAccount) -> bool:
    return (
        not account.groups or member.is_admin or bool(set(member.group_keys) & set(account.groups))
    )


def check_choice(config: RunAsConfig, actor: Member, owner_id: str, kind: str, value: str) -> str:
    """``value`` if ``actor`` may put a ``kind`` Crew owned by ``owner_id`` on it."""
    if value == RUN_AS_OWNER:
        if kind not in config.owner_kinds:
            raise RunAsRefused(
                400,
                "run_as_not_allowed",
                f"On this server {kind} Crews cannot run on their owner's Kiro account.",
            )
        if actor.id != owner_id:
            raise RunAsRefused(
                403,
                "run_as_owner_only",
                "Only the Crew's owner can put it on their own Kiro account.",
            )
        return value
    account = config.service(service_id_of(value))
    if account is None:
        raise RunAsRefused(
            400, "unknown_service_account", "Choose owner or one of the server's service accounts."
        )
    if kind not in account.kinds:
        raise RunAsRefused(
            400, "run_as_not_allowed", f"{account.name} is not available for {kind} Crews."
        )
    if not _in_groups(actor, account):
        raise RunAsRefused(
            403, "run_as_not_allowed", f"{account.name} is limited to groups you are not in."
        )
    return value


@dataclass(frozen=True)
class Choice:
    value: str
    mode: str
    name: str
    description: str = ""
    #: The harnesses a service account signs in (:func:`harnesses_of`); empty for
    #: ``owner``, whose harness is signed in inside the Crew.
    harnesses: tuple[str, ...] = ()

    def to_public(self) -> dict[str, Any]:
        return {
            "value": self.value,
            "mode": self.mode,
            "name": self.name,
            "description": self.description,
            "harnesses": list(self.harnesses),
        }


def choices_for(config: RunAsConfig, member: Member, kind: str) -> list[Choice]:
    """What ``member`` may choose for a ``kind`` Crew of their own, owner first."""
    out: list[Choice] = []
    if kind in config.owner_kinds:
        out.append(Choice(RUN_AS_OWNER, MODE_OWNER, member.label))
    for account in config.service_accounts:
        if kind in account.kinds and _in_groups(member, account):
            out.append(
                Choice(
                    RUN_AS_SERVICE_PREFIX + account.id,
                    MODE_SERVICE,
                    account.name,
                    account.description,
                    harnesses_of(account),
                )
            )
    return out


def label_for(config: ServerConfig, crew: Crew, owner: Optional[Member]) -> str:
    """The name a person reads for what ``crew`` runs on."""
    if crew.run_as == RUN_AS_OWNER:
        return owner.label if owner is not None else crew.owner_id
    account = config.run_as.service(service_id_of(crew.run_as))
    return account.name if account is not None else service_id_of(crew.run_as)


# -- the owner's own key --------------------------------------------------------------


def box_of(ctx: ServerContext) -> SecretBox:
    """The server's secret box: the settings service's, or one opened for this context."""
    from kiro_crew.private_crews.settings import EXTRA_KEY

    settings = ctx.extras.get(EXTRA_KEY)
    box = getattr(settings, "box", None)
    if isinstance(box, SecretBox):
        return box
    cached = ctx.extras.get(_BOX_KEY)
    if not isinstance(cached, SecretBox):
        cached = ctx.extras[_BOX_KEY] = SecretBox.for_home(ctx.config.home)
    return cached


def store_member_key(ctx: ServerContext, member: Member, key: str) -> dict[str, Any]:
    """Seal and keep ``member``'s Kiro API key; its public facts."""
    from kiro_crew.private_crews.settings import secret_hint

    sealed = box_of(ctx).seal(key, member_key_context(member.id))
    stored = ctx.store.set_member_credential(member.id, KIRO_API_KEY_KIND, sealed, secret_hint(key))
    return stored.to_public()


def member_key_view(store: Store, member_id: str) -> dict[str, Any]:
    stored = store.member_credential(member_id, KIRO_API_KEY_KIND)
    return stored.to_public() if stored else {"set": False, "hint": None, "updated_at": None}


# -- launching ------------------------------------------------------------------------


def identity_env(ctx: ServerContext, crew: Crew) -> dict[str, str]:
    """The environment that makes ``crew`` run as its ``run_as``; blocking.

    Raises :class:`SandboxError` with the detail the Crew's owner sees when the
    identity cannot be used now.
    """
    config = ctx.config.run_as
    if crew.run_as == RUN_AS_OWNER:
        owner = ctx.store.member(crew.owner_id)
        if owner is None or not owner.is_active:
            raise SandboxError("the Crew runs on its owner's account, which is disabled")
        if crew.kind not in config.owner_kinds:
            raise SandboxError(
                f"this server no longer lets {crew.kind} Crews run on their owner's account;"
                " choose a service account"
            )
        if not delivers_owner_key(crew.kind):
            return {}
        stored = ctx.store.member_credential(owner.id, KIRO_API_KEY_KIND)
        if stored is None:
            return {}
        try:
            return {ENV_KIRO_API_KEY: box_of(ctx).open(stored.sealed, member_key_context(owner.id))}
        except SecretBoxError:
            raise SandboxError(
                "the owner's stored Kiro API key does not open with this server's key;"
                " the owner must store it again"
            ) from None
    account_id = service_id_of(crew.run_as)
    account = config.service(account_id)
    if account is None:
        raise SandboxError(f"the service account {account_id!r} no longer exists")
    if crew.kind not in account.kinds:
        raise SandboxError(f"the service account {account.name} no longer allows {crew.kind} Crews")
    env: dict[str, str] = {}
    for name, reference in account.env.items():
        try:
            env[name] = resolve_secret(reference)
        except ConfigError as exc:
            raise SandboxError(f"the service account {account.name}: {exc}") from None
    return env


async def resolve_identity(ctx: ServerContext, crew: Crew) -> dict[str, str]:
    """:func:`identity_env` on a worker thread: a ``file:`` secret is a disk read and
    a stored key an AES-GCM open, neither of which belongs on the event loop. Its
    few store reads take the store's lock there like any other caller's."""
    return await asyncio.to_thread(identity_env, ctx, crew)
