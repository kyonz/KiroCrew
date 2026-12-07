"""The ``run_as`` section of the server's config: whose Kiro identity a Crew runs on.

A Crew runs either on its **owner** (the owner's own Kiro API key, stored sealed
on the server, or, without one, the sign-in the owner completes inside the
Crew) or on a **service account**: an identity the organization owns, whose
environment (``KIRO_API_KEY`` and any other credential the Crew's harness reads)
is a set of secret references resolved only at launch::

    "run_as": {
      "owner": {"kinds": ["personal", "team"]},
      "defaults": {"personal": "owner", "team": "service:eng-bot"},
      "service_accounts": [
        {"id": "eng-bot", "name": "Engineering bot", "description": "...",
         "env": {"KIRO_API_KEY": "vault:run_as.service_accounts.eng-bot.env.KIRO_API_KEY"},
         "kinds": ["team"], "groups": ["engineering"]}
      ]
    }

Every key is optional; with none, every Crew runs on its owner, as before the
section existed. The reader refuses a value that is not a secret reference, a
variable the launch contract owns, and a default its kind may not use, so a
default always works for whoever creates a Crew: a default service account
therefore cannot be limited to groups.

A ``groups`` entry is ``<provider>:<group>``, the group as that identity provider
sends it, because two providers can each send a group with the same name. With
exactly one provider configured a bare name is read as that provider's group.
"""

from __future__ import annotations

from typing import Any, Mapping

from kiro_crew.private_crews.config import (
    _ENV_NAME_RE,
    _ID_RE,
    _SECRET_REF_RE,
    CREW_KINDS,
    GROUP_KEY_SEP,
    RESERVED_ENV_PREFIXES,
    RUN_AS_OWNER,
    RUN_AS_SERVICE_PREFIX,
    ConfigError,
    RunAsConfig,
    ServiceAccount,
    _known,
    _obj,
    _strings,
    _text,
    _vault_ref,
    group_key,
)

MAX_SERVICE_ACCOUNTS = 50
MAX_SERVICE_ENV = 32


def _kinds(data: Mapping[str, Any], name: str) -> tuple[str, ...]:
    if "kinds" not in data:
        return CREW_KINDS
    kinds = _strings(data, "kinds", name, lower=True)
    unknown = sorted(set(kinds) - set(CREW_KINDS))
    if unknown:
        raise ConfigError(f"{name}.kinds must name only {' and '.join(CREW_KINDS)}")
    return tuple(k for k in CREW_KINDS if k in kinds)


def _service_env(raw: object, name: str) -> dict[str, str]:
    data = _obj(raw, name)
    if not data:
        raise ConfigError(f"{name} needs at least one variable, such as KIRO_API_KEY")
    if len(data) > MAX_SERVICE_ENV:
        raise ConfigError(f"{name} holds at most {MAX_SERVICE_ENV} variables")
    out: dict[str, str] = {}
    for key, value in data.items():
        if not _ENV_NAME_RE.fullmatch(key):
            raise ConfigError(f"{name} has an invalid variable name")
        if key.startswith(RESERVED_ENV_PREFIXES):
            raise ConfigError(f"{name}.{key} is set by the server and cannot be overridden")
        if not isinstance(value, str) or not _SECRET_REF_RE.fullmatch(value.strip()):
            raise ConfigError(
                f"{name}.{key} must be an env:NAME, file:/path or vault:name reference,"
                " never the secret"
            )
        out[key] = _vault_ref(value.strip(), f"{name}.{key}")
    return out


def _group(entry: str, where: str, provider_ids: tuple[str, ...]) -> str:
    provider, sep, _ = entry.partition(GROUP_KEY_SEP)
    if sep and provider in provider_ids:
        return entry
    if len(provider_ids) == 1:
        return group_key(provider_ids[0], entry)
    raise ConfigError(
        f"{where} entry {entry!r} must name its identity provider as <provider>:<group>"
    )


def _service_account(raw: object, index: int, provider_ids: tuple[str, ...]) -> ServiceAccount:
    name = f"run_as.service_accounts[{index}]"
    data = _obj(raw, name)
    _known(data, name, ("id", "name", "description", "env", "kinds", "groups"))
    account_id = _text(data, "id", name)
    if not _ID_RE.fullmatch(account_id):
        raise ConfigError(f"{name}.id must be lower-case letters, digits, - or _")
    kinds = _kinds(data, name)
    if not kinds:
        raise ConfigError(f"{name}.kinds must name at least one kind of Crew")
    return ServiceAccount(
        id=account_id,
        name=_text(data, "name", name, default=account_id, limit=64) or account_id,
        description=_text(data, "description", name, limit=200),
        env=_service_env(data.get("env"), f"{name}.env"),
        kinds=kinds,
        groups=tuple(
            _group(g, f"{name}.groups", provider_ids) for g in _strings(data, "groups", name)
        ),
    )


def _default(
    value: str, kind: str, owner_kinds: tuple[str, ...], accounts: Mapping[str, ServiceAccount]
) -> str:
    where = f"run_as.defaults.{kind}"
    if value == RUN_AS_OWNER:
        if kind not in owner_kinds:
            raise ConfigError(f"{where} is owner, but {kind} Crews may not run on their owner")
        return value
    if not value.startswith(RUN_AS_SERVICE_PREFIX):
        raise ConfigError(f"{where} must be owner or service:<id>")
    account = accounts.get(value[len(RUN_AS_SERVICE_PREFIX) :])
    if account is None:
        raise ConfigError(f"{where} names no service account")
    if kind not in account.kinds:
        raise ConfigError(f"{where} names {account.id}, which {kind} Crews may not use")
    if account.groups:
        raise ConfigError(
            f"{where} names {account.id}, which is limited to groups; a default is for everyone"
        )
    return value


def run_as_config(raw: object, provider_ids: tuple[str, ...] = ()) -> RunAsConfig:
    """Validate the ``run_as`` section; :class:`ConfigError` names the field.

    ``provider_ids`` are the configured identity providers a ``groups`` entry names.
    """
    data = _obj(raw, "run_as")
    _known(data, "run_as", ("owner", "defaults", "service_accounts"))
    owner = _obj(data.get("owner"), "run_as.owner")
    _known(owner, "run_as.owner", ("kinds",))
    owner_kinds = _kinds(owner, "run_as.owner")
    accounts_raw = data.get("service_accounts", [])
    if not isinstance(accounts_raw, list) or len(accounts_raw) > MAX_SERVICE_ACCOUNTS:
        raise ConfigError(
            f"run_as.service_accounts must be a list of at most {MAX_SERVICE_ACCOUNTS}"
        )
    accounts = tuple(_service_account(a, i, provider_ids) for i, a in enumerate(accounts_raw))
    by_id = {a.id: a for a in accounts}
    if len(by_id) != len(accounts):
        raise ConfigError("run_as.service_accounts ids must be unique")
    defaults_raw = _obj(data.get("defaults"), "run_as.defaults")
    _known(defaults_raw, "run_as.defaults", CREW_KINDS)
    defaults: dict[str, str] = {}
    for kind in CREW_KINDS:
        if kind in defaults_raw:
            value = _text(defaults_raw, kind, "run_as.defaults", limit=80)
        elif kind in owner_kinds:
            value = RUN_AS_OWNER
        else:
            raise ConfigError(
                f"run_as.defaults.{kind} is required: {kind} Crews may not run on their owner"
            )
        defaults[kind] = _default(value, kind, owner_kinds, by_id)
    return RunAsConfig(owner_kinds=owner_kinds, defaults=defaults, service_accounts=accounts)
