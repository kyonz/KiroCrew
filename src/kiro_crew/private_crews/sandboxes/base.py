"""The launch contract every sandbox backend implements.

A backend starts one thing for a Crew: a container or VM that runs
``kirocrew private-crews join`` with the environment :func:`launch_env` builds
(the table in ``docs/system-specs/modules/private-crews.md`` section 4). The
reconciler (:mod:`~kiro_crew.private_crews.sandboxes.orchestrator`) talks to a
backend only through :class:`SandboxBackend`, so the three backends are
interchangeable and each is tested against a fake of its own API.

Two rules every backend keeps:

* **The crew key is minted at delivery.** :class:`LaunchSpec` carries the public
  part of the environment and a :meth:`LaunchSpec.secrets` call that rotates the
  key (and resolves the profile's secret references and the identity the Crew
  runs on, :mod:`~kiro_crew.private_crews.run_as`) at the moment the backend
  hands them to the sandbox, so no key is ever stored in plain text, and a key
  minted for a launch that never happened stops nothing that runs.
* **Only names this server minted are touched.** A sandbox is named
  :func:`sandbox_name` of its Crew id, checked by :func:`checked_name` before any
  API call, so a backend never acts on a resource it did not create.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import (
    Any,
    Awaitable,
    Callable,
    Mapping,
    Optional,
    Protocol,
    Sequence,
    runtime_checkable,
)
from urllib.parse import urlsplit

from kiro_crew.gateway_shutdown_budget import TOTAL_SHUTDOWN_BUDGET_SECS
from kiro_crew.hosted_drain import ENV_DRAIN_SECONDS, configured_seconds
from kiro_crew.private_crews.config import (
    _SECRET_REF_RE,
    RUN_AS_OWNER,
    ConfigError,
    SandboxProfile,
    ServerConfig,
    resolve_secret,
)
from kiro_crew.private_crews.ids import CREW_ID_RE
from kiro_crew.private_crews.store import KIND_TEAM, Crew
from kiro_crew.relay_client.protocol import is_loopback_host

# -- the launch environment (spec section 4) -----------------------------------------------

ENV_URL = "KIROCREW_PRIVATE_CREWS_URL"
ENV_KEY = "KIROCREW_PRIVATE_CREWS_KEY"
ENV_KIND = "KIROCREW_PRIVATE_CREWS_KIND"
ENV_LEASE_HOSTS = "KIROCREW_RELAY_LEASE_HOSTS"
ENV_SHARED_CREW_PREVIEW = "KIROCREW_SHARED_CREW_PREVIEW"
ENV_HOME = "KIROCREW_HOME"
#: The console origins the server lets frame this Crew, space-separated (``""`` for
#: none). In the launch contract rather than the public ``/api/v1/info``: who may
#: embed is an access decision, delivered only to the organization's own sandboxes.
ENV_EMBED_ORIGINS = "KIROCREW_PRIVATE_CREWS_EMBED_ORIGINS"
#: Whose identity the Crew runs on: ``owner:<member id>`` or ``service:<id>``. Not a
#: secret; ``join`` compares it with the last launch's to drop a stale sign-in.
ENV_RUN_AS = "KIROCREW_PRIVATE_CREWS_RUN_AS"
#: The Crew owner's relay user ID (their member id). Not a secret: the relay names
#: the same person by it on every relayed request, so the Crew can tell its owner
#: apart from a teammate on a team Crew, where the relay makes everyone a teammate.
#: Only the owner may sign the Crew's agent harness in (``kiro_crew.hosted_sign_in``).
ENV_OWNER = "KIROCREW_PRIVATE_CREWS_OWNER"
# ``ENV_DRAIN_SECONDS`` (``KIROCREW_PRIVATE_CREWS_DRAIN_SECONDS``) is owned by
# :mod:`kiro_crew.hosted_drain`, which reads it in the Crew: the server's
# ``sandboxes.drain_seconds``, how long the Crew lets running work finish when
# asked to stop. Not a secret.

#: What a stopping Crew still needs once its drain ended: the gateway's own
#: bounded shutdown, and room for the signal and the exit.
STOP_MARGIN_SECONDS = TOTAL_SHUTDOWN_BUDGET_SECS + 10

#: The Crew image's own user and home (``deploy/private-crews/Dockerfile.crew``):
#: the persistent volume is mounted at the home, so the data home, kiro-cli's
#: sign-in and the agent's workspaces all survive a restart.
CONTAINER_HOME = "/home/kirocrew"
CONTAINER_DATA_HOME = CONTAINER_HOME + "/.kiro/crew"

#: Labels on every resource a backend creates, so an operator (and the backend
#: itself) can tell this server's sandboxes from anything else in the namespace.
MANAGED_BY_LABEL = "app.kubernetes.io/managed-by"
MANAGED_BY = "kirocrew-private-crews"
CREW_LABEL = "kirocrew.dev/crew"

# -- what a backend reports -----------------------------------------------------------------

#: No sandbox exists for the Crew.
SANDBOX_MISSING = "missing"
#: The sandbox is being created (scheduling, pulling, queued on a runner).
SANDBOX_PROVISIONING = "provisioning"
#: The sandbox runs and its Crew is starting.
SANDBOX_STARTING = "starting"
#: The sandbox runs.
SANDBOX_RUNNING = "running"
#: The sandbox is being stopped.
SANDBOX_STOPPING = "stopping"
#: The sandbox exists but does not run (a stopped container, a paused VM, a kept
#: volume with no pod); its storage is kept.
SANDBOX_STOPPED = "stopped"
#: The sandbox cannot run as it is; ``detail`` says why.
SANDBOX_FAILED = "failed"
SANDBOX_STATES = (
    SANDBOX_MISSING,
    SANDBOX_PROVISIONING,
    SANDBOX_STARTING,
    SANDBOX_RUNNING,
    SANDBOX_STOPPING,
    SANDBOX_STOPPED,
    SANDBOX_FAILED,
)
#: The states in which the sandbox is up or on its way up.
SANDBOX_UP = (SANDBOX_PROVISIONING, SANDBOX_STARTING, SANDBOX_RUNNING)
#: The states in which nothing of the sandbox runs.
SANDBOX_DOWN = (SANDBOX_MISSING, SANDBOX_STOPPED)

#: The longest ``detail`` kept: it is shown to the Crew's owner as is.
DETAIL_MAX_CHARS = 300

_NAME_RE = re.compile(r"kc-[a-z2-7]{20}")

#: The identity half of a launch's secrets, resolved at delivery.
IdentityResolver = Callable[[], Awaitable[Mapping[str, str]]]


class SandboxError(Exception):
    """A backend call that failed; the message is safe to show and never holds a secret."""


def short_detail(text: object) -> str:
    """``text`` as one printable line of at most :data:`DETAIL_MAX_CHARS` characters."""
    flat = " ".join(str(text).split())
    flat = "".join(c for c in flat if c.isprintable())
    if len(flat) > DETAIL_MAX_CHARS:
        flat = flat[: DETAIL_MAX_CHARS - 1] + "…"
    return flat


@dataclass(frozen=True)
class SandboxReport:
    """What a backend saw or did: one of :data:`SANDBOX_STATES` and why."""

    state: str
    detail: str = ""
    #: What the backend needs to find the sandbox again, stored on the Crew
    #: (``Crew.sandbox``). Never a secret. ``None`` leaves the stored one as is.
    sandbox_ref: Optional[dict[str, Any]] = None

    def __post_init__(self) -> None:
        if self.state not in SANDBOX_STATES:
            raise ValueError(f"not a sandbox state: {self.state}")
        object.__setattr__(self, "detail", short_detail(self.detail))


def sandbox_name(crew_id: str) -> str:
    """The name of every resource of ``crew_id``'s sandbox: ``kc-`` plus the id's tail.

    Deterministic, so a backend finds its own resources again after a restart
    without a lookup by anything else, and a valid DNS-1123 label, container
    name and E2B metadata value alike.
    """
    if not CREW_ID_RE.fullmatch(crew_id):
        raise SandboxError("not a Crew id")
    return checked_name("kc-" + crew_id[2:])


def checked_name(name: str) -> str:
    """``name`` if it is one :func:`sandbox_name` mints; else :class:`SandboxError`."""
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
        raise SandboxError("refusing to act on a sandbox name this server did not mint")
    return name


def stop_grace_seconds(drain_seconds: int) -> int:
    """How long a sandbox's stop waits before it kills: the drain, then the shutdown."""
    return max(0, int(drain_seconds)) + STOP_MARGIN_SECONDS


