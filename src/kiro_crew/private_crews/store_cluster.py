"""Records that let several server replicas share what one process kept in memory.

A horizontally scaled server (:mod:`~kiro_crew.private_crews.cluster`) runs any
number of stateless replicas on one shared database. What a single process held
in dictionaries lives here instead, so a request may land on any replica:

* ``replicas``: each live replica, the internal URL its peers reach it at, and
  when it last said it was alive (:data:`REPLICA_TTL_SECONDS`).
* ``host_routes``: which replica holds each endpoint's host connection, whether
  that connection agreed ``crew-drain``, and how many viewers it carries. A route
  counts only while its replica is alive, so a replica that dies takes its
  routes with it without anyone deleting them.
* ``restart_holds``: the restart hold of an endpoint (``relay.restarts``), so a
  viewer's request that lands on any replica waits for the new Crew.
* ``ephemeral``: short-lived single-use items keyed by a digest -- pending OIDC
  and SAML sign-ins, approved client connect codes, accepted SAML assertion ids
  -- each with the client address that started it and an expiry.
* ``rate_events``: the attempts a sliding-window limit counts (password
  failures, access-token mints), so a limit holds across every replica.
* ``signals``: a counter per name, bumped by a writer and read by every replica
  (saved settings, a runner's queued work), so a change made on one replica
  reaches the others even when the broadcast that announces it is lost.

Mixed into :class:`~kiro_crew.private_crews.store.Store`. A single-node server
has the same tables and uses ``ephemeral``, ``rate_events`` and ``signals`` too,
so both deployments run one code path.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Optional

if TYPE_CHECKING:
    import sqlite3

    from kiro_crew.private_crews.store import _Transaction

#: A replica that has not said it is alive for this long is gone, with its routes.
REPLICA_TTL_SECONDS = 30.0
#: A dead replica's row (and any route still naming it) is pruned after this long.
REPLICA_FORGET_SECONDS = 600.0

CLUSTER_SCHEMA = """
CREATE TABLE IF NOT EXISTS replicas (
    id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    started_at REAL NOT NULL,
    seen_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS host_routes (
    endpoint_id TEXT PRIMARY KEY,
    replica_id TEXT NOT NULL,
    instance_id TEXT NOT NULL,
    drain INTEGER NOT NULL DEFAULT 0,
    people INTEGER NOT NULL DEFAULT 0,
    connected_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS host_routes_replica ON host_routes (replica_id);
CREATE TABLE IF NOT EXISTS restart_holds (
    endpoint_id TEXT PRIMARY KEY,
    until REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS ephemeral (
    kind TEXT NOT NULL,
    digest TEXT NOT NULL,
    owner TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    PRIMARY KEY (kind, digest)
);
CREATE INDEX IF NOT EXISTS ephemeral_owner ON ephemeral (kind, owner, created_at);
CREATE INDEX IF NOT EXISTS ephemeral_expiry ON ephemeral (expires_at);
CREATE TABLE IF NOT EXISTS rate_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL,
    key TEXT NOT NULL,
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS rate_events_key ON rate_events (scope, key, at);
CREATE INDEX IF NOT EXISTS rate_events_at ON rate_events (at);
CREATE TABLE IF NOT EXISTS signals (
    name TEXT PRIMARY KEY,
    version INTEGER NOT NULL DEFAULT 0
);
"""

#: Rate events older than this are pruned; no window the server counts is longer.
RATE_EVENT_RETENTION_SECONDS = 86400.0


def prune_rules(now: float) -> tuple[tuple[str, str, str, tuple[Any, ...]], ...]:
    """What :meth:`Store.prune` deletes from these tables: ``(table, key, where, args)``."""
    return (
        ("ephemeral", "digest", "expires_at <= ?", (now,)),
        ("rate_events", "id", "at <= ?", (now - RATE_EVENT_RETENTION_SECONDS,)),
        ("restart_holds", "endpoint_id", "until <= ?", (now,)),
        ("replicas", "id", "seen_at <= ?", (now - REPLICA_FORGET_SECONDS,)),
        (
            "host_routes",
            "endpoint_id",
            "replica_id NOT IN (SELECT id FROM replicas WHERE seen_at > ?)",
            (now - REPLICA_FORGET_SECONDS,),
        ),
    )


@dataclass(frozen=True)
class Replica:
    id: str
    url: str
    started_at: float
    seen_at: float


@dataclass(frozen=True)
class HostRoute:
    endpoint_id: str
    replica_id: str
    replica_url: str
    instance_id: str
    drain: bool
    people: int
    connected_at: float


def _route(row: Any) -> HostRoute:
    return HostRoute(
        row["endpoint_id"],
        row["replica_id"],
        row["url"],
        row["instance_id"],
        bool(row["drain"]),
        int(row["people"]),
        float(row["connected_at"]),
    )


_ROUTE_SELECT = (
    "SELECT r.endpoint_id, r.replica_id, p.url, r.instance_id, r.drain, r.people,"
    " r.connected_at FROM host_routes r JOIN replicas p ON p.id = r.replica_id"
)


class ClusterRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _tx(self) -> _Transaction: ...

        def _run(self, sql: str, args: tuple[Any, ...] = ()) -> int: ...

        def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Optional[sqlite3.Row]: ...

        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]: ...

    # -- replicas ------------------------------------------------------------------------
    def replica_alive(self, replica_id: str, url: str, started_at: float) -> None:
        """Record that ``replica_id`` is alive now, reachable at ``url``."""
        self._run(
            "INSERT INTO replicas (id, url, started_at, seen_at) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (id) DO UPDATE SET url = excluded.url, seen_at = excluded.seen_at",
            (replica_id, url, started_at, self.clock()),
        )

    def replica_gone(self, replica_id: str) -> None:
        """``replica_id`` is stopping: its routes and its row go now, not at its TTL."""
        with self._tx() as db:
            db.execute("DELETE FROM host_routes WHERE replica_id = ?", (replica_id,))
            db.execute("DELETE FROM replicas WHERE id = ?", (replica_id,))

    def live_replicas(self) -> list[Replica]:
        rows = self._all(
            "SELECT * FROM replicas WHERE seen_at > ? ORDER BY id",
            (self.clock() - REPLICA_TTL_SECONDS,),
        )
        return [Replica(r["id"], r["url"], r["started_at"], r["seen_at"]) for r in rows]

    def replica(self, replica_id: str) -> Optional[Replica]:
        row = self._one(
            "SELECT * FROM replicas WHERE id = ? AND seen_at > ?",
            (replica_id, self.clock() - REPLICA_TTL_SECONDS),
        )
        return Replica(row["id"], row["url"], row["started_at"], row["seen_at"]) if row else None

    def leader_holder(self, name: str) -> str:
        """Who holds the leader lease ``name`` now; ``""`` when nobody does."""
        row = self._one(
            "SELECT holder FROM leader_leases WHERE name = ? AND expires_at > ?",
            (name, self.clock()),
        )
        return str(row["holder"]) if row else ""

    # -- host routes ---------------------------------------------------------------------
    def claim_route(
        self, endpoint_id: str, replica_id: str, instance_id: str, drain: bool, at: float
    ) -> None:
        """``replica_id`` holds ``endpoint_id``'s host connection from now on."""
        self._run(
            "INSERT INTO host_routes (endpoint_id, replica_id, instance_id, drain, people,"
            " connected_at) VALUES (?, ?, ?, ?, 0, ?) ON CONFLICT (endpoint_id) DO UPDATE SET"
            " replica_id = excluded.replica_id, instance_id = excluded.instance_id,"
            " drain = excluded.drain, people = 0, connected_at = excluded.connected_at",
            (endpoint_id, replica_id, instance_id, int(drain), at),
        )

    def release_route(self, endpoint_id: str, replica_id: str, connected_at: float) -> bool:
        """Drop the route only while it is still this connection's; whether it was."""
        return (
            self._run(
                "DELETE FROM host_routes WHERE endpoint_id = ? AND replica_id = ?"
                " AND connected_at = ?",
                (endpoint_id, replica_id, connected_at),
            )
            > 0
        )

    def route(self, endpoint_id: str) -> Optional[HostRoute]:
        """The endpoint's route, while the replica holding it is alive."""
        row = self._one(
            _ROUTE_SELECT + " WHERE r.endpoint_id = ? AND p.seen_at > ?",
            (endpoint_id, self.clock() - REPLICA_TTL_SECONDS),
        )
        return _route(row) if row else None

    def live_routes(self) -> list[HostRoute]:
        """Every route whose replica is alive: one indexed join, read by each replica's
        route cache every few seconds."""
        rows = self._all(
            _ROUTE_SELECT + " WHERE p.seen_at > ?", (self.clock() - REPLICA_TTL_SECONDS,)
        )
        return [_route(r) for r in rows]

    def record_people(self, replica_id: str, counts: dict[str, int]) -> None:
        if not counts:
            return
        with self._tx() as db:
            db.executemany(
                "UPDATE host_routes SET people = ? WHERE endpoint_id = ? AND replica_id = ?",
                [(n, endpoint_id, replica_id) for endpoint_id, n in counts.items()],
            )

    # -- restart holds -------------------------------------------------------------------
    def hold_restart(self, endpoint_id: str, until: float) -> None:
        self._run(
            "INSERT INTO restart_holds (endpoint_id, until) VALUES (?, ?)"
            " ON CONFLICT (endpoint_id) DO UPDATE SET until = excluded.until"
            " WHERE excluded.until > restart_holds.until",
            (endpoint_id, until),
        )

    def restart_hold(self, endpoint_id: str) -> float:
        """Until when ``endpoint_id``'s restart hold lasts; 0 when none is open."""
        row = self._one(
            "SELECT until FROM restart_holds WHERE endpoint_id = ? AND until > ?",
            (endpoint_id, self.clock()),
        )
        return float(row["until"]) if row else 0.0

    def open_restart_holds(self) -> dict[str, float]:
        """Every restart hold open now, by endpoint id: until when each lasts."""
        rows = self._all(
            "SELECT endpoint_id, until FROM restart_holds WHERE until > ?", (self.clock(),)
        )
        return {str(r["endpoint_id"]): float(r["until"]) for r in rows}

    def end_restart_hold(self, endpoint_id: str) -> None:
        self._run("DELETE FROM restart_holds WHERE endpoint_id = ?", (endpoint_id,))

    # -- ephemeral items -----------------------------------------------------------------
    def put_ephemeral(
        self,
        kind: str,
        digest: str,
        payload: dict[str, Any],
        expires_at: float,
        *,
        owner: str = "",
        per_owner: int = 0,
        limit: int = 0,
    ) -> None:
        """Keep one item until ``expires_at``.

        ``per_owner`` bounds what one owner (a client address key) holds: its own
        oldest goes first. ``limit`` bounds the kind as a whole: the oldest item of
        the owner holding the most goes, so a flood displaces the flood.
        """
        now = self.clock()
        with self._tx() as db:
            db.execute("DELETE FROM ephemeral WHERE kind = ? AND expires_at <= ?", (kind, now))
            if per_owner:
                db.execute(
                    "DELETE FROM ephemeral WHERE kind = ? AND digest IN (SELECT digest FROM"
                    " ephemeral WHERE kind = ? AND owner = ? ORDER BY created_at DESC"
                    " LIMIT ? OFFSET ?)",
                    (kind, kind, owner, 1 << 30, max(0, per_owner - 1)),
                )
            if limit:
                held = db.execute(
                    "SELECT COUNT(*) FROM ephemeral WHERE kind = ?", (kind,)
                ).fetchone()[0]
                while held >= limit:
                    biggest = db.execute(
                        "SELECT owner FROM ephemeral WHERE kind = ? GROUP BY owner"
                        " ORDER BY COUNT(*) DESC LIMIT 1",
                        (kind,),
                    ).fetchone()
                    if biggest is None:
                        break
                    db.execute(
                        "DELETE FROM ephemeral WHERE kind = ? AND digest = (SELECT digest FROM"
                        " ephemeral WHERE kind = ? AND owner = ? ORDER BY created_at LIMIT 1)",
                        (kind, kind, biggest[0]),
                    )
                    held -= 1
            db.execute(
                "INSERT INTO ephemeral (kind, digest, owner, payload_json, created_at,"
                " expires_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (kind, digest) DO UPDATE SET"
                " owner = excluded.owner, payload_json = excluded.payload_json,"
                " created_at = excluded.created_at, expires_at = excluded.expires_at",
                (kind, digest, owner, json.dumps(payload, sort_keys=True), now, expires_at),
            )

    def take_ephemeral(self, kind: str, digest: str) -> Optional[dict[str, Any]]:
        """The item, once: it is deleted in the same step; ``None`` when unknown or expired."""
        with self._tx() as db:
            row = db.execute(
                "SELECT payload_json, expires_at FROM ephemeral WHERE kind = ? AND digest = ?",
                (kind, digest),
            ).fetchone()
            if row is None:
                return None
            db.execute("DELETE FROM ephemeral WHERE kind = ? AND digest = ?", (kind, digest))
        if float(row["expires_at"]) <= self.clock():
            return None
        loaded = json.loads(row["payload_json"])
        return loaded if isinstance(loaded, dict) else None

    def remember_once(self, kind: str, digest: str, expires_at: float) -> bool:
        """``False`` when ``digest`` is already remembered and unexpired; else remember it."""
        now = self.clock()
        with self._tx() as db:
            row = db.execute(
                "SELECT expires_at FROM ephemeral WHERE kind = ? AND digest = ?", (kind, digest)
            ).fetchone()
            if row is not None and float(row["expires_at"]) > now:
                return False
            db.execute(
                "INSERT INTO ephemeral (kind, digest, created_at, expires_at) VALUES (?, ?, ?, ?)"
                " ON CONFLICT (kind, digest) DO UPDATE SET created_at = excluded.created_at,"
                " expires_at = excluded.expires_at",
                (kind, digest, now, expires_at),
            )
        return True

    def ephemeral_count(self, kind: str) -> int:
        row = self._one(
            "SELECT COUNT(*) FROM ephemeral WHERE kind = ? AND expires_at > ?",
            (kind, self.clock()),
        )
        return int(row[0]) if row else 0

    # -- rate windows ----------------------------------------------------------------------
    def rate_count(self, scope: str, key: str, window: float) -> tuple[int, float]:
        """How many events ``key`` has in the last ``window`` seconds, and the oldest's time."""
        row = self._one(
            "SELECT COUNT(*), MIN(at) FROM rate_events WHERE scope = ? AND key = ? AND at > ?",
            (scope, key, self.clock() - window),
        )
        if row is None or not row[0]:
            return 0, 0.0
        return int(row[0]), float(row[1])

    def rate_add(self, scope: str, key: str, limit: int, window: float) -> tuple[bool, float]:
        """Count one event unless ``key`` already has ``limit`` in the window.

        ``(True, 0)`` when counted; ``(False, oldest)`` when refused, ``oldest`` the
        time of the event that leaves the window first. One atomic step, so two
        replicas never both admit the last slot.
        """
        now = self.clock()
        with self._tx() as db:
            row = db.execute(
                "SELECT COUNT(*), MIN(at) FROM rate_events WHERE scope = ? AND key = ? AND at > ?",
                (scope, key, now - window),
            ).fetchone()
            if row is not None and row[0] and int(row[0]) >= limit:
                return False, float(row[1])
            db.execute(
                "INSERT INTO rate_events (scope, key, at) VALUES (?, ?, ?)", (scope, key, now)
            )
        return True, 0.0

    def rate_record(self, scope: str, key: str) -> None:
        self._run(
            "INSERT INTO rate_events (scope, key, at) VALUES (?, ?, ?)", (scope, key, self.clock())
        )

    def rate_undo_newest(self, scope: str, key: str) -> None:
        self._run(
            "DELETE FROM rate_events WHERE id = (SELECT id FROM rate_events WHERE scope = ?"
            " AND key = ? ORDER BY at DESC, id DESC LIMIT 1)",
            (scope, key),
        )

    def rate_clear(self, scope: str, key: str) -> None:
        self._run("DELETE FROM rate_events WHERE scope = ? AND key = ?", (scope, key))

    def rate_keys(self, scope: str, window: float) -> int:
        row = self._one(
            "SELECT COUNT(DISTINCT key) FROM rate_events WHERE scope = ? AND at > ?",
            (scope, self.clock() - window),
        )
        return int(row[0]) if row else 0

    # -- shared values -------------------------------------------------------------------
    def keep_meta(self, key: str, value: str) -> str:
        """Store ``value`` under ``key`` unless one is stored already; the one stored."""
        with self._tx() as db:
            db.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO NOTHING",
                (key, value),
            )
            row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"])

    def meta_value(self, key: str) -> Optional[str]:
        row = self._one("SELECT value FROM meta WHERE key = ?", (key,))
        return str(row["value"]) if row is not None else None

    def set_meta(self, values: dict[str, str]) -> None:
        """Write every ``key: value`` in one transaction."""
        with self._tx() as db:
            for key, value in values.items():
                db.execute(
                    "INSERT INTO meta (key, value) VALUES (?, ?)"
                    " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                    (key, value),
                )

    # -- signals -------------------------------------------------------------------------
    def bump_signal(self, name: str) -> int:
        with self._tx() as db:
            db.execute(
                "INSERT INTO signals (name, version) VALUES (?, 1) ON CONFLICT (name)"
                " DO UPDATE SET version = signals.version + 1",
                (name,),
            )
            row = db.execute("SELECT version FROM signals WHERE name = ?", (name,)).fetchone()
        return int(row[0]) if row else 0

    def signal(self, name: str) -> int:
        row = self._one("SELECT version FROM signals WHERE name = ?", (name,))
        return int(row[0]) if row else 0
