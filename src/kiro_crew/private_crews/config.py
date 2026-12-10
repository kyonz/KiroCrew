"""The Private Shared Crews server's own config: ``<server home>/server.json``.

The server is not a Crew and never reads a Crew's ``config.json``. Its file is
JSON, validated whole at start: :func:`load_config` raises
:class:`ConfigError` naming the field, so a server never starts on a setting it
would misread. Secrets are never inline. A value that is a credential (an OIDC
client secret, an E2B API key, a profile's secret ``env`` value) is a reference,
``env:NAME`` or ``file:/absolute/path``, resolved by :func:`resolve_secret` when it
is used, so the file can be committed, templated or mounted from a ConfigMap.

The running server's settings are this file merged with what admins saved in
the portal (:mod:`~kiro_crew.private_crews.settings`), read by the same
:func:`parse_config`. A secret typed into the portal is sealed in the database
and named ``vault:<name>``; :func:`parse_config` given a :class:`Vault` turns
such a value into a :class:`VaultRef`, a string that carries the vault it opens
from, so :func:`resolve_secret` opens it wherever the reference travels.
"""

from __future__ import annotations

import contextvars
import copy
import ipaddress
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional, Protocol, Union
from urllib.parse import urlsplit

from kiro_crew.agent_sdk.host_auth_remote import server_credential_env_names
from kiro_crew.config.sections_white_label import (
    WhiteLabelFieldError,
    validate_white_label_patch,
)
from kiro_crew.embedding.origins import OriginError, normalize_origin_list
from kiro_crew.relay_client.protocol import is_loopback_host

CONFIG_VERSION = 1
CONFIG_FILE = "server.json"
DEFAULT_HOME = Path("~/.kiro/private-crews")
HOME_ENV = "KIROCREW_PRIVATE_CREWS_HOME"

DEFAULT_PORT = 8443
DEFAULT_REGION = "private"
DEFAULT_SESSION_HOURS = 12
MAX_SESSION_HOURS = 24 * 7
DEFAULT_CREWS_PER_MEMBER = 5
MAX_CREWS_PER_MEMBER = 500
DEFAULT_IDLE_STOP_MINUTES = 120
#: How long a Crew asked to stop or restart may let its running turns and agent
#: jobs finish first (``sandboxes.drain_seconds``; 0 stops at once).
DEFAULT_DRAIN_SECONDS = 600
MAX_DRAIN_SECONDS = 86400
#: How long the relay holds a restarting Crew's viewer requests for the new
#: sandbox to connect (``sandboxes.restart_hold_seconds``; 0 holds none).
DEFAULT_RESTART_HOLD_SECONDS = 180
MAX_RESTART_HOLD_SECONDS = 900
MAX_PROFILES = 50
MAX_PROVIDERS = 10
BACKENDS = ("runner", "kubernetes", "e2b")
RUNNER_ISOLATION = ("container", "process")
DEFAULT_PRODUCT_NAME = "Kiro Crew"
LOOPBACK_CREW_DOMAIN = "crews.localhost"

_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
_REGION_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_HOST_RE = re.compile(r"(?=.{1,189}\Z)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", re.ASCII)
_ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
_COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}")
_SECRET_REF_RE = re.compile(
    r"(env:[A-Za-z_][A-Za-z0-9_]{0,127}|file:/.{1,1023}|vault:[A-Za-z0-9_.:-]{1,200})"
)
VAULT_PREFIX = "vault:"
#: Environment names a profile may not set: the launch contract owns them.
RESERVED_ENV_PREFIXES = ("KIROCREW_PRIVATE_CREWS_", "KIROCREW_RELAY_", "KIROCREW_HOME")
#: The identity a Crew runs on: every model credential a harness declares a host
#: may deliver (``AgentAuthDeclaration.server_credential_env``: ``KIRO_API_KEY``,
#: ``ANTHROPIC_API_KEY``). It comes from the Crew's ``run_as`` choice (its owner's
#: own Kiro key, or a service account's environment), never from a profile, which
#: every Crew on it would share whoever it belongs to, an owner-run team Crew
#: included.
IDENTITY_ENV_NAMES: tuple[str, ...] = server_credential_env_names()
#: Joins a provider id and a group name into the key a group share and a service
#: account's ``groups`` name: two identity providers can each send a group with
#: the same name. :data:`_ID_RE` keeps it out of a provider id, so the first splits.
GROUP_KEY_SEP = ":"


#: The provider ids the server's own sign-ins use. A member id is derived from
#: ``(provider, issuer, subject)``, so a configured provider holding one of these
#: could mint the member id of a local account or a developer sign-in.
LOCAL_PROVIDER_ID = "local"
DEV_PROVIDER_ID = "dev"
RESERVED_PROVIDER_IDS = (LOCAL_PROVIDER_ID, DEV_PROVIDER_ID)


