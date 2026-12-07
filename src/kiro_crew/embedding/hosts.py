"""Host keys: the credential a console's backend mints embed tokens with.

A host is a console that embeds the dashboard (Looker/Stripe-style embedding): its
backend holds a key and calls ``POST /api/embed/tokens`` server-to-server with
``Authorization: Bearer kce_<id>_<secret>``, for one of the origins the host was
registered with. The key is shown once, when the owner adds the host; the store
keeps only its SHA-256 and a short display prefix, and compares in constant time.

The store, ``<data home>/embedding/hosts.json``, is a credential store: the
sandbox masks the whole ``embedding`` directory (``sandbox_leaves``) and the
agent file gate refuses it (``security.paths_lists``). Every read-modify-write
holds an advisory lock on a sidecar ``.lock`` file and publishes through
:func:`kiro_crew.atomic_write.atomic_write` owner-only. A store that exists but
cannot be read is never treated as empty: verification fails closed and writes
refuse, so one corrupt byte cannot silently drop or resurrect a key.

Synchronous file I/O throughout; the gateway calls it off the event loop.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Iterator

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write, read_bytes_with_retry
from kiro_crew.embedding.origins import OriginError, normalize_origin_list
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(__name__)

#: The data-home leaf the store lives in. Masked in every sandbox mode.
EMBEDDING_DIR_LEAF: Final = "embedding"
HOSTS_FILE: Final = "hosts.json"

#: Every host key starts with this, so a bearer is recognisable without parsing.
KEY_PREFIX: Final = "kce_"
MAX_HOSTS: Final = 64
MAX_NAME_CHARS: Final = 64
#: Record ``last_used_at`` at most this often per host, so a busy console's mints
#: do not rewrite the store on every page view.
LAST_USED_RESOLUTION_SECS: Final = 60

_ID_RE: Final = re.compile(r"[a-z0-9]{12}")
_KEY_RE: Final = re.compile(r"kce_([a-z0-9]{12})_([A-Za-z0-9_-]{32,128})")
_CONTROL_RE: Final = re.compile(r"[\x00-\x1f\x7f]")


class HostStoreError(Exception):
    """A host store operation that cannot complete. The message is safe to show."""


class HostStoreUnreadable(HostStoreError):
    """The store file exists but cannot be read or parsed; nothing was changed."""


class HostValidationError(HostStoreError):
    """A request value that cannot be stored; ``field`` names it."""

    def __init__(self, field_name: str, message: str) -> None:
        super().__init__(message)
        self.field = field_name


@dataclass(frozen=True)
class HostRecord:
    """One registered host, without its key."""

    id: str
    name: str
    origins: tuple[str, ...]
    key_prefix: str
    created_at: int
    last_used_at: int | None

    def public(self) -> dict[str, Any]:
        """The record as the hosts API answers it: never the key or its hash."""
        return {
            "id": self.id,
            "name": self.name,
            "origins": list(self.origins),
            "key_prefix": self.key_prefix,
            "created_at": self.created_at,
            "last_used_at": self.last_used_at,
        }


def store_path() -> Path:
    """``<data home>/embedding/hosts.json``, resolved now (``KIROCREW_HOME`` aware)."""
    from kiro_crew.config.loader import config_dir

    return config_dir() / EMBEDDING_DIR_LEAF / HOSTS_FILE


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    platform_compat.make_owner_only_dir(path.parent)
    lock_path = path.parent / (path.name + ".lock")
    with platform_compat.open_lock_file(lock_path) as lock_fd:
        with platform_compat.flock_exclusive(lock_fd):
            yield


def _read_raw(path: Path) -> list[dict[str, Any]]:
    try:
        document = loads_user_json(read_bytes_with_retry(path).decode("utf-8"))
    except FileNotFoundError:
        return []
    except (ValueError, OSError) as exc:
        logger.warning("embedding host store unreadable: %s", type(exc).__name__)
        raise HostStoreUnreadable(
            "the embedding host store is unreadable; refusing to use or overwrite it"
        ) from exc
    hosts = document.get("hosts") if isinstance(document, dict) else None
    if not isinstance(hosts, list) or not all(isinstance(h, dict) for h in hosts):
        raise HostStoreUnreadable("the embedding host store has an unexpected shape")
    return hosts


def _write_raw(path: Path, hosts: list[dict[str, Any]]) -> None:
    payload = json.dumps({"version": 1, "hosts": hosts}, indent=2).encode("utf-8")
    atomic_write(path, payload, fsync=True, restrict_to_owner=True)


def _record(raw: dict[str, Any]) -> HostRecord | None:
    """A typed record, or ``None`` for an entry that is not well formed."""
    host_id = raw.get("id")
    origins = raw.get("origins")
    if not (isinstance(host_id, str) and _ID_RE.fullmatch(host_id)):
        return None
    if not isinstance(origins, list) or not all(isinstance(o, str) for o in origins):
        return None
    if not isinstance(raw.get("key_hash"), str):
        return None
    last_used = raw.get("last_used_at")
    created = raw.get("created_at")
    return HostRecord(
        id=host_id,
        name=str(raw.get("name", "")),
        origins=tuple(origins),
        key_prefix=str(raw.get("key_prefix", "")),
        created_at=int(created) if isinstance(created, (int, float)) else 0,
        last_used_at=int(last_used) if isinstance(last_used, (int, float)) else None,
    )


def _key_hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def validate_name(value: object) -> str:
    """A host's display name: 1 to 64 characters, no control characters."""
    if not isinstance(value, str):
        raise HostValidationError("name", "name must be a string")
    name = value.strip()
    if not name or len(name) > MAX_NAME_CHARS or _CONTROL_RE.search(name):
        raise HostValidationError(
            "name", f"name must be 1 to {MAX_NAME_CHARS} characters with no control characters"
        )
    return name


