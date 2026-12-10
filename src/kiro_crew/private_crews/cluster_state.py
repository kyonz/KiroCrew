"""Sign-in state and limits kept in the shared records, for a clustered server.

A single node keeps its pending sign-ins, its approved connect codes, the SAML
assertions it accepted and its failure limits in bounded dictionaries. On a
cluster (:mod:`~kiro_crew.private_crews.cluster`) a sign-in may start on one
replica and return to another, and an attacker may spread guesses over every
replica, so each of these keeps the same interface and stores its state in the
``ephemeral`` and ``rate_events`` tables
(:mod:`~kiro_crew.private_crews.store_cluster`) instead:

* :class:`SharedPending` for ``web_auth.PendingLogins`` (OIDC and SAML sign-ins
  in flight, finished SAML sign-ins) and the connect codes: single use, expiring,
  bounded per client address and in total, the key held only as its digest.
* :class:`SharedReplays` for ``saml.ReplayCache``.
* :class:`SharedLimiter` for ``passwords.FailureLimiter``: one atomic count, so
  two replicas never both admit the last attempt.

Each is chosen where its in-memory twin is built, by :func:`shared_store`.
Items are the parts' own frozen dataclasses, written as JSON and read back by
their field types (:func:`decode`).
"""

from __future__ import annotations

import dataclasses
import secrets
import typing
from typing import Any, Callable, Generic, Optional, TypeVar

from kiro_crew.private_crews import ids

if typing.TYPE_CHECKING:
    from kiro_crew.private_crews.context import ServerContext
    from kiro_crew.private_crews.store import Store

T = TypeVar("T")


def shared_store(ctx: "ServerContext") -> Optional["Store"]:
    """The records to keep sign-in state in: the store on a cluster, else ``None``."""
    return ctx.store if getattr(ctx, "cluster", None) is not None else None


def encode(item: Any) -> dict[str, Any]:
    return dataclasses.asdict(item)


def decode(cls: type[T], data: Any) -> T:
    """``cls`` (a dataclass) from what :func:`encode` wrote, nested fields included."""
    hints = typing.get_type_hints(cls)
    values: dict[str, Any] = {}
    for f in dataclasses.fields(cls):  # type: ignore[arg-type]
        if f.name in data:
            values[f.name] = _value(hints.get(f.name, Any), data[f.name])
    return cls(**values)


def _value(hint: Any, raw: Any) -> Any:
    if dataclasses.is_dataclass(hint) and isinstance(raw, dict):
        return decode(hint, raw)  # type: ignore[arg-type]
    if typing.get_origin(hint) is tuple and isinstance(raw, list):
        args = typing.get_args(hint)
        inner = args[0] if args else Any
        return tuple(_value(inner, v) for v in raw)
    return raw


class SharedPending(Generic[T]):
    """Single-use items of one ``kind``, found by a random key held as its digest."""

    def __init__(
        self,
        store: "Store",
        kind: str,
        cls: type[T],
        *,
        limit: int,
        per_owner: int = 0,
        expires: Optional[Callable[[T], float]] = None,
    ) -> None:
        self.store = store
        self.kind = kind
        self.cls = cls
        self.limit = limit
        self.per_owner = per_owner
        self._expires = expires or (lambda item: float(getattr(item, "expires_at")))

    def __len__(self) -> int:
        return self.store.ephemeral_count(self.kind)

    def add(self, item: T, owner: str = "") -> str:
        key = secrets.token_urlsafe(32)
        self.put(ids.secret_digest(key), item, owner=owner)
        return key

    def put(self, digest: str, item: T, *, owner: str = "") -> None:
        self.store.put_ephemeral(
            self.kind,
            digest,
            encode(item),
            self._expires(item),
            owner=owner,
            per_owner=self.per_owner,
            limit=self.limit,
        )

    def pop(self, key: str) -> Optional[T]:
        return self.take(ids.secret_digest(key)) if key else None

    def take(self, digest: str) -> Optional[T]:
        found = self.store.take_ephemeral(self.kind, digest)
        return decode(self.cls, found) if found is not None else None


class SharedReplays:
    """``saml.ReplayCache`` in the shared records."""

    KIND = "saml-replay"

    def __init__(self, store: "Store", *, max_seconds: float) -> None:
        self.store = store
        self.max_seconds = max_seconds

    def __len__(self) -> int:
        return self.store.ephemeral_count(self.KIND)

    def remember(self, assertion_id: str, until: float) -> bool:
        until = min(until, self.store.clock() + self.max_seconds)
        return self.store.remember_once(self.KIND, ids.secret_digest(assertion_id), until)


class SharedLimiter:
    """``passwords.FailureLimiter`` in the shared records, under ``scope``."""

    def __init__(self, store: "Store", scope: str, *, limit: int, window_seconds: float) -> None:
        self.store = store
        self.scope = scope
        self.limit = limit
        self.window = window_seconds

    def __len__(self) -> int:
        return self.store.rate_keys(self.scope, self.window)

    def retry_after(self, key: str) -> float:
        count, oldest = self.store.rate_count(self.scope, key, self.window)
        if count < self.limit:
            return 0.0
        return max(0.0, oldest + self.window - self.store.clock())

    def fail(self, key: str) -> None:
        self.store.rate_record(self.scope, key)

    def release(self, key: str) -> None:
        self.store.rate_undo_newest(self.scope, key)

    def clear(self, key: str) -> None:
        self.store.rate_clear(self.scope, key)