def provider_id_of(data: Mapping[str, Any], name: str) -> str:
    """The ``id`` of the provider ``data`` describes, refused when malformed or reserved."""
    provider_id = _text(data, "id", name)
    if not _ID_RE.fullmatch(provider_id):
        raise ConfigError(f"{name}.id must be lower-case letters, digits, - or _")
    if provider_id in RESERVED_PROVIDER_IDS:
        raise ConfigError(f"{name}.id {provider_id!r} is reserved for the server's own sign-ins")
    return provider_id


def group_key(provider: str, group: str) -> str:
    """The key of ``group`` as ``provider`` sends it."""
    return f"{provider}{GROUP_KEY_SEP}{group}"


RUN_AS_OWNER = "owner"
RUN_AS_SERVICE_PREFIX = "service:"


class ConfigError(ValueError):
    """A setting the server must not run with; the message names the field."""


class Vault(Protocol):
    """The server's sealed secrets, by name (:class:`~.settings.StoreVault`)."""

    def has(self, name: str) -> bool: ...

    def open(self, name: str) -> str:
        """The plain secret; raises :class:`ConfigError` when it is missing or does not open."""
        ...


class VaultRef(str):
    """A ``vault:<name>`` reference that knows the vault it opens from.

    It is the reference text everywhere a string is read (equality, JSON, the
    reference grammar), so the parts that hand references to
    :func:`resolve_secret` carry it without knowing about vaults.
    """

    _vault: Optional[Vault]

    def __new__(cls, text: str, vault: Optional[Vault] = None) -> "VaultRef":
        ref = super().__new__(cls, text)
        ref._vault = vault
        return ref

    def __str__(self) -> str:
        return self

    def __copy__(self) -> "VaultRef":
        return self

    def __deepcopy__(self, memo: dict[int, Any]) -> "VaultRef":
        return self

    @property
    def name(self) -> str:
        return self[len(VAULT_PREFIX) :]


def resolve_secret(reference: str) -> str:
    """The secret an ``env:NAME``, ``file:/path`` or ``vault:<name>`` reference names.

    Raises :class:`ConfigError` naming the reference (never the value) when it
    resolves to nothing. A ``vault:`` reference opens only as the
    :class:`VaultRef` the running server's config holds.
    """
    if reference.startswith(VAULT_PREFIX):
        vault = getattr(reference, "_vault", None)
        if vault is None:
            raise ConfigError(
                f"the secret {reference!r} is sealed in the server's database; only the"
                " running server opens it"
            )
        value = vault.open(reference[len(VAULT_PREFIX) :])
    elif reference.startswith("env:"):
        value = os.environ.get(reference[4:], "")
    elif reference.startswith("file:"):
        try:
            value = Path(reference[5:]).read_text(encoding="utf-8")
        except OSError as exc:
            raise ConfigError(f"the secret file {reference[5:]!r} is unreadable") from exc
    else:
        raise ConfigError("a secret must be an env: or file: reference")
    value = value.strip()
    if not value:
        raise ConfigError(f"the secret {reference!r} is empty")
    return value


@dataclass(frozen=True)
class OidcProvider:
    id: str
    name: str
    issuer: str
    client_id: str
    client_secret: str = field(default="", repr=False)
    scopes: tuple[str, ...] = ("openid", "email", "profile")
    allowed_domains: tuple[str, ...] = ()
    allowed_groups: tuple[str, ...] = ()
    admin_groups: tuple[str, ...] = ()
    groups_claim: str = "groups"
    type: str = "oidc"


DEFAULT_SAML_CLOCK_SKEW_SECONDS = 120
MAX_SAML_CLOCK_SKEW_SECONDS = 600


@dataclass(frozen=True)
class SamlProvider:
    """A SAML 2.0 identity provider (read by :mod:`~kiro_crew.private_crews.config_saml`).

    With ``metadata_url`` the IdP's entity id, single sign-on URL and signing
    certificates come from that document at run time; otherwise the reader filled
    them from ``metadata_file`` or the inline fields. ``sp_entity_id`` empty means
    ``<public_url>/auth/saml/<id>/metadata``.
    """

    id: str
    name: str
    metadata_url: str = ""
    idp_entity_id: str = ""
    sso_url: str = ""
    #: PEM certificates the IdP signs with; more than one during a key rollover.
    idp_certificates: tuple[str, ...] = field(default=(), repr=False)
    sp_entity_id: str = ""
    email_attribute: str = ""
    name_attribute: str = ""
    groups_attribute: str = ""
    allowed_domains: tuple[str, ...] = ()
    allowed_groups: tuple[str, ...] = ()
    admin_groups: tuple[str, ...] = ()
    want_assertions_signed: bool = True
    clock_skew_seconds: int = DEFAULT_SAML_CLOCK_SKEW_SECONDS
    type: str = "saml"


