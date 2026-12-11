"""The runner catalog: pools of runners and the profiles that balance across them.

Stored at ``<data home>/runners/catalog.json`` (owner-only, atomic, lock-serialized),
not in ``config.json``: a runner profile may be authored by any person admitted to
a Shared Crew and belongs to them, while ``config.json`` holds the machine owner's
settings. Pools name saved Session Environment profiles by id and never hold a
credential.

Validation is strict on write (:func:`validate_catalog`, a refusal naming the
field) and lenient on read (:func:`load_catalog`, which drops only the invalid
entries), the same split ``config.session_environments`` uses.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from kiro_crew.atomic_write import atomic_write
from kiro_crew.owner_only_files import mkdirs_owner_only, owner_only_opener_for
from kiro_crew.platform_compat import file_lock

logger = logging.getLogger(__name__)

CATALOG_VERSION = 1
#: Most pools, profiles, runners per pool, rules per profile and members per pool.
MAX_POOLS = 32
MAX_PROFILES = 128
MAX_RUNNERS_PER_POOL = 32
MAX_RULES_PER_PROFILE = 8
MAX_MEMBERS_PER_POOL = 256
#: Bounds of one runner's capacity and weight, and a pool's per-person cap.
CAPACITY_MAX = 1024
WEIGHT_MAX = 100
#: Longest a start may wait for a free runner before it is refused.
WAIT_SECS_MAX = 1800
NAME_MAX_LEN = 128
DESCRIPTION_MAX_LEN = 512
PRINCIPAL_ID_MAX_LEN = 256

#: How a rule picks a runner inside its pool.
STRATEGY_FIRST_FREE = "first_free"
STRATEGY_LEAST_LOADED = "least_loaded"
STRATEGY_ROUND_ROBIN = "round_robin"
STRATEGY_WEIGHTED = "weighted"
STRATEGIES: tuple[str, ...] = (
    STRATEGY_FIRST_FREE,
    STRATEGY_LEAST_LOADED,
    STRATEGY_ROUND_ROBIN,
    STRATEGY_WEIGHTED,
)
#: What a start does when no rule of its profile finds a free runner.
WHEN_FULL_FAIL = "fail"
WHEN_FULL_WAIT = "wait"
WHEN_FULL_CHOICES: tuple[str, ...] = (WHEN_FULL_FAIL, WHEN_FULL_WAIT)
#: The one runner kind this release accepts: a saved Session Environment profile.
#: The field exists so a later kind (a peer crew, RFC section 9) needs no migration.
RUNNER_KIND_ENVIRONMENT = "environment"
RUNNER_KINDS: tuple[str, ...] = (RUNNER_KIND_ENVIRONMENT,)

_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_PRINCIPAL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,%d}" % (PRINCIPAL_ID_MAX_LEN - 1))

POOL_KEYS = frozenset({"id", "name", "description", "runners", "max_per_person", "members"})
RUNNER_KEYS = frozenset({"profile", "capacity", "weight", "kind"})
PROFILE_KEYS = frozenset({"id", "name", "description", "owner", "rules", "when_full", "wait_secs"})
RULE_KEYS = frozenset({"pool", "strategy", "spill_at"})


class RunnerCatalogError(ValueError):
    """A catalog value failed validation; the message names the field, never a value."""


@dataclass(frozen=True)
class Runner:
    """One runner: a Session Environment profile and how many sessions it holds."""

    profile: str
    capacity: int = 1
    weight: int = 1
    kind: str = RUNNER_KIND_ENVIRONMENT

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile,
            "capacity": self.capacity,
            "weight": self.weight,
            "kind": self.kind,
        }


@dataclass(frozen=True)
class RunnerPool:
    """Runners shared by everyone in ``members`` (everyone admitted when empty)."""

    id: str
    name: str
    runners: tuple[Runner, ...]
    description: str = ""
    #: Most sessions one person may hold in this pool at once; 0 is no cap.
    max_per_person: int = 0
    members: tuple[str, ...] = ()

    @property
    def capacity(self) -> int:
        return sum(r.capacity for r in self.runners)

    def admits(self, person: str) -> bool:
        """Whether ``person`` may place sessions here."""
        return not self.members or person in self.members

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "runners": [r.to_dict() for r in self.runners],
            "max_per_person": self.max_per_person,
            "members": list(self.members),
        }


@dataclass(frozen=True)
class PlacementRule:
    """Try ``pool`` with ``strategy`` while it is at most ``spill_at`` percent full."""

    pool: str
    strategy: str = STRATEGY_LEAST_LOADED
    #: Pool utilisation, in percent, at or above which this rule is skipped and
    #: the next one is tried; 100 uses the pool until it is full.
    spill_at: int = 100

    def to_dict(self) -> dict[str, Any]:
        return {"pool": self.pool, "strategy": self.strategy, "spill_at": self.spill_at}


@dataclass(frozen=True)
class RunnerProfile:
    """An ordered fallback list of rules, shared (``owner`` empty) or one person's."""

    id: str
    name: str
    rules: tuple[PlacementRule, ...]
    description: str = ""
    owner: str = ""
    when_full: str = WHEN_FULL_FAIL
    wait_secs: int = 0

    @property
    def shared(self) -> bool:
        return not self.owner

    def visible_to(self, person: str) -> bool:
        return self.shared or self.owner == person

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "owner": self.owner,
            "rules": [r.to_dict() for r in self.rules],
            "when_full": self.when_full,
            "wait_secs": self.wait_secs,
        }