def launch_stop_grace(env: Mapping[str, str]) -> int:
    """:func:`stop_grace_seconds` for the drain bound a launch environment carries."""
    return stop_grace_seconds(configured_seconds(env))


def is_secret_reference(value: str) -> bool:
    """Whether ``value`` is an ``env:``, ``file:`` or ``vault:`` reference (the config's grammar)."""
    return bool(_SECRET_REF_RE.fullmatch(value))


def run_as_marker(crew: Crew) -> str:
    """:data:`ENV_RUN_AS` for ``crew``: the owner's member id, or the service account."""
    if crew.run_as == RUN_AS_OWNER:
        return f"{RUN_AS_OWNER}:{crew.owner_id}"
    return crew.run_as


def launch_env(
    config: ServerConfig,
    crew: Crew,
    crew_key: str,
    profile: SandboxProfile,
    *,
    data_home: str = CONTAINER_DATA_HOME,
    resolve: Callable[[str], str] = resolve_secret,
) -> dict[str, str]:
    """The whole launch environment of spec section 4 plus the profile's ``env``.

    ``crew_key`` empty leaves the key out, and a profile value that is a secret
    reference is then left out too: that is the public part a runner's work
    queue may hold (:func:`public_launch_env`). With the key, every reference
    is resolved through ``resolve`` (:func:`~kiro_crew.private_crews.config.resolve_secret`).
    The contract's own variables are set last, so a profile can never override
    them (the config reader refuses such a profile anyway).
    """
    env: dict[str, str] = {}
    for key, value in profile.env.items():
        if is_secret_reference(value):
            if crew_key:
                env[key] = resolve(value)
        else:
            env[key] = value
    host = urlsplit(config.public_url).hostname or ""
    env[ENV_URL] = config.public_url
    env[ENV_KIND] = crew.kind
    env[ENV_HOME] = data_home
    env[ENV_EMBED_ORIGINS] = " ".join(config.embedding.allowed_origins)
    env[ENV_RUN_AS] = run_as_marker(crew)
    env[ENV_OWNER] = crew.owner_id
    env[ENV_DRAIN_SECONDS] = str(config.drain_seconds)
    if host and not is_loopback_host(host):
        env[ENV_LEASE_HOSTS] = host
    if crew.kind == KIND_TEAM:
        env[ENV_SHARED_CREW_PREVIEW] = "1"
    if crew_key:
        env[ENV_KEY] = crew_key
    return env


