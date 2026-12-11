"""The lease ledger: who holds which runner right now.

A lease is one placed session (its owner key: the root session, which its
subagents share) on one runner of one pool, charged to one person. Its
``holders`` are the session keys whose live runtimes use it, so a subagent
running on its root's workspace keeps the lease alive after the root's runtime
ends, and the lease goes with the last holder.

``<data home>/runners/leases.json``, owner-only, atomic, serialized by an
exclusive lock. A lease records the process that took it (``host``, ``pid``,
``boot``); a lease whose process on this host is gone is dropped on the next
locked read, so a crashed gateway never keeps capacity it can no longer use.
A lease of another host is kept until its ``renewed_at`` is older than
:data:`FOREIGN_LEASE_TTL_SECS`, the rule a ledger shared by several gateways
needs (RFC section 9); this release writes the field and sweeps by it, and every
lease it writes is renewed on each locked write by the process that holds it.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from kiro_crew.atomic_write import atomic_write
from kiro_crew.owner_only_files import mkdirs_owner_only, owner_only_opener_for
from kiro_crew.platform_compat import file_lock, pid_exists

logger = logging.getLogger(__name__)

LEDGER_VERSION = 1
#: A lease another host took, not renewed for this long, is treated as gone.
FOREIGN_LEASE_TTL_SECS = 15 * 60
_MAX_HOLDERS = 64
_MAX_LEASES = 8192

#: This process's identity on every lease it writes.
_BOOT = uuid.uuid4().hex
_HOST = socket.gethostname()[:255] or "localhost"


@dataclass(frozen=True)
class Lease:
    owner_key: str
    pool: str
    runner: str
    person: str
    profile: str
    holders: tuple[str, ...]
    acquired_at: float
    renewed_at: float
    host: str
    pid: int
    boot: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "pool": self.pool,
            "runner": self.runner,
            "person": self.person,
            "profile": self.profile,
            "holders": list(self.holders),
            "acquired_at": self.acquired_at,
            "renewed_at": self.renewed_at,
            "host": self.host,
            "pid": self.pid,
            "boot": self.boot,
        }

    @classmethod
    def from_dict(cls, owner_key: str, raw: object) -> Optional[Lease]:
        if not isinstance(raw, dict):
            return None
        try:
            holders = raw.get("holders") or []
            if not isinstance(holders, list) or not all(isinstance(h, str) for h in holders):
                return None
            lease = cls(
                owner_key=owner_key,
                pool=str(raw["pool"]),
                runner=str(raw["runner"]),
                person=str(raw.get("person") or ""),
                profile=str(raw.get("profile") or ""),
                holders=tuple(holders[:_MAX_HOLDERS]),
                acquired_at=float(raw["acquired_at"]),
                renewed_at=float(raw.get("renewed_at", raw["acquired_at"])),
                host=str(raw.get("host") or ""),
                pid=int(raw.get("pid") or 0),
                boot=str(raw.get("boot") or ""),
            )
        except (KeyError, TypeError, ValueError):
            return None
        return lease


@dataclass
class LedgerState:
    """One locked view of the ledger, mutated in place by a transaction."""

    leases: dict[str, Lease]
    #: Round-robin cursor per pool: the index of the runner placed last.
    cursors: dict[str, int]

    def load_of(self, pool: str, runner: str) -> int:
        return sum(
            1 for lease in self.leases.values() if (lease.pool, lease.runner) == (pool, runner)
        )

    def pool_load(self, pool: str) -> int:
        return sum(1 for lease in self.leases.values() if lease.pool == pool)

    def person_load(self, pool: str, person: str) -> int:
        return sum(
            1 for lease in self.leases.values() if lease.pool == pool and lease.person == person
        )


def ledger_path(home: Path) -> Path:
    return home / "runners" / "leases.json"


def _is_stale(lease: Lease, now: float) -> bool:
    if lease.host == _HOST:
        if lease.boot == _BOOT:
            return False
        # Another process on this host: gone once its pid is.
        return lease.pid <= 0 or not pid_exists(lease.pid)
    return now - lease.renewed_at > FOREIGN_LEASE_TTL_SECS


class LeaseLedger:
    """The durable lease table; every mutation runs in :meth:`transaction`."""

    def __init__(self, path: Path, clock: Callable[[], float] = time.time) -> None:
        self.path = Path(path)
        self.lock_path = self.path.with_suffix(".lock")
        self._clock = clock

    def _read(self) -> LedgerState:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return LedgerState(leases={}, cursors={})
        try:
            raw = json.loads(text)
        except json.JSONDecodeError:
            # Capacity, not placement, is at stake: a lost ledger frees runners
            # early, it never moves a session (its choice row names its runner).
            logger.warning("runner lease ledger is not valid JSON; starting it empty")
            return LedgerState(leases={}, cursors={})
        if not isinstance(raw, dict) or raw.get("version") != LEDGER_VERSION:
            logger.warning("runner lease ledger has an unknown shape; starting it empty")
            return LedgerState(leases={}, cursors={})
        leases: dict[str, Lease] = {}
        for key, value in (raw.get("leases") or {}).items():
            lease = Lease.from_dict(str(key), value)
            if lease is not None:
                leases[lease.owner_key] = lease
        cursors = {
            str(k): v
            for k, v in (raw.get("cursors") or {}).items()
            if isinstance(v, int) and not isinstance(v, bool)
        }
        return LedgerState(leases=leases, cursors=cursors)

    def snapshot(self) -> LedgerState:
        """An unlocked read with stale leases left out, for display and planning
        previews; a placement re-reads under the lock."""
        state = self._read()
        now = self._clock()
        state.leases = {k: v for k, v in state.leases.items() if not _is_stale(v, now)}
        return state

    def transaction(self) -> _Transaction:
        return _Transaction(self)

    def _write(self, state: LedgerState) -> None:
        now = self._clock()
        leases = {}
        for key, lease in list(state.leases.items())[-_MAX_LEASES:]:
            if lease.boot == _BOOT:
                lease = _replace(lease, renewed_at=now)
            leases[key] = lease.to_dict()
        payload = {"version": LEDGER_VERSION, "leases": leases, "cursors": state.cursors}
        atomic_write(
            self.path,
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            fsync=True,
            restrict_to_owner=True,
        )

    # -- the operations the orchestrator uses -------------------------------

    def new_lease(
        self, owner_key: str, pool: str, runner: str, person: str, profile: str, holder: str
    ) -> Lease:
        now = self._clock()
        return Lease(
            owner_key=owner_key,
            pool=pool,
            runner=runner,
            person=person,
            profile=profile,
            holders=(holder,),
            acquired_at=now,
            renewed_at=now,
            host=_HOST,
            pid=os.getpid(),
            boot=_BOOT,
        )

    def release(self, holder: str) -> list[Lease]:
        """Drop ``holder`` from every lease; return the leases that ended."""
        ended: list[Lease] = []
        with self.transaction() as state:
            for key, lease in list(state.leases.items()):
                if holder not in lease.holders:
                    continue
                rest = tuple(h for h in lease.holders if h != holder)
                if rest:
                    state.leases[key] = _replace(lease, holders=rest)
                else:
                    ended.append(state.leases.pop(key))
        return ended

    def join(self, owner_key: str, holder: str) -> Optional[Lease]:
        """Add ``holder`` to ``owner_key``'s lease, if one is held; the lease."""
        with self.transaction() as state:
            lease = state.leases.get(owner_key)
            if lease is None:
                return None
            if holder not in lease.holders and len(lease.holders) < _MAX_HOLDERS:
                lease = _replace(
                    lease, holders=(*lease.holders, holder), boot=_BOOT, pid=os.getpid(), host=_HOST
                )
                state.leases[owner_key] = lease
            return lease