#: One configured identity provider, of either protocol.
Provider = Union[OidcProvider, SamlProvider]
PROVIDER_TYPES = ("oidc", "saml")


@dataclass(frozen=True)
class AuthConfig:
    providers: tuple[Provider, ...] = ()
    admins: tuple[str, ...] = ()
    session_hours: int = DEFAULT_SESSION_HOURS
    #: A sign-in form that admits any name, for a server on loopback only.
    dev_login: bool = False
    #: Username and password sign-in for the accounts admins create on this server.
    local_login: bool = True


@dataclass(frozen=True)
class SandboxProfile:
    id: str
    name: str
    backend: str
    image: str = ""
    cpu: str = ""
    memory: str = ""
    disk: str = ""
    #: Extra environment for the Crew. A value is literal text or a secret reference.
    env: Mapping[str, str] = field(default_factory=dict)
    idle_stop_minutes: int = DEFAULT_IDLE_STOP_MINUTES
    #: The backend's own settings (``runner``, ``kubernetes`` or ``e2b`` section).
    settings: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ServiceAccount:
    """A Kiro identity the organization owns, that Crews may run on instead of their owner's.

    ``env`` maps variable names to secret references only; ``groups``, when set,
    limits the members who may choose it (admins always may).
    """

    id: str
    name: str
    description: str = ""
    env: Mapping[str, str] = field(default_factory=dict, repr=False)
    groups: tuple[str, ...] = ()


@dataclass(frozen=True)
class RunAsConfig:
    """Whose Kiro identity a Crew runs on (read by :mod:`.config_run_as`).

    A Crew's ``run_as`` is ``owner`` (its owner's own key or sign-in) or
    ``service:<id>`` (one of :attr:`service_accounts`). ``owner_allowed`` says
    whether a Crew may run on its owner at all; ``default`` is the choice a new
    Crew takes when its creator names none.
    """

    owner_allowed: bool = True
    default: str = RUN_AS_OWNER
    service_accounts: tuple[ServiceAccount, ...] = ()

    def service(self, service_id: str) -> Optional[ServiceAccount]:
        return next((s for s in self.service_accounts if s.id == service_id), None)


@dataclass(frozen=True)
class Branding:
    """The organization's look, for the portal and for every Crew it hosts.

    Cosmetic only: every field is public through ``GET /api/v1/info``, and
    ``kirocrew private-crews join`` seeds each hosted Crew's
    ``dashboard.white_label`` from it (``accent_color`` becomes ``theme_color``;
    ``brand_accent`` says whether a Crew also paints it as its dashboard accent).
    ``hidden_surfaces`` hides navigation entries; it is not a security control.
    """

    product_name: str = DEFAULT_PRODUCT_NAME
    accent_color: str = ""
    logo_url: str = ""
    short_name: str = ""
    brand_accent: bool = True
    lock_theme: bool = False
    hidden_surfaces: tuple[str, ...] = ()
    support_url: str = ""
    show_powered_by: bool = True
    #: The portal's ghost mascot: the boot splash, the sign-in and setup panel,
    #: the empty states and the Crew cards' ghost faces. Off, the portal draws
    #: its plain marks instead. A portal look only; hosted Crews never read it.
    mascot: bool = True

    @property
    def logo_origin(self) -> str:
        """``https://host[:port]`` of an ``https`` logo, the one source the CSP adds.

        Rebuilt from the parsed host and port, never the raw netloc, so nothing
        else in ``logo_url`` reaches the Content-Security-Policy header.
        """
        if not self.logo_url.startswith("https://"):
            return ""
        parts = urlsplit(self.logo_url)
        port = f":{parts.port}" if parts.port else ""
        return f"https://{parts.hostname}{port}"


@dataclass(frozen=True)
class EmbeddingSettings:
    """The consoles that may frame the portal and open a Crew component in an iframe.

    Exact origins, the rule of ``kiro_crew.embedding.origins``. An access decision,
    not a look, so it is never part of the public ``/api/v1/info``.
    """

    allowed_origins: tuple[str, ...] = ()


@dataclass(frozen=True)
class ConnectSettings:
    """``connect`` (:mod:`.config_connect`): where a client sign-in may return to."""

    #: Exact ``https://`` addresses, beyond loopback and the pasted code, a code may go to.
    redirect_uris: tuple[str, ...] = ()


@dataclass(frozen=True)
class ClusterSettings:
    """``cluster`` (:mod:`.config_cluster`): replicas sharing one database.

    Empty (the default) is a single-node server on ``state.db``. Each value but
    the schema is an ``env:``/``file:`` reference, resolved at start.
    """

    database_url: str = ""
    database_schema: str = ""
    secret: str = ""
    replica_url: str = ""

    @property
    def enabled(self) -> bool:
        return bool(self.database_url)