def list_hosts() -> list[HostRecord]:
    """Every well-formed host record, in creation order."""
    path = store_path()
    return [rec for rec in (_record(raw) for raw in _read_raw(path)) if rec is not None]


def add_host(name: object, origins: object, *, now: float | None = None) -> tuple[HostRecord, str]:
    """Register a host and return ``(record, key)``. The key is never stored or shown again."""
    clean_name = validate_name(name)
    try:
        clean_origins = normalize_origin_list(origins)
    except OriginError as exc:
        raise HostValidationError("origins", str(exc)) from None
    if not clean_origins:
        raise HostValidationError("origins", "a host needs at least one origin")
    stamp = int(time.time() if now is None else now)
    path = store_path()
    with _locked(path):
        hosts = _read_raw(path)
        if len(hosts) >= MAX_HOSTS:
            raise HostValidationError("name", f"at most {MAX_HOSTS} hosts can be registered")
        taken = {h.get("id") for h in hosts}
        host_id = secrets.token_hex(6)
        while host_id in taken:  # pragma: no cover - 48 random bits
            host_id = secrets.token_hex(6)
        secret = secrets.token_urlsafe(32)
        key = f"{KEY_PREFIX}{host_id}_{secret}"
        raw = {
            "id": host_id,
            "name": clean_name,
            "origins": clean_origins,
            "key_prefix": f"{KEY_PREFIX}{host_id}_{secret[:4]}",
            "key_hash": _key_hash(key),
            "created_at": stamp,
            "last_used_at": None,
        }
        hosts.append(raw)
        _write_raw(path, hosts)
    record = _record(raw)
    assert record is not None
    return record, key


def remove_host(host_id: str) -> bool:
    """Delete one host. ``True`` when it existed. Its key stops working at once."""
    path = store_path()
    with _locked(path):
        hosts = _read_raw(path)
        kept = [h for h in hosts if h.get("id") != host_id]
        if len(kept) == len(hosts):
            return False
        _write_raw(path, kept)
    return True


def get_host(host_id: str) -> HostRecord | None:
    """The record for *host_id*, or ``None``. Raises :class:`HostStoreUnreadable`."""
    for record in list_hosts():
        if record.id == host_id:
            return record
    return None


def looks_like_host_key(value: str) -> bool:
    """Whether *value* has the shape of a host key (not whether it is valid)."""
    return value.startswith(KEY_PREFIX)


def verify_key(key: str, *, now: float | None = None) -> HostRecord | None:
    """The host *key* belongs to, or ``None``. Constant-time; fails closed.

    An unreadable store answers ``None`` (and logs), never "no hosts". A match
    stamps ``last_used_at`` at most once per :data:`LAST_USED_RESOLUTION_SECS`.
    """
    match = _KEY_RE.fullmatch(key or "")
    if match is None:
        return None
    host_id = match.group(1)
    presented = _key_hash(key)
    path = store_path()
    try:
        hosts = _read_raw(path)
    except HostStoreUnreadable:
        return None
    found = next((h for h in hosts if h.get("id") == host_id), None)
    stored = found.get("key_hash") if found is not None else None
    # Compare against a fixed dummy when the id is unknown, so the timing of a
    # miss does not say whether the id exists.
    if not hmac.compare_digest(presented, stored if isinstance(stored, str) else "0" * 64):
        return None
    if found is None:  # pragma: no cover - the dummy never matches a real digest
        return None
    record = _record(found)
    if record is None:
        return None
    stamp = int(time.time() if now is None else now)
    if record.last_used_at is None or stamp - record.last_used_at >= LAST_USED_RESOLUTION_SECS:
        try:
            _stamp_last_used(path, host_id, stamp)
        except (HostStoreError, OSError):
            logger.warning("could not record an embedding host's last use", exc_info=True)
    return record


def _stamp_last_used(path: Path, host_id: str, stamp: int) -> None:
    with _locked(path):
        hosts = _read_raw(path)
        for raw in hosts:
            if raw.get("id") == host_id:
                raw["last_used_at"] = stamp
                _write_raw(path, hosts)
                return