class _Transaction:
    """``with ledger.transaction() as state:`` -- locked read, sweep, write on exit."""

    def __init__(self, ledger: LeaseLedger) -> None:
        self._ledger = ledger
        self._lock_fd: Any = None
        self._lock_ctx: Any = None
        self._state: Optional[LedgerState] = None

    def __enter__(self) -> LedgerState:
        ledger = self._ledger
        mkdirs_owner_only(ledger.path.parent)
        self._lock_fd = open(
            ledger.lock_path, "a+b", opener=owner_only_opener_for(ledger.lock_path)
        )
        try:
            self._lock_ctx = file_lock(self._lock_fd.fileno(), exclusive=True, required=True)
            self._lock_ctx.__enter__()
        except BaseException:
            self._lock_fd.close()
            raise
        state = ledger._read()
        now = ledger._clock()
        state.leases = {k: v for k, v in state.leases.items() if not _is_stale(v, now)}
        self._state = state
        return state

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            if exc_type is None and self._state is not None:
                self._ledger._write(self._state)
        finally:
            try:
                self._lock_ctx.__exit__(exc_type, exc, tb)
            finally:
                self._lock_fd.close()


def _replace(lease: Lease, **changes: Any) -> Lease:
    from dataclasses import replace

    return replace(lease, **changes)


def iter_live(state: LedgerState, pool: Optional[str] = None) -> Iterator[Lease]:
    for lease in state.leases.values():
        if pool is None or lease.pool == pool:
            yield lease