@dataclass(frozen=True)
class ServerConfig:
    home: Path
    public_url: str
    crew_domain: str
    region: str = DEFAULT_REGION
    listen_host: str = "127.0.0.1"
    listen_port: int = DEFAULT_PORT
    tls_cert: str = ""
    tls_key: str = ""
    trusted_proxies: tuple[str, ...] = ()
    hosted_ui: bool = True
    branding: Branding = Branding()
    embedding: EmbeddingSettings = EmbeddingSettings()
    auth: AuthConfig = AuthConfig()
    profiles: tuple[SandboxProfile, ...] = ()
    default_profile: str = ""
    drain_seconds: int = DEFAULT_DRAIN_SECONDS
    restart_hold_seconds: int = DEFAULT_RESTART_HOLD_SECONDS
    crews_per_member: int = DEFAULT_CREWS_PER_MEMBER
    run_as: RunAsConfig = RunAsConfig()
    connect: ConnectSettings = ConnectSettings()
    cluster: ClusterSettings = ClusterSettings()
    #: The decoded document this config was read from, for merging saved settings.
    source: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @property
    def public_host(self) -> str:
        return urlsplit(self.public_url).hostname or ""

    @property
    def lease_url(self) -> str:
        return self.public_url + "/cps"

    @property
    def host_url(self) -> str:
        """The relay host dial URL a lease answer names (``wss`` for ``https``)."""
        parts = urlsplit(self.public_url)
        scheme = "wss" if parts.scheme == "https" else "ws"
        return f"{scheme}://{parts.netloc}/_relay/host"

    @property
    def is_loopback(self) -> bool:
        return is_loopback_host(self.public_host)

    def crew_url(self, endpoint_id: str) -> str:
        parts = urlsplit(self.public_url)
        port = f":{parts.port}" if parts.port not in (None, 443, 80) else ""
        return f"{parts.scheme}://{endpoint_id}.{self.crew_domain}{port}"

    def profile(self, profile_id: str) -> Optional[SandboxProfile]:
        return next((p for p in self.profiles if p.id == profile_id), None)

    def provider(self, provider_id: str) -> Optional[Provider]:
        return next((p for p in self.auth.providers if p.id == provider_id), None)


# -- readers ---------------------------------------------------------------------------


def _obj(raw: object, name: str) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{name} must be an object")
    return raw


def _known(data: Mapping[str, Any], name: str, keys: tuple[str, ...]) -> None:
    unknown = sorted(set(data) - set(keys))
    if unknown:
        raise ConfigError(f"{name} has unknown keys: {', '.join(unknown)}")


def _text(
    data: Mapping[str, Any], key: str, name: str, default: str = "", limit: int = 2048
) -> str:
    value = data.get(key, default)
    if not isinstance(value, str):
        raise ConfigError(f"{name}.{key} must be a string")
    value = value.strip()
    if len(value) > limit or any(ord(c) < 32 for c in value):
        raise ConfigError(f"{name}.{key} must be at most {limit} printable characters")
    return value


def _int(data: Mapping[str, Any], key: str, name: str, default: int, low: int, high: int) -> int:
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ConfigError(f"{name}.{key} must be a whole number from {low} to {high}")
    return value


def _bool(data: Mapping[str, Any], key: str, name: str, default: bool) -> bool:
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{name}.{key} must be true or false")
    return value


def _strings(
    data: Mapping[str, Any], key: str, name: str, *, lower: bool = False
) -> tuple[str, ...]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ConfigError(f"{name}.{key} must be a list of non-empty strings")
    out = tuple(v.strip().lower() if lower else v.strip() for v in value)
    if len(out) > 256:
        raise ConfigError(f"{name}.{key} holds at most 256 entries")
    return out


def _secret_ref(data: Mapping[str, Any], key: str, name: str, *, required: bool) -> str:
    value = _text(data, key, name)
    if not value:
        if required:
            raise ConfigError(f"{name}.{key} is required")
        return ""
    if not _SECRET_REF_RE.fullmatch(value):
        raise ConfigError(
            f"{name}.{key} must be an env:NAME, file:/path or vault:name reference,"
            " never the secret"
        )
    return _vault_ref(value, f"{name}.{key}")


#: The vault the :func:`parse_config` call in progress opens ``vault:`` names from.
_PARSE_VAULT: contextvars.ContextVar[Optional[Vault]] = contextvars.ContextVar(
    "private_crews_parse_vault", default=None
)


def _vault_ref(value: str, name: str) -> str:
    """``value``, as a :class:`VaultRef` bound to the parse's vault when it is one."""
    if not value.startswith(VAULT_PREFIX):
        return value
    vault = _PARSE_VAULT.get()
    if vault is None:
        return value
    if not vault.has(value[len(VAULT_PREFIX) :]):
        raise ConfigError(f"{name} names a stored secret that does not exist")
    return VaultRef(value, vault)


