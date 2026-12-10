"""Records for registered runners and the work the server queues for them.

* ``registration_tokens``: one-time tokens an admin mints; a runner spends one to
  register and gets its own runner token, kept only as a digest.
* ``runners``: each registered runner, its labels, capacity and last report.
* ``runner_work``: start, stop and delete items queued for a runner, claimed by
  its poll and settled by its report.

Mixed into :class:`~kiro_crew.private_crews.store.Store`; every method runs under
the store's lock like the rest of it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Optional

from kiro_crew.private_crews import ids

if TYPE_CHECKING:
    import sqlite3

    from kiro_crew.private_crews.store import _Transaction

#: The ``info`` key naming the one Crew a process-isolation runner serves; set by
#: the server at placement, never by the runner.
RUNNER_PROCESS_CREW = "process_crew"
_LOST_DETAIL = "the runner took this work and never reported back"


def _loads(text: str, default: Any) -> Any:
    from kiro_crew.private_crews.store import _loads as loads

    return loads(text, default)


@dataclass(frozen=True)
class Runner:
    id: str
    name: str
    labels: tuple[str, ...]
    capacity: int
    status: str
    info: dict[str, Any] = field(compare=False)
    created_at: float
    last_seen_at: float

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "labels": list(self.labels),
            "capacity": self.capacity,
            "status": self.status,
            "info": self.info,
            "created_at": self.created_at,
            "last_seen_at": self.last_seen_at or None,
        }


@dataclass(frozen=True)
class RunnerWork:
    id: int
    runner_id: str
    crew_id: str
    action: str
    payload: dict[str, Any] = field(compare=False)
    state: str
    created_at: float
    claimed_at: float
    result: dict[str, Any] = field(compare=False)
    #: How many polls this item was handed to.
    claims: int = 0


def _runner(row: sqlite3.Row) -> Runner:
    return Runner(
        id=row["id"],
        name=row["name"],
        labels=tuple(str(x) for x in _loads(row["labels_json"], [])),
        capacity=row["capacity"],
        status=row["status"],
        info=_loads(row["info_json"], {}),
        created_at=row["created_at"],
        last_seen_at=row["last_seen_at"],
    )


def _work(row: sqlite3.Row) -> RunnerWork:
    return RunnerWork(
        id=row["id"],
        runner_id=row["runner_id"],
        crew_id=row["crew_id"],
        action=row["action"],
        payload=_loads(row["payload_json"], {}),
        state=row["state"],
        created_at=row["created_at"],
        claimed_at=row["claimed_at"],
        result=_loads(row["result_json"], {}),
        claims=row["claims"],
    )


class RunnerRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _tx(self) -> _Transaction: ...

        def _insert_id(self, db: Any, sql: str, args: tuple[Any, ...]) -> int: ...

        def _json_text(self, column: str, key: str) -> str: ...

        def _run(self, sql: str, args: tuple[Any, ...] = ()) -> int: ...

        def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Optional[sqlite3.Row]: ...

        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]: ...

    def create_registration_token(
        self, created_by: str, labels: tuple[str, ...], ttl: float
    ) -> str:
        token = ids.new_secret(ids.REGISTRATION_TOKEN_PREFIX)
        now = self.clock()
        self._run(
            "INSERT INTO registration_tokens (digest, created_by, labels_json, created_at,"
            " expires_at) VALUES (?, ?, ?, ?, ?)",
            (ids.secret_digest(token), created_by, json.dumps(list(labels)), now, now + ttl),
        )
        return token

    def register_runner(
        self,
        registration_token: str,
        *,
        name: str,
        labels: tuple[str, ...],
        capacity: int,
        info: dict[str, Any],
    ) -> tuple[Runner, str]:
        """Spend a registration token on a new runner; its own token, shown once.

        The runner holds ``labels`` when it names some, else the token's; every
        label it names must be one the token grants.
        """
        from kiro_crew.private_crews.store import StoreError

        digest = ids.secret_digest(registration_token)
        now = self.clock()
        secret = ids.new_secret(ids.RUNNER_TOKEN_PREFIX)
        runner_id = ids.new_runner_id()
        with self._tx() as db:
            row = db.execute(
                "SELECT * FROM registration_tokens WHERE digest = ? AND used_at = 0"
                " AND expires_at > ?",
                (digest, now),
            ).fetchone()
            if row is None:
                raise StoreError("registration_refused", "the registration token is not valid")
            # The token's labels are what an admin granted: a runner takes them, or
            # names some of them, never one more, because a label decides which
            # Crews, and so whose launch secrets, the runner is sent.
            granted = {str(x) for x in _loads(row["labels_json"], [])}
            extra = set(labels) - granted
            if extra:
                raise StoreError(
                    "labels_not_allowed",
                    "the registration token does not grant the labels " + ", ".join(sorted(extra)),
                )
            db.execute("UPDATE registration_tokens SET used_at = ? WHERE digest = ?", (now, digest))
            merged = sorted(set(labels) or granted)
            db.execute(
                "INSERT INTO runners (id, name, labels_json, digest, capacity, info_json,"
                " created_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    runner_id,
                    name,
                    json.dumps(merged),
                    ids.secret_digest(secret),
                    capacity,
                    json.dumps(info, sort_keys=True),
                    now,
                    now,
                ),
            )
            created = db.execute("SELECT * FROM runners WHERE id = ?", (runner_id,)).fetchone()
        return _runner(created), secret

    def runner_for_token(self, secret: str) -> Optional[Runner]:
        row = self._one(
            "SELECT * FROM runners WHERE digest = ? AND status = 'active'",
            (ids.secret_digest(secret),),
        )
        return _runner(row) if row else None

    def runner(self, runner_id: str) -> Optional[Runner]:
        row = self._one("SELECT * FROM runners WHERE id = ?", (runner_id,))
        return _runner(row) if row else None

    def runners(self) -> list[Runner]:
        return [_runner(r) for r in self._all("SELECT * FROM runners ORDER BY name")]

    def runner_seen(self, runner_id: str, info: Optional[dict[str, Any]] = None) -> None:
        """Mark the runner seen and keep what it says about itself.

        The server-owned :data:`RUNNER_PROCESS_CREW` key is kept from the stored row
        in the same statement, so a poll that read the runner before it was
        dedicated never writes the dedication away.
        """
        if info is None:
            self._run("UPDATE runners SET last_seen_at = ? WHERE id = ?", (self.clock(), runner_id))
            return
        body = {k: v for k, v in info.items() if k != RUNNER_PROCESS_CREW}
        with self._tx() as db:
            row = db.execute("SELECT info_json FROM runners WHERE id = ?", (runner_id,)).fetchone()
            if row is None:
                return
            dedicated = _loads(row["info_json"], {}).get(RUNNER_PROCESS_CREW)
            if isinstance(dedicated, str):
                body[RUNNER_PROCESS_CREW] = dedicated
            db.execute(
                "UPDATE runners SET last_seen_at = ?, info_json = ? WHERE id = ?",
                (self.clock(), json.dumps(body, sort_keys=True), runner_id),
            )

    def dedicate_runner(self, runner_id: str, crew_id: str) -> bool:
        """Reserve the runner for ``crew_id`` for good; False when it serves another Crew."""
        with self._tx() as db:
            row = db.execute("SELECT info_json FROM runners WHERE id = ?", (runner_id,)).fetchone()
            if row is None:
                return False
            info = _loads(row["info_json"], {})
            held = info.get(RUNNER_PROCESS_CREW)
            if held is not None and held != crew_id:
                return False
            info[RUNNER_PROCESS_CREW] = crew_id
            db.execute(
                "UPDATE runners SET info_json = ? WHERE id = ?",
                (json.dumps(info, sort_keys=True), runner_id),
            )
        return True

    def runner_crews(self) -> dict[str, set[str]]:
        """The Crews placed on each runner, in any state: a stopped one keeps its data there."""
        runner = self._json_text("sandbox_json", "runner_id")
        rows = self._all(f"SELECT {runner} AS runner_id, id FROM crews WHERE {runner} IS NOT NULL")
        out: dict[str, set[str]] = {}
        for row in rows:
            out.setdefault(str(row["runner_id"]), set()).add(str(row["id"]))
        return out

    def delete_runner(self, runner_id: str) -> bool:
        return self._run("DELETE FROM runners WHERE id = ?", (runner_id,)) > 0

    def runner_load(self) -> dict[str, int]:
        """Crews each runner holds now: placed there and not stopped."""
        runner = self._json_text("sandbox_json", "runner_id")
        rows = self._all(
            f"SELECT {runner} AS runner_id, COUNT(*) AS n FROM crews WHERE state != 'stopped'"
            f" AND {runner} IS NOT NULL GROUP BY 1"
        )
        return {str(r["runner_id"]): int(r["n"]) for r in rows}

    def enqueue_work(
        self, runner_id: str, crew_id: str, action: str, payload: dict[str, Any]
    ) -> int:
        """Queue ``action`` for ``crew_id``; an earlier queued item for it is superseded."""
        with self._tx() as db:
            db.execute(
                "UPDATE runner_work SET state = 'failed', result_json = '{\"error\":\"superseded\"}'"
                " WHERE crew_id = ? AND state = 'queued'",
                (crew_id,),
            )
            work_id = self._insert_id(
                db,
                "INSERT INTO runner_work (runner_id, crew_id, action, payload_json, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (runner_id, crew_id, action, json.dumps(payload, sort_keys=True), self.clock()),
            )
        return work_id

    def has_queued_work(self, runner_id: str) -> bool:
        """Whether work waits for ``runner_id`` (an indexed probe, for a long poll)."""
        return (
            self._one(
                "SELECT 1 FROM runner_work WHERE runner_id = ? AND state = 'queued' LIMIT 1",
                (runner_id,),
            )
            is not None
        )

    def claim_work(self, runner_id: str, limit: int = 10) -> list[RunnerWork]:
        now = self.clock()
        with self._tx() as db:
            rows = db.execute(
                "SELECT * FROM runner_work WHERE runner_id = ? AND state = 'queued'"
                " ORDER BY id LIMIT ?",
                (runner_id, limit),
            ).fetchall()
            for row in rows:
                db.execute(
                    "UPDATE runner_work SET state = 'claimed', claimed_at = ?,"
                    " claims = claims + 1 WHERE id = ?",
                    (now, row["id"]),
                )
            claimed = [
                db.execute("SELECT * FROM runner_work WHERE id = ?", (r["id"],)).fetchone()
                for r in rows
            ]
        return [_work(r) for r in claimed]

    def reclaim_lost_work(
        self, runner_id: str, claimed_before: float, max_claims: int
    ) -> list[RunnerWork]:
        """Put back the work ``runner_id`` claimed before ``claimed_before`` and never
        reported; the items that failed instead.

        A runner reports what it did before it polls again, so work it still holds
        claimed when its next poll begins was lost on the way (the poll answer
        dropped, the runner killed). Each item goes back to the queue, or fails
        with ``lost`` once it was handed out ``max_claims`` times.
        """
        with self._tx() as db:
            rows = db.execute(
                "SELECT * FROM runner_work WHERE runner_id = ? AND state = 'claimed'"
                " AND claimed_at < ? ORDER BY id",
                (runner_id, claimed_before),
            ).fetchall()
            failed: list[int] = []
            for row in rows:
                if row["claims"] >= max_claims:
                    failed.append(row["id"])
                    db.execute(
                        "UPDATE runner_work SET state = 'failed', result_json = ? WHERE id = ?",
                        (json.dumps({"error": "lost", "detail": _LOST_DETAIL}), row["id"]),
                    )
                else:
                    db.execute("UPDATE runner_work SET state = 'queued' WHERE id = ?", (row["id"],))
            done = [
                db.execute("SELECT * FROM runner_work WHERE id = ?", (i,)).fetchone()
                for i in failed
            ]
        return [_work(r) for r in done]

    def finish_work(
        self, runner_id: str, work_id: int, ok: bool, result: dict[str, Any]
    ) -> Optional[RunnerWork]:
        with self._tx() as db:
            row = db.execute(
                "SELECT * FROM runner_work WHERE id = ? AND runner_id = ? AND state = 'claimed'",
                (work_id, runner_id),
            ).fetchone()
            if row is None:
                return None
            db.execute(
                "UPDATE runner_work SET state = ?, result_json = ? WHERE id = ?",
                ("done" if ok else "failed", json.dumps(result, sort_keys=True), work_id),
            )
            updated = db.execute("SELECT * FROM runner_work WHERE id = ?", (work_id,)).fetchone()
        return _work(updated)

    def work_for_crew(self, crew_id: str, limit: int = 20) -> list[RunnerWork]:
        rows = self._all(
            "SELECT * FROM runner_work WHERE crew_id = ? ORDER BY id DESC LIMIT ?", (crew_id, limit)
        )
        return [_work(r) for r in rows]