@dataclass(frozen=True)
class RunnerCatalog:
    pools: tuple[RunnerPool, ...] = ()
    profiles: tuple[RunnerProfile, ...] = ()
    #: The runner profile new chats are placed with, or "" for none.
    default_profile: str = ""
    _pool_index: dict[str, RunnerPool] = field(default_factory=dict, compare=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_pool_index", {p.id: p for p in self.pools})

    def pool(self, pool_id: str) -> Optional[RunnerPool]:
        return self._pool_index.get(pool_id)

    def profile(self, profile_id: str) -> Optional[RunnerProfile]:
        return next((p for p in self.profiles if p.id == profile_id), None)

    def profiles_for(self, person: str) -> list[RunnerProfile]:
        """The profiles ``person`` may choose: shared ones and their own."""
        return [p for p in self.profiles if p.visible_to(person)]

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": CATALOG_VERSION,
            "pools": [p.to_dict() for p in self.pools],
            "profiles": [p.to_dict() for p in self.profiles],
            "default_profile": self.default_profile,
        }


# -- field validation ---------------------------------------------------------


def _exact(value: object, where: str, allowed: frozenset[str], required: Iterable[str]) -> dict:
    if not isinstance(value, dict):
        raise RunnerCatalogError(f"{where} must be an object")
    unknown = sorted(str(k) for k in value if k not in allowed)
    if unknown:
        raise RunnerCatalogError(f"{where} has unknown key(s): {unknown}")
    missing = [k for k in required if k not in value]
    if missing:
        raise RunnerCatalogError(f"{where} is missing key(s): {missing}")
    return value


def _id(value: object, where: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise RunnerCatalogError(
            f"{where} must start with an ASCII letter or digit and contain only letters, "
            "digits, '_' or '-' (at most 64 characters)"
        )
    return value


def _text(value: object, where: str, max_len: int, *, required: bool) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str):
        raise RunnerCatalogError(f"{where} must be a string")
    text = value.strip()
    if required and not text:
        raise RunnerCatalogError(f"{where} must not be empty")
    if len(text) > max_len:
        raise RunnerCatalogError(f"{where} must be at most {max_len} characters")
    if _CONTROL_RE.search(text):
        raise RunnerCatalogError(f"{where} must not contain control characters")
    return text