#: Characters a logo URL never needs and a header or attribute could split on.
_LOGO_FORBIDDEN_RE = re.compile(r"[\s;,'\"<>\\]")


def _logo_url(logo: str) -> str:
    """``branding.logo_url``: a path on this server, or an https URL on a DNS host.

    Its host becomes an ``img-src`` source in the Content-Security-Policy, so it
    must be a plain host name (``_HOST_RE``) with at most a numeric port: a ``;``
    or a space there would add a directive of the URL's choosing.
    """
    bad = ConfigError("branding.logo_url must be https://<host>/... or a path on this server")
    if not logo:
        return ""
    if _LOGO_FORBIDDEN_RE.search(logo) or logo.startswith("//"):
        raise bad
    if logo.startswith("/"):
        return logo
    if not logo.startswith("https://"):
        raise bad
    try:
        parts = urlsplit(logo)
        parts.port  # raises ValueError for a port that is not a number
    except ValueError as exc:
        raise bad from exc
    host = parts.hostname or ""
    if parts.username is not None or parts.password is not None:
        raise bad
    if not (_HOST_RE.fullmatch(host) or is_loopback_host(host)):
        raise bad
    if parts.netloc.lower() not in (host, f"{host}:{parts.port}"):
        raise bad
    return logo


def _https_url(value: str, name: str, *, allow_loopback_http: bool) -> str:
    try:
        parts = urlsplit(value)
        parts.port  # raises ValueError for a port that is not a number
    except ValueError as exc:
        raise ConfigError(f"{name} does not parse") from exc
    host = parts.hostname or ""
    if (
        not host
        or parts.username is not None
        or parts.query
        or parts.fragment
        or parts.path not in ("", "/")
    ):
        raise ConfigError(f"{name} must be an origin: a scheme, a host and an optional port")
    if parts.scheme == "https" or (
        parts.scheme == "http" and allow_loopback_http and is_loopback_host(host)
    ):
        return f"{parts.scheme}://{parts.netloc.lower()}"
    raise ConfigError(f"{name} must be https:// (http:// only on loopback)")


def _issuer(value: str, name: str) -> str:
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise ConfigError(f"{name} does not parse") from exc
    if parts.scheme != "https" or not parts.hostname or parts.query or parts.fragment:
        raise ConfigError(f"{name} must be an https:// issuer URL")
    return value.rstrip("/")


def _provider(raw: object, index: int) -> Provider:
    name = f"auth.providers[{index}]"
    data = _obj(raw, name)
    kind = _text(data, "type", name, default="oidc")
    if kind not in PROVIDER_TYPES:
        raise ConfigError(f"{name}.type must be one of {', '.join(PROVIDER_TYPES)}")
    if kind == "saml":
        from kiro_crew.private_crews.config_saml import saml_provider

        return saml_provider(data, name)
    _known(
        data,
        name,
        (
            "type",
            "id",
            "name",
            "issuer",
            "client_id",
            "client_secret",
            "scopes",
            "allowed_domains",
            "allowed_groups",
            "admin_groups",
            "groups_claim",
        ),
    )
    provider_id = provider_id_of(data, name)
    scopes = _strings(data, "scopes", name) or ("openid", "email", "profile")
    if "openid" not in scopes:
        raise ConfigError(f"{name}.scopes must include openid")
    client_id = _text(data, "client_id", name, limit=512)
    if not client_id:
        raise ConfigError(f"{name}.client_id is required")
    return OidcProvider(
        id=provider_id,
        name=_text(data, "name", name, default=provider_id, limit=64) or provider_id,
        issuer=_issuer(_text(data, "issuer", name), f"{name}.issuer"),
        client_id=client_id,
        client_secret=_secret_ref(data, "client_secret", name, required=False),
        scopes=scopes,
        allowed_domains=_strings(data, "allowed_domains", name, lower=True),
        allowed_groups=_strings(data, "allowed_groups", name),
        admin_groups=_strings(data, "admin_groups", name),
        groups_claim=_text(data, "groups_claim", name, default="groups", limit=128) or "groups",
    )


def _auth(raw: object, *, loopback: bool) -> AuthConfig:
    data = _obj(raw, "auth")
    _known(data, "auth", ("providers", "admins", "session_hours", "dev_login", "local_login"))
    providers_raw = data.get("providers", [])
    if not isinstance(providers_raw, list) or len(providers_raw) > MAX_PROVIDERS:
        raise ConfigError(f"auth.providers must be a list of at most {MAX_PROVIDERS}")
    providers = tuple(_provider(p, i) for i, p in enumerate(providers_raw))
    if len({p.id for p in providers}) != len(providers):
        raise ConfigError("auth.providers ids must be unique")
    dev_login = _bool(data, "dev_login", "auth", False)
    if dev_login and not loopback:
        raise ConfigError("auth.dev_login is only allowed when public_url is a loopback address")
    local_login = _bool(data, "local_login", "auth", True)
    if not providers and not dev_login and not local_login:
        raise ConfigError(
            "auth.providers must name at least one identity provider when local_login is off"
        )
    return AuthConfig(
        providers=providers,
        admins=_strings(data, "admins", "auth", lower=True),
        session_hours=_int(
            data, "session_hours", "auth", DEFAULT_SESSION_HOURS, 1, MAX_SESSION_HOURS
        ),
        dev_login=dev_login,
        local_login=local_login,
    )