def public_launch_env(
    config: ServerConfig, crew: Crew, profile: SandboxProfile, *, data_home: str
) -> dict[str, str]:
    """:func:`launch_env` without the key or any resolved secret: safe to store."""
    return launch_env(config, crew, "", profile, data_home=data_home)


def secret_launch_env(
    profile: SandboxProfile, crew_key: str, identity: Mapping[str, str]
) -> dict[str, str]:
    """The secret part alone: the crew key, every resolved profile reference and the identity.

    ``identity`` is what :func:`~kiro_crew.private_crews.run_as.identity_env`
    resolved for the Crew; it wins over a profile variable of the same name.
    """
    env = {k: resolve_secret(v) for k, v in profile.env.items() if is_secret_reference(v)}
    env.update(identity)
    env[ENV_KEY] = crew_key
    return env


class _Secrets:
    """The secret half of a launch, minted on first use; ``repr`` never shows it."""

    def __init__(
        self,
        mint: Callable[[], Awaitable[str]],
        profile: SandboxProfile,
        identity: IdentityResolver,
    ) -> None:
        self._mint = mint
        self._profile = profile
        self._identity = identity

    def __repr__(self) -> str:
        return "<launch secrets>"

    async def __call__(self) -> dict[str, str]:
        # The identity first: one that cannot be resolved leaves the key unrotated.
        identity = await self._identity()
        key = await self._mint()
        try:
            # A file: reference is a disk read: off the event loop.
            return await asyncio.to_thread(secret_launch_env, self._profile, key, identity)
        except ConfigError as exc:
            raise SandboxError(str(exc)) from None