def _int(value: object, where: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise RunnerCatalogError(f"{where} must be a whole number from {low} to {high}")
    return value


def _principal(value: object, where: str) -> str:
    if not isinstance(value, str) or not _PRINCIPAL_RE.fullmatch(value):
        raise RunnerCatalogError(f"{where} must be a person id")
    return value


def validate_runner(value: object, where: str) -> Runner:
    raw = _exact(value, where, RUNNER_KEYS, ("profile",))
    kind = raw.get("kind", RUNNER_KIND_ENVIRONMENT)
    if kind not in RUNNER_KINDS:
        raise RunnerCatalogError(f"{where}.kind must be one of {list(RUNNER_KINDS)}")
    return Runner(
        profile=_id(raw["profile"], f"{where}.profile"),
        capacity=_int(raw.get("capacity", 1), f"{where}.capacity", 1, CAPACITY_MAX),
        weight=_int(raw.get("weight", 1), f"{where}.weight", 1, WEIGHT_MAX),
        kind=kind,
    )


def validate_pool(value: object, index: int = 0) -> RunnerPool:
    where = f"pools[{index}]"
    raw = _exact(value, where, POOL_KEYS, ("id", "name", "runners"))
    runners_raw = raw["runners"]
    if not isinstance(runners_raw, list) or not runners_raw:
        raise RunnerCatalogError(f"{where}.runners must be a non-empty list")
    if len(runners_raw) > MAX_RUNNERS_PER_POOL:
        raise RunnerCatalogError(f"{where}.runners must hold at most {MAX_RUNNERS_PER_POOL}")
    runners = tuple(validate_runner(r, f"{where}.runners[{i}]") for i, r in enumerate(runners_raw))
    seen: set[str] = set()
    for i, runner in enumerate(runners):
        if runner.profile in seen:
            raise RunnerCatalogError(f"{where}.runners[{i}].profile is listed twice")
        seen.add(runner.profile)
    members_raw = raw.get("members", [])
    if not isinstance(members_raw, list) or len(members_raw) > MAX_MEMBERS_PER_POOL:
        raise RunnerCatalogError(
            f"{where}.members must be a list of at most {MAX_MEMBERS_PER_POOL} person ids"
        )
    members = tuple(
        dict.fromkeys(_principal(m, f"{where}.members[{i}]") for i, m in enumerate(members_raw))
    )
    return RunnerPool(
        id=_id(raw["id"], f"{where}.id"),
        name=_text(raw["name"], f"{where}.name", NAME_MAX_LEN, required=True),
        description=_text(
            raw.get("description"), f"{where}.description", DESCRIPTION_MAX_LEN, required=False
        ),
        runners=runners,
        max_per_person=_int(
            raw.get("max_per_person", 0), f"{where}.max_per_person", 0, CAPACITY_MAX
        ),
        members=members,
    )


def validate_rule(value: object, where: str) -> PlacementRule:
    raw = _exact(value, where, RULE_KEYS, ("pool",))
    strategy = raw.get("strategy", STRATEGY_LEAST_LOADED)
    if strategy not in STRATEGIES:
        raise RunnerCatalogError(f"{where}.strategy must be one of {list(STRATEGIES)}")
    return PlacementRule(
        pool=_id(raw["pool"], f"{where}.pool"),
        strategy=strategy,
        spill_at=_int(raw.get("spill_at", 100), f"{where}.spill_at", 1, 100),
    )


def validate_profile(value: object, index: int = 0) -> RunnerProfile:
    where = f"profiles[{index}]"
    raw = _exact(value, where, PROFILE_KEYS, ("id", "name", "rules"))
    rules_raw = raw["rules"]
    if not isinstance(rules_raw, list) or not rules_raw:
        raise RunnerCatalogError(f"{where}.rules must be a non-empty list")
    if len(rules_raw) > MAX_RULES_PER_PROFILE:
        raise RunnerCatalogError(f"{where}.rules must hold at most {MAX_RULES_PER_PROFILE}")
    rules = tuple(validate_rule(r, f"{where}.rules[{i}]") for i, r in enumerate(rules_raw))
    when_full = raw.get("when_full", WHEN_FULL_FAIL)
    if when_full not in WHEN_FULL_CHOICES:
        raise RunnerCatalogError(f"{where}.when_full must be one of {list(WHEN_FULL_CHOICES)}")
    wait_secs = _int(raw.get("wait_secs", 0), f"{where}.wait_secs", 0, WAIT_SECS_MAX)
    if when_full == WHEN_FULL_WAIT and wait_secs == 0:
        raise RunnerCatalogError(f"{where}.wait_secs must be above 0 when when_full is 'wait'")
    owner = raw.get("owner", "")
    return RunnerProfile(
        id=_id(raw["id"], f"{where}.id"),
        name=_text(raw["name"], f"{where}.name", NAME_MAX_LEN, required=True),
        description=_text(
            raw.get("description"), f"{where}.description", DESCRIPTION_MAX_LEN, required=False
        ),
        owner="" if owner in ("", None) else _principal(owner, f"{where}.owner"),
        rules=rules,
        when_full=when_full,
        wait_secs=wait_secs if when_full == WHEN_FULL_WAIT else 0,
    )


def _unique(items: Iterable[Any], key: str) -> None:
    seen: set[str] = set()
    for index, item in enumerate(items):
        if item.id in seen:
            raise RunnerCatalogError(f"{key}[{index}].id is a duplicate")
        seen.add(item.id)


def check_references(catalog: RunnerCatalog, environment_ids: Optional[set[str]] = None) -> None:
    """Refuse a rule naming a missing pool, a default naming a missing or personal
    profile, and (given the saved environment ids) a runner naming an unsaved
    environment or a runner profile id an environment profile already uses."""
    pool_ids = {p.id for p in catalog.pools}
    for i, profile in enumerate(catalog.profiles):
        for j, rule in enumerate(profile.rules):
            if rule.pool not in pool_ids:
                raise RunnerCatalogError(f"profiles[{i}].rules[{j}].pool names no saved pool")
    if catalog.default_profile:
        default = catalog.profile(catalog.default_profile)
        if default is None:
            raise RunnerCatalogError("default_profile names no saved runner profile")
        if not default.shared:
            raise RunnerCatalogError("default_profile must name a shared runner profile")
    if environment_ids is None:
        return
    for i, pool in enumerate(catalog.pools):
        for j, runner in enumerate(pool.runners):
            if runner.profile not in environment_ids:
                raise RunnerCatalogError(
                    f"pools[{i}].runners[{j}].profile names no saved Session Environment"
                )


def _refuse_new_shadowing(
    before: RunnerCatalog, after: RunnerCatalog, environment_ids: set[str]
) -> None:
    """Refuse a NEW runner profile whose id a Session Environment profile uses:
    the chat picker offers both by bare id, so one id must name one thing."""
    existing = {p.id for p in before.profiles}
    for i, profile in enumerate(after.profiles):
        if profile.id in environment_ids and profile.id not in existing:
            raise RunnerCatalogError(
                f"profiles[{i}].id is already the id of a Session Environment profile"
            )


def validate_catalog(value: object, environment_ids: Optional[set[str]] = None) -> RunnerCatalog:
    """The normalized catalog, or :class:`RunnerCatalogError` naming the field."""
    raw = _exact(
        value, "catalog", frozenset({"version", "pools", "profiles", "default_profile"}), ()
    )
    if "version" in raw and raw["version"] != CATALOG_VERSION:
        raise RunnerCatalogError(f"catalog.version must be {CATALOG_VERSION}")
    pools_raw = raw.get("pools", [])
    profiles_raw = raw.get("profiles", [])
    if not isinstance(pools_raw, list) or len(pools_raw) > MAX_POOLS:
        raise RunnerCatalogError(f"pools must be a list of at most {MAX_POOLS}")
    if not isinstance(profiles_raw, list) or len(profiles_raw) > MAX_PROFILES:
        raise RunnerCatalogError(f"profiles must be a list of at most {MAX_PROFILES}")
    pools = tuple(validate_pool(p, i) for i, p in enumerate(pools_raw))
    profiles = tuple(validate_profile(p, i) for i, p in enumerate(profiles_raw))
    _unique(pools, "pools")
    _unique(profiles, "profiles")
    default = raw.get("default_profile", "") or ""
    if default:
        default = _id(default, "default_profile")
    catalog = RunnerCatalog(pools=pools, profiles=profiles, default_profile=default)
    check_references(catalog, environment_ids)
    return catalog


def _lenient(
    items: object, key: str, cap: int, validate: Callable[[object, int], Any]
) -> list[Any]:
    if not isinstance(items, list):
        if items is not None:
            logger.warning("runner catalog: %s must be a list; ignoring it", key)
        return []
    out: list[Any] = []
    seen: set[str] = set()
    for index, item in enumerate(items[:cap]):
        try:
            parsed = validate(item, index)
        except RunnerCatalogError as exc:
            logger.warning("runner catalog: %s; dropping it", exc)
            continue
        if parsed.id in seen:
            logger.warning("runner catalog: %s[%d].id is a duplicate; dropping it", key, index)
            continue
        seen.add(parsed.id)
        out.append(parsed)
    return out


def load_catalog(raw: object) -> RunnerCatalog:
    """Lenient read: every valid pool and profile; a rule to a missing pool is kept
    (the planner skips it and says so), a dangling default reads as none."""
    if not isinstance(raw, Mapping):
        return RunnerCatalog()
    pools = _lenient(raw.get("pools"), "pools", MAX_POOLS, validate_pool)
    profiles = _lenient(raw.get("profiles"), "profiles", MAX_PROFILES, validate_profile)
    catalog = RunnerCatalog(pools=tuple(pools), profiles=tuple(profiles))
    default = raw.get("default_profile")
    chosen = catalog.profile(default) if isinstance(default, str) and default else None
    if chosen is not None and chosen.shared:
        catalog = RunnerCatalog(
            pools=catalog.pools, profiles=catalog.profiles, default_profile=chosen.id
        )
    return catalog


# -- the store ----------------------------------------------------------------


def catalog_path(home: Path) -> Path:
    return home / "runners" / "catalog.json"


class RunnerCatalogStore:
    """Read and replace the catalog under one exclusive lock."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.lock_path = self.path.with_suffix(".lock")

    def read_raw(self) -> dict[str, Any]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        try:
            raw = json.loads(text)
        except json.JSONDecodeError:
            logger.warning("runner catalog is not valid JSON; reading it as empty")
            return {}
        return raw if isinstance(raw, dict) else {}

    def load(self) -> RunnerCatalog:
        return load_catalog(self.read_raw())

    def update(
        self,
        change: Callable[[RunnerCatalog], RunnerCatalog],
        environment_ids: Optional[set[str]] = None,
    ) -> RunnerCatalog:
        """Apply ``change`` to the stored catalog and write the result, checked
        strictly (references included) under the lock."""
        mkdirs_owner_only(self.path.parent)
        opener = owner_only_opener_for(self.lock_path)
        with open(self.lock_path, "a+b", opener=opener) as lock_fd:
            with file_lock(lock_fd.fileno(), exclusive=True, required=True):
                before = self.load()
                changed = change(before)
                allowed = environment_ids
                if allowed is not None:
                    # An environment removed from Settings after a pool named it
                    # must not block an unrelated save: only NEW references are
                    # held to the saved environments.
                    allowed = set(allowed) | {r.profile for p in before.pools for r in p.runners}
                # Round-trip through the strict validator: a change built from
                # dataclasses is held to exactly what a PUT body is held to.
                checked = validate_catalog(changed.to_dict(), allowed)
                if environment_ids is not None:
                    _refuse_new_shadowing(before, checked, set(environment_ids))
                atomic_write(
                    self.path,
                    json.dumps(checked.to_dict(), indent=2, sort_keys=True) + "\n",
                    fsync=True,
                    restrict_to_owner=True,
                )
                return checked