def _env(raw: object, name: str) -> dict[str, str]:
    data = _obj(raw, name)
    out: dict[str, str] = {}
    for key, value in data.items():
        if not _ENV_NAME_RE.fullmatch(key):
            raise ConfigError(f"{name} has an invalid variable name")
        if key.startswith(RESERVED_ENV_PREFIXES):
            raise ConfigError(f"{name}.{key} is set by the server and cannot be overridden")
        if key in IDENTITY_ENV_NAMES:
            raise ConfigError(
                f"{name}.{key} is an agent harness credential, part of the identity a Crew"
                " runs on: set it on a service account under run_as.service_accounts"
            )
        if not isinstance(value, str) or len(value) > 4096 or "\x00" in value:
            raise ConfigError(f"{name}.{key} must be a string")
        out[key] = _vault_ref(value, f"{name}.{key}") if _SECRET_REF_RE.fullmatch(value) else value
    return out


_BACKEND_KEYS: dict[str, tuple[str, ...]] = {
    "runner": ("labels", "isolation"),
    "kubernetes": (
        "namespace",
        "api_url",
        "kubeconfig",
        "context",
        "storage_class",
        "service_account",
        "node_selector",
        "image_pull_secret",
        "max_run_seconds",
    ),
    "e2b": ("api_url", "api_key", "template", "timeout_seconds", "domain"),
}


def _backend_settings(backend: str, raw: object, name: str) -> dict[str, Any]:
    data = dict(_obj(raw, f"{name}.{backend}"))
    _known(data, f"{name}.{backend}", _BACKEND_KEYS[backend])
    section = f"{name}.{backend}"
    if backend == "runner":
        data["labels"] = _strings(data, "labels", section, lower=True)
        isolation = _text(data, "isolation", section, default="container")
        if isolation not in RUNNER_ISOLATION:
            raise ConfigError(f"{section}.isolation must be one of {', '.join(RUNNER_ISOLATION)}")
        data["isolation"] = isolation
    elif backend == "kubernetes":
        namespace = _text(data, "namespace", section, default="kirocrew", limit=63)
        if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", namespace):
            raise ConfigError(f"{section}.namespace must be a Kubernetes namespace name")
        data["namespace"] = namespace
        api_url = _text(data, "api_url", section)
        data["api_url"] = (
            _https_url(api_url, f"{section}.api_url", allow_loopback_http=True) if api_url else ""
        )
        selector = _obj(data.get("node_selector"), f"{section}.node_selector")
        if not all(isinstance(v, str) for v in selector.values()):
            raise ConfigError(f"{section}.node_selector values must be strings")
        data["node_selector"] = dict(selector)
        for key in (
            "kubeconfig",
            "context",
            "storage_class",
            "service_account",
            "image_pull_secret",
        ):
            data[key] = _text(data, key, section, limit=1024)
        data["max_run_seconds"] = _int(data, "max_run_seconds", section, 0, 0, 2592000)
    else:
        data["api_url"] = _https_url(
            _text(data, "api_url", section, default="https://api.e2b.dev"),
            f"{section}.api_url",
            allow_loopback_http=True,
        )
        data["api_key"] = _secret_ref(data, "api_key", section, required=True)
        template = _text(data, "template", section, limit=256)
        if not template:
            raise ConfigError(f"{section}.template is required")
        data["template"] = template
        data["timeout_seconds"] = _int(data, "timeout_seconds", section, 3600, 300, 86400)
        data["domain"] = _text(data, "domain", section, default="e2b.app", limit=253)
    return data