@dataclass(frozen=True)
class LaunchSpec:
    """Everything one start of a Crew's sandbox needs.

    ``env`` is the public part of the launch environment, with ``KIROCREW_HOME``
    set for a container image (a backend whose sandbox has another home builds its
    own with :func:`public_launch_env`). :meth:`secrets` mints the crew key and
    resolves the profile's secret references and the Crew's identity; call it at
    the moment of delivery, once per launch.
    """

    crew_id: str
    kind: str
    image: str
    cpu: str
    memory: str
    disk: str
    env: Mapping[str, str] = field(repr=False)
    _secrets: Callable[[], Awaitable[dict[str, str]]] = field(repr=False)

    async def secrets(self) -> dict[str, str]:
        return await self._secrets()

    @classmethod
    def build(
        cls,
        config: ServerConfig,
        crew: Crew,
        profile: SandboxProfile,
        mint_key: Callable[[], Awaitable[str]],
        identity: IdentityResolver,
    ) -> "LaunchSpec":
        return cls(
            crew_id=crew.id,
            kind=crew.kind,
            image=profile.image,
            cpu=profile.cpu,
            memory=profile.memory,
            disk=profile.disk,
            env=public_launch_env(config, crew, profile, data_home=CONTAINER_DATA_HOME),
            _secrets=_Secrets(mint_key, profile, identity),
        )


@runtime_checkable
class SandboxBackend(Protocol):
    """One way of running Crews. Every method is idempotent; see the module docstring."""

    name: str

    async def ensure_running(
        self, crew: Crew, profile: SandboxProfile, launch: LaunchSpec
    ) -> SandboxReport:
        """Create or resume the Crew's sandbox unless it is up; what it did."""
        ...

    async def ensure_stopped(self, crew: Crew, profile: SandboxProfile) -> SandboxReport:
        """Stop the Crew's sandbox and keep its storage."""
        ...

    async def destroy(self, crew: Crew, profile: SandboxProfile) -> None:
        """Remove the Crew's sandbox and its storage. Nothing there is not an error."""
        ...

    async def status(self, crew: Crew, profile: SandboxProfile) -> SandboxReport:
        """What the backend sees of the Crew's sandbox now."""
        ...


@runtime_checkable
class KeepaliveBackend(Protocol):
    """A backend whose sandboxes end on their own unless told the Crew is in use."""

    async def keepalive(self, crew: Crew, profile: SandboxProfile) -> None: ...


@runtime_checkable
class BatchStatusBackend(Protocol):
    """A backend that reads many Crews' sandboxes in a few calls.

    The reconciler asks once per profile per pass instead of once per Crew, so
    a pass over thousands of Crews costs a few list calls to the backend's API,
    not one call each. A Crew the answer leaves out is asked alone with
    :meth:`SandboxBackend.status`, so an answer only ever saves calls.
    """

    async def statuses(
        self, crews: Sequence[Crew], profile: SandboxProfile
    ) -> dict[str, SandboxReport]: ...