def _profile(raw: object, index: int) -> SandboxProfile:
    name = f"sandboxes.profiles[{index}]"
    data = _obj(raw, name)
    _known(
        data,
        name,
        ("id", "name", "backend", "image", "cpu", "memory", "disk", "env", "idle_stop_minutes")
        + BACKENDS,
    )
    profile_id = _text(data, "id", name)
    if not _ID_RE.fullmatch(profile_id):
        raise ConfigError(f"{name}.id must be lower-case letters, digits, - or _")
    backend = _text(data, "backend", name)
    if backend not in BACKENDS:
        raise ConfigError(f"{name}.backend must be one of {', '.join(BACKENDS)}")
    for other in BACKENDS:
        if other != backend and other in data:
            raise ConfigError(f"{name}.{other} does not apply to a {backend} profile")
    image = _text(data, "image", name, limit=512)
    settings = _backend_settings(backend, data.get(backend), name)
    # A process-isolation runner runs `kirocrew private-crews join` itself, so it
    # has no image to pull; every other backend except E2B starts one.
    imageless = backend == "e2b" or (backend == "runner" and settings.get("isolation") == "process")
    if not imageless and not image:
        raise ConfigError(f"{name}.image is required")
    return SandboxProfile(
        id=profile_id,
        name=_text(data, "name", name, default=profile_id, limit=64) or profile_id,
        backend=backend,
        image=image,
        cpu=_text(data, "cpu", name, limit=32),
        memory=_text(data, "memory", name, limit=32),
        disk=_text(data, "disk", name, limit=32),
        env=_env(data.get("env"), f"{name}.env"),
        idle_stop_minutes=_int(
            data, "idle_stop_minutes", name, DEFAULT_IDLE_STOP_MINUTES, 0, 10080
        ),
        settings=settings,
    )


#: ``branding`` keys that follow the Crew's own ``dashboard.white_label`` rule.
_WHITE_LABEL_BRANDING_KEYS = (
    "short_name",
    "brand_accent",
    "lock_theme",
    "hidden_surfaces",
    "support_url",
    "show_powered_by",
)


def _white_label_fields(data: Mapping[str, Any]) -> dict[str, Any]:
    """The white-label ``branding`` keys, checked by the rule a Crew applies to them."""
    given = {key: data[key] for key in _WHITE_LABEL_BRANDING_KEYS if key in data}
    try:
        return validate_white_label_patch(given)
    except WhiteLabelFieldError as exc:
        raise ConfigError(f"branding.{exc.field}: {exc}") from None


def _branding(raw: object) -> Branding:
    data = _obj(raw, "branding")
    _known(
        data,
        "branding",
        ("product_name", "accent_color", "logo_url", "mascot") + _WHITE_LABEL_BRANDING_KEYS,
    )
    mascot = data.get("mascot", True)
    if not isinstance(mascot, bool):
        raise ConfigError("branding.mascot must be true or false")
    accent = _text(data, "accent_color", "branding", limit=7)
    if accent and not _COLOR_RE.fullmatch(accent):
        raise ConfigError("branding.accent_color must be a #rrggbb color")
    logo = _logo_url(_text(data, "logo_url", "branding", limit=2048))
    fields = _white_label_fields(data)
    return Branding(
        product_name=_text(data, "product_name", "branding", default=DEFAULT_PRODUCT_NAME, limit=64)
        or DEFAULT_PRODUCT_NAME,
        accent_color=accent,
        logo_url=logo,
        short_name=fields.get("short_name", ""),
        brand_accent=fields.get("brand_accent", True),
        lock_theme=fields.get("lock_theme", False),
        hidden_surfaces=tuple(fields.get("hidden_surfaces", ())),
        support_url=fields.get("support_url", ""),
        show_powered_by=fields.get("show_powered_by", True),
        mascot=mascot,
    )


def _embedding(raw: object) -> EmbeddingSettings:
    data = _obj(raw, "embedding")
    _known(data, "embedding", ("allowed_origins",))
    try:
        origins = normalize_origin_list(data.get("allowed_origins", []))
    except OriginError as exc:
        raise ConfigError(f"embedding.allowed_origins: {exc}") from None
    return EmbeddingSettings(allowed_origins=tuple(origins))


def _trusted_proxies(data: Mapping[str, Any]) -> tuple[str, ...]:
    entries = _strings(data, "trusted_proxies", "config")
    for entry in entries:
        try:
            ipaddress.ip_network(entry, strict=False)
        except ValueError as exc:
            raise ConfigError("trusted_proxies entries must be IP addresses or networks") from exc
    return entries


_TOP_KEYS = (
    "version",
    "public_url",
    "crew_domain",
    "region",
    "listen",
    "tls",
    "trusted_proxies",
    "hosted_ui",
    "branding",
    "embedding",
    "auth",
    "sandboxes",
    "limits",
    "run_as",
    "connect",
    "cluster",
)


def parse_config(raw: object, home: Path, *, vault: Optional[Vault] = None) -> ServerConfig:
    """Validate a decoded ``server.json``. Raises :class:`ConfigError`.

    With ``vault``, every ``vault:<name>`` reference must name a stored secret
    and becomes a :class:`VaultRef` that opens from it.
    """
    token = _PARSE_VAULT.set(vault)
    try:
        return _parse(raw, home)
    finally:
        _PARSE_VAULT.reset(token)


def _parse(raw: object, home: Path) -> ServerConfig:
    data = _obj(raw, "config")
    _known(data, "config", _TOP_KEYS)
    if data.get("version", CONFIG_VERSION) != CONFIG_VERSION:
        raise ConfigError(f"version must be {CONFIG_VERSION}")
    public_url = _https_url(
        _text(data, "public_url", "config"), "public_url", allow_loopback_http=True
    )
    crew_domain = _text(data, "crew_domain", "config", limit=189).lower().rstrip(".")
    if not crew_domain:
        public_host = urlsplit(public_url).hostname or ""
        # A loopback server has no DNS name of its own; *.localhost resolves to
        # loopback in every browser.
        crew_domain = LOOPBACK_CREW_DOMAIN if is_loopback_host(public_host) else public_host
    if not _HOST_RE.fullmatch(crew_domain):
        raise ConfigError("crew_domain must be a DNS name such as crews.example.com")
    region = _text(data, "region", "config", default=DEFAULT_REGION, limit=64)
    if not _REGION_RE.fullmatch(region):
        raise ConfigError("region must be lower-case letters, digits or -")
    listen = _obj(data.get("listen"), "listen")
    _known(listen, "listen", ("host", "port"))
    tls = _obj(data.get("tls"), "tls")
    _known(tls, "tls", ("cert", "key"))
    tls_cert, tls_key = _text(tls, "cert", "tls"), _text(tls, "key", "tls")
    if bool(tls_cert) != bool(tls_key):
        raise ConfigError("tls.cert and tls.key are set together")
    sandboxes = _obj(data.get("sandboxes"), "sandboxes")
    _known(
        sandboxes,
        "sandboxes",
        ("profiles", "default_profile", "drain_seconds", "restart_hold_seconds"),
    )
    profiles_raw = sandboxes.get("profiles", [])
    if not isinstance(profiles_raw, list) or len(profiles_raw) > MAX_PROFILES:
        raise ConfigError(f"sandboxes.profiles must be a list of at most {MAX_PROFILES}")
    profiles = tuple(_profile(p, i) for i, p in enumerate(profiles_raw))
    if len({p.id for p in profiles}) != len(profiles):
        raise ConfigError("sandboxes.profiles ids must be unique")
    default_profile = _text(sandboxes, "default_profile", "sandboxes")
    if not default_profile and profiles:
        default_profile = profiles[0].id
    if default_profile and default_profile not in {p.id for p in profiles}:
        raise ConfigError("sandboxes.default_profile names no profile")
    limits = _obj(data.get("limits"), "limits")
    _known(limits, "limits", ("crews_per_member",))
    host = urlsplit(public_url).hostname or ""
    from kiro_crew.private_crews.config_run_as import run_as_config

    auth = _auth(data.get("auth"), loopback=is_loopback_host(host))
    run_as = run_as_config(data.get("run_as"), tuple(p.id for p in auth.providers))
    from kiro_crew.private_crews.config_connect import connect_settings

    connect = connect_settings(data.get("connect"))
    from kiro_crew.private_crews.config_cluster import cluster_settings

    cluster = cluster_settings(data.get("cluster"))
    return ServerConfig(
        home=home,
        public_url=public_url,
        crew_domain=crew_domain,
        region=region,
        listen_host=_text(listen, "host", "listen", default="127.0.0.1", limit=255),
        listen_port=_int(listen, "port", "listen", DEFAULT_PORT, 1, 65535),
        tls_cert=tls_cert,
        tls_key=tls_key,
        trusted_proxies=_trusted_proxies(data),
        hosted_ui=_bool(data, "hosted_ui", "config", True),
        branding=_branding(data.get("branding")),
        embedding=_embedding(data.get("embedding")),
        auth=auth,
        profiles=profiles,
        default_profile=default_profile,
        drain_seconds=_int(
            sandboxes, "drain_seconds", "sandboxes", DEFAULT_DRAIN_SECONDS, 0, MAX_DRAIN_SECONDS
        ),
        restart_hold_seconds=_int(
            sandboxes,
            "restart_hold_seconds",
            "sandboxes",
            DEFAULT_RESTART_HOLD_SECONDS,
            0,
            MAX_RESTART_HOLD_SECONDS,
        ),
        crews_per_member=_int(
            limits, "crews_per_member", "limits", DEFAULT_CREWS_PER_MEMBER, 1, MAX_CREWS_PER_MEMBER
        ),
        run_as=run_as,
        connect=connect,
        cluster=cluster,
        source=copy.deepcopy(data),
    )


def server_home(explicit: Optional[str] = None) -> Path:
    """The server's home: ``--home``, else ``$KIROCREW_PRIVATE_CREWS_HOME``, else the default."""
    chosen = explicit or os.environ.get(HOME_ENV) or str(DEFAULT_HOME)
    return Path(chosen).expanduser().resolve()


def load_config(home: Path) -> ServerConfig:
    path = home / CONFIG_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"no config at {path}: run kirocrew private-crews init first") from exc
    except OSError as exc:
        raise ConfigError(f"the config at {path} is unreadable") from exc
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise ConfigError(f"the config at {path} is not valid JSON") from exc
    return parse_config(raw, home)
