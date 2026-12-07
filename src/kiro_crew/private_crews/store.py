"""The server's records: members, Crews, shares, credentials, runners and audit.

One SQLite database, ``<server home>/state.db``, in WAL mode, owner-only. Every
method is synchronous and short: an indexed lookup or a write of a few rows,
never a scan that grows with the number of Crews on a request's path. Async
callers go through :meth:`Store.call`, which runs the method right on the event
loop. In WAL mode with ``synchronous = NORMAL`` a commit appends to the WAL file
and never waits for the disk; the one step that does, the checkpoint, runs on
the :class:`Checkpointer` thread with its own connection once the server starts
it (:meth:`Store.start_checkpointer`), so the event loop never waits on an
``fsync``. Running inline is what lets one process serve thousands of Crews: a
hop to a worker thread for each read costs more than the read, and under load
the worker threads queue behind the interpreter lock while the event loop works.
One lock still serializes every statement for a caller on another thread, so a
check and the write it guards (a lease held by another instance, a single-use
ticket) are one atomic step either way.

A second connection to the same file (the ``kirocrew private-crews admin``
commands, which write while the server runs) can hold SQLite's write lock. The
serving connection waits at most :data:`SERVING_BUSY_SECONDS` for it, not
SQLite's usual seconds, so such a write never freezes the event loop for long;
a statement that loses raises ``sqlite3.OperationalError`` (:func:`is_busy`),
which the API answers ``503 busy``. Any other connection keeps the patient
default (:data:`BUSY_SECONDS`): the admin commands wait for the server instead.

A secret is never stored: crew keys, API tokens, runner tokens, registration
tokens, tickets and session ids are kept as their SHA-256 (``ids.secret_digest``),
and a lookup is by digest. Rows carry times as UNIX seconds from the injected
clock, so a test sets time instead of sleeping.

The schema grows by :data:`MIGRATIONS`, an ordered list of steps: a database
records the number of steps it has taken (``meta.schema``), and opening it takes
the rest, each step in its own transaction. The first step is the whole schema
as first released. A new table or column is a new step appended to the list,
never an edit to a released one, so two changes that each add a step merge as
two steps. The tables a step adds have their own module when they are a
responsibility of their own (:mod:`.store_settings` for saved
settings, sealed secrets and the setup code; :mod:`.store_accounts` for local
password accounts; :mod:`.store_credentials` for the identity a Crew runs on and
the keys members store; :mod:`.store_shares` for who a team Crew is shared with),
mixed into :class:`Store`.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar

from kiro_crew.owner_only_files import mkdirs_owner_only, restrict_file_to_owner_soft
from kiro_crew.private_crews import ids
from kiro_crew.private_crews.config import CREW_KINDS, RUN_AS_OWNER, group_key
from kiro_crew.private_crews.store_accounts import ACCOUNTS_SCHEMA, AccountRecords
from kiro_crew.private_crews.store_checkpoint import Checkpointer
from kiro_crew.private_crews.store_credentials import CREDENTIALS_SCHEMA, CredentialRecords
from kiro_crew.private_crews.store_settings import SETTINGS_SCHEMA, SettingsRecords
from kiro_crew.private_crews.store_shares import ShareRecords
from kiro_crew.relay_client.access_token import EmbedGrant

DB_FILE = "state.db"
#: The most audit rows one read returns.
AUDIT_PAGE_MAX = 500
#: Audit rows older than this are pruned by :meth:`Store.prune`.
AUDIT_RETENTION_SECONDS = 400 * 86400
#: Rows one :meth:`Store.prune` statement deletes at most, so a pass of upkeep
#: never holds the event loop for long; the caller repeats until it is done.
PRUNE_BATCH_ROWS = 2000
#: How often the :class:`Checkpointer` copies the WAL back into the database.
CHECKPOINT_INTERVAL_SECONDS = 1.0
#: SQLite's own default, restored when the checkpointer stops.
WAL_AUTOCHECKPOINT_PAGES = 1000
#: The WAL file is truncated back to this size after a checkpoint.
WAL_SIZE_LIMIT_BYTES = 64 * 1024 * 1024
#: The most API tokens one member holds at once.
MAX_TOKENS_PER_MEMBER = 50
#: An API token's ``last_used_at`` is written at most this often.
TOKEN_USE_RECORD_SECONDS = 60.0
#: How long a connection waits for a lock another connection holds.
BUSY_SECONDS = 30.0
#: The same wait for the server's own connection, which runs on the event loop:
#: an admin command's write takes milliseconds.
SERVING_BUSY_SECONDS = 0.1

ROLE_MEMBER = "member"
ROLE_ADMIN = "admin"
ROLES = (ROLE_MEMBER, ROLE_ADMIN)
STATUS_ACTIVE = "active"
STATUS_DISABLED = "disabled"
MEMBER_STATUSES = (STATUS_ACTIVE, STATUS_DISABLED)
#: The ``info`` key naming the one Crew a process-isolation runner serves; set by
#: the server at placement, never by the runner.
RUNNER_PROCESS_CREW = "process_crew"
KIND_PERSONAL = "personal"
KIND_TEAM = "team"
DESIRED_RUNNING = "running"
DESIRED_STOPPED = "stopped"
CREW_STATES = ("stopped", "provisioning", "starting", "running", "stopping", "failed")
GRANTEE_MEMBER = "member"
GRANTEE_GROUP = "group"
#: A pending share to an email nobody signs in with yet; it grants nothing until
#: :meth:`Store.claim_email_shares` turns it into a member share at a verified sign-in.
GRANTEE_EMAIL = "email"
WORK_STATES = ("queued", "claimed", "done", "failed")
_LOST_DETAIL = "the runner took this work and never reported back"

T = TypeVar("T")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS members (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    issuer TEXT NOT NULL,
    subject TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    email_verified INTEGER NOT NULL DEFAULT 0,
    name TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'member',
    status TEXT NOT NULL DEFAULT 'active',
    groups_json TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    last_seen_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS members_email ON members (email);
CREATE TABLE IF NOT EXISTS crews (
    id TEXT PRIMARY KEY,
    endpoint_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    owner_id TEXT NOT NULL REFERENCES members (id),
    profile_id TEXT NOT NULL,
    run_as TEXT NOT NULL,
    desired TEXT NOT NULL DEFAULT 'stopped',
    state TEXT NOT NULL DEFAULT 'stopped',
    state_detail TEXT NOT NULL DEFAULT '',
    sandbox_json TEXT NOT NULL DEFAULT '{}',
    failures INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    last_activity_at REAL NOT NULL DEFAULT 0,
    connected_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS crews_owner ON crews (owner_id);
CREATE TABLE IF NOT EXISTS shares (
    id TEXT PRIMARY KEY,
    crew_id TEXT NOT NULL REFERENCES crews (id) ON DELETE CASCADE,
    grantee_type TEXT NOT NULL,
    grantee TEXT NOT NULL,
    granted_by TEXT NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE (crew_id, grantee_type, grantee)
);
CREATE INDEX IF NOT EXISTS shares_grantee ON shares (grantee_type, grantee);
CREATE TABLE IF NOT EXISTS crew_keys (
    crew_id TEXT PRIMARY KEY REFERENCES crews (id) ON DELETE CASCADE,
    digest TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS leases (
    crew_id TEXT PRIMARY KEY REFERENCES crews (id) ON DELETE CASCADE,
    instance_id TEXT NOT NULL,
    lease_version INTEGER NOT NULL,
    expires_at REAL NOT NULL,
    host_token_jti TEXT NOT NULL DEFAULT '',
    host_token_exp REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS api_tokens (
    id TEXT PRIMARY KEY,
    member_id TEXT NOT NULL REFERENCES members (id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    digest TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL DEFAULT 0,
    last_used_at REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS web_sessions (
    digest TEXT PRIMARY KEY,
    member_id TEXT NOT NULL REFERENCES members (id) ON DELETE CASCADE,
    csrf TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS viewer_sessions (
    digest TEXT PRIMARY KEY,
    member_id TEXT NOT NULL REFERENCES members (id) ON DELETE CASCADE,
    crew_id TEXT NOT NULL REFERENCES crews (id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    embed_origin TEXT NOT NULL DEFAULT '',
    embed_components TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS tickets (
    digest TEXT PRIMARY KEY,
    member_id TEXT NOT NULL REFERENCES members (id) ON DELETE CASCADE,
    crew_id TEXT NOT NULL REFERENCES crews (id) ON DELETE CASCADE,
    path TEXT NOT NULL,
    expires_at REAL NOT NULL,
    embed_origin TEXT NOT NULL DEFAULT '',
    embed_components TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS runners (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    labels_json TEXT NOT NULL DEFAULT '[]',
    digest TEXT NOT NULL UNIQUE,
    capacity INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'active',
    info_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    last_seen_at REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS registration_tokens (
    digest TEXT PRIMARY KEY,
    created_by TEXT NOT NULL,
    labels_json TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    used_at REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS runner_work (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    runner_id TEXT NOT NULL REFERENCES runners (id) ON DELETE CASCADE,
    crew_id TEXT NOT NULL,
    action TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    state TEXT NOT NULL DEFAULT 'queued',
    created_at REAL NOT NULL,
    claimed_at REAL NOT NULL DEFAULT 0,
    claims INTEGER NOT NULL DEFAULT 0,
    result_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS runner_work_queue ON runner_work (runner_id, state);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS audit_at ON audit (at);
CREATE INDEX IF NOT EXISTS runner_work_crew ON runner_work (crew_id, id);
CREATE INDEX IF NOT EXISTS viewer_sessions_member ON viewer_sessions (member_id);
CREATE INDEX IF NOT EXISTS web_sessions_member ON web_sessions (member_id);
CREATE INDEX IF NOT EXISTS tickets_member ON tickets (member_id);
CREATE INDEX IF NOT EXISTS audit_target ON audit (target, id);
CREATE TABLE IF NOT EXISTS leader_leases (
    name TEXT PRIMARY KEY,
    holder TEXT NOT NULL,
    expires_at REAL NOT NULL
);
"""

#: Every schema step, in order; a database at version N has taken the first N.
#: The first step is the whole schema: the core records, then the tables each
#: mixed-in records module owns.
MIGRATIONS: tuple[str, ...] = (_SCHEMA + SETTINGS_SCHEMA + ACCOUNTS_SCHEMA + CREDENTIALS_SCHEMA,)
SCHEMA_VERSION = len(MIGRATIONS)


def is_busy(exc: BaseException) -> bool:
    """Whether ``exc`` is SQLite giving up on a lock another connection held."""
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    # The primary code is the low byte of an extended one (SQLITE_BUSY_SNAPSHOT).
    return exc.sqlite_errorcode & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


class StoreError(Exception):
    """A write the records refuse; ``code`` is the API's error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# -- records ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Member:
    id: str
    provider: str
    issuer: str
    subject: str = field(repr=False)
    email: str
    name: str
    role: str
    status: str
    groups: tuple[str, ...]
    created_at: float
    last_seen_at: float
    #: Whether the sign-in vouches for ``email``: an identity provider that said so,
    #: a SAML assertion, or an admin-set local account. An unverified one is a label
    #: the person chose, so nothing matches, shares or attributes by it.
    email_verified: bool = False

    @property
    def verified_email(self) -> str:
        """``email`` when it is verified, else ``""``."""
        return self.email if self.email_verified else ""

    @property
    def is_admin(self) -> bool:
        return self.role == ROLE_ADMIN

    @property
    def is_active(self) -> bool:
        return self.status == STATUS_ACTIVE

    @property
    def label(self) -> str:
        return self.name or self.email or self.id

    @property
    def group_keys(self) -> tuple[str, ...]:
        """The member's groups as :func:`group_key` names them, tied to their provider."""
        return tuple(group_key(self.provider, g) for g in self.groups)

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "email": self.email,
            "email_verified": self.email_verified,
            "name": self.name,
            "role": self.role,
            "status": self.status,
            "provider": self.provider,
            "groups": list(self.groups),
            "created_at": self.created_at,
            "last_seen_at": self.last_seen_at,
        }


@dataclass(frozen=True)
class Crew:
    id: str
    endpoint_id: str
    name: str
    kind: str
    owner_id: str
    profile_id: str
    desired: str
    state: str
    state_detail: str
    sandbox: dict[str, Any] = field(compare=False)
    failures: int
    created_at: float
    updated_at: float
    last_activity_at: float
    connected_at: float
    #: ``owner`` or ``service:<id>``: whose Kiro identity the Crew runs on.
    run_as: str = RUN_AS_OWNER

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "endpoint_id": self.endpoint_id,
            "name": self.name,
            "kind": self.kind,
            "owner_id": self.owner_id,
            "profile_id": self.profile_id,
            "desired": self.desired,
            "state": self.state,
            "state_detail": self.state_detail,
            "run_as": self.run_as,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_activity_at": self.last_activity_at,
        }


@dataclass(frozen=True)
class Share:
    id: str
    crew_id: str
    grantee_type: str
    grantee: str
    granted_by: str
    created_at: float

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "crew_id": self.crew_id,
            "grantee_type": self.grantee_type,
            "grantee": self.grantee,
            "granted_by": self.granted_by,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class Lease:
    crew_id: str
    instance_id: str
    lease_version: int
    expires_at: float
    host_token_jti: str
    host_token_exp: float


@dataclass(frozen=True)
class ApiToken:
    id: str
    member_id: str
    name: str
    created_at: float
    expires_at: float
    last_used_at: float

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "created_at": self.created_at,
            "expires_at": self.expires_at or None,
            "last_used_at": self.last_used_at or None,
        }


@dataclass(frozen=True)
class WebSession:
    member_id: str
    csrf: str = field(repr=False)
    created_at: float
    expires_at: float


def _embed_from_row(row: sqlite3.Row) -> Optional[EmbedGrant]:
    """The embed grant a ticket or viewer session row carries, or ``None``."""
    origin = row["embed_origin"]
    components = tuple(c for c in str(row["embed_components"]).split(",") if c)
    return EmbedGrant(origin, components) if origin and components else None


@dataclass(frozen=True)
class ViewerSession:
    member_id: str
    crew_id: str
    expires_at: float
    embed: Optional[EmbedGrant] = None


@dataclass(frozen=True)
class Ticket:
    member_id: str
    crew_id: str
    path: str
    embed: Optional[EmbedGrant] = None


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


@dataclass(frozen=True)
class AuditEntry:
    id: int
    at: float
    actor: str
    action: str
    target: str
    detail: dict[str, Any] = field(compare=False)

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "at": self.at,
            "actor": self.actor,
            "action": self.action,
            "target": self.target,
            "detail": self.detail,
        }


def _loads(text: str, default: Any) -> Any:
    try:
        value = json.loads(text)
    except ValueError:
        return default
    return value if isinstance(value, type(default)) else default


def _member(row: sqlite3.Row) -> Member:
    return Member(
        id=row["id"],
        provider=row["provider"],
        issuer=row["issuer"],
        subject=row["subject"],
        email=row["email"],
        name=row["name"],
        role=row["role"],
        status=row["status"],
        groups=tuple(str(g) for g in _loads(row["groups_json"], [])),
        created_at=row["created_at"],
        last_seen_at=row["last_seen_at"],
        email_verified=bool(row["email_verified"]),
    )


def _crew(row: sqlite3.Row) -> Crew:
    return Crew(
        id=row["id"],
        endpoint_id=row["endpoint_id"],
        name=row["name"],
        kind=row["kind"],
        owner_id=row["owner_id"],
        profile_id=row["profile_id"],
        desired=row["desired"],
        state=row["state"],
        state_detail=row["state_detail"],
        sandbox=_loads(row["sandbox_json"], {}),
        failures=row["failures"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        last_activity_at=row["last_activity_at"],
        connected_at=row["connected_at"],
        run_as=row["run_as"],
    )


def _share(row: sqlite3.Row) -> Share:
    return Share(
        id=row["id"],
        crew_id=row["crew_id"],
        grantee_type=row["grantee_type"],
        grantee=row["grantee"],
        granted_by=row["granted_by"],
        created_at=row["created_at"],
    )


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


class Store(SettingsRecords, AccountRecords, CredentialRecords, ShareRecords):
    """The server's database. Thread-safe; see the module docstring."""

    def __init__(
        self,
        path: Path,
        *,
        clock: Callable[[], float] = time.time,
        busy_timeout: float = BUSY_SECONDS,
    ) -> None:
        self.path = Path(path)
        self.clock = clock
        self._lock = threading.RLock()
        if str(self.path) != ":memory:":
            mkdirs_owner_only(self.path.parent)
        self._db = sqlite3.connect(
            str(self.path), check_same_thread=False, isolation_level=None, timeout=busy_timeout
        )
        self._db.row_factory = sqlite3.Row
        self._checkpointer: Optional[Checkpointer] = None
        with self._lock:
            self._db.execute("PRAGMA foreign_keys = ON")
            if str(self.path) != ":memory:":
                self._db.execute("PRAGMA journal_mode = WAL")
            self._db.execute("PRAGMA synchronous = NORMAL")
            self._db.execute(f"PRAGMA journal_size_limit = {WAL_SIZE_LIMIT_BYTES}")
            self._migrate()
        if str(self.path) != ":memory:":
            restrict_file_to_owner_soft(self.path)

    def _migrate(self) -> None:
        """Take every step of :data:`MIGRATIONS` the database has not taken yet."""
        db = self._db
        db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        row = db.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()
        current = int(row["value"]) if row is not None and str(row["value"]).isdigit() else 0
        if (row is not None and not str(row["value"]).isdigit()) or current > SCHEMA_VERSION:
            raise StoreError("schema", f"{self.path} has an unknown schema {row['value']}")
        for version, script in enumerate(MIGRATIONS[current:], start=current + 1):
            # executescript commits before it runs, so the step names its own
            # transaction and the version moves with the tables it describes.
            try:
                db.executescript(
                    "BEGIN IMMEDIATE;\n"
                    + script
                    + "\nINSERT OR REPLACE INTO meta (key, value)"
                    + f" VALUES ('schema', '{version}');\nCOMMIT;"
                )
            except sqlite3.Error:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    @classmethod
    def open(
        cls,
        home: Path,
        *,
        clock: Callable[[], float] = time.time,
        busy_timeout: float = BUSY_SECONDS,
    ) -> "Store":
        return cls(Path(home) / DB_FILE, clock=clock, busy_timeout=busy_timeout)

    def close(self) -> None:
        self.stop_checkpointer()
        with self._lock:
            self._db.close()

    async def call(self, method: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """Run one of this store's methods (or a function of a few of them) now.

        Inline on the event loop, never on a thread: see the module docstring for
        why that never waits on the disk, and for the bounded wait on another
        connection's lock. ``method`` must stay short; one that scans every Crew
        does not belong on a request's path, and one that reads a file or opens a
        sealed secret runs with ``asyncio.to_thread`` instead.
        """
        return method(*args, **kwargs)

    def start_checkpointer(self, interval: float = CHECKPOINT_INTERVAL_SECONDS) -> None:
        """Move WAL checkpoints (the only step that syncs the disk) to their own thread."""
        if str(self.path) == ":memory:" or self._checkpointer is not None:
            return
        self._checkpointer = Checkpointer(self.path, interval)
        with self._lock:
            self._db.execute("PRAGMA wal_autocheckpoint = 0")
        self._checkpointer.start()

    def stop_checkpointer(self) -> None:
        checkpointer, self._checkpointer = self._checkpointer, None
        if checkpointer is None:
            return
        checkpointer.stop()
        with self._lock:
            self._db.execute(f"PRAGMA wal_autocheckpoint = {WAL_AUTOCHECKPOINT_PAGES}")

    # -- plumbing -------------------------------------------------------------------
    def _tx(self) -> "_Transaction":
        return _Transaction(self)

    def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Optional[sqlite3.Row]:
        with self._lock:
            row: Optional[sqlite3.Row] = self._db.execute(sql, args).fetchone()
            return row

    def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._db.execute(sql, args).fetchall())

    def _run(self, sql: str, args: tuple[Any, ...] = ()) -> int:
        with self._lock:
            return int(self._db.execute(sql, args).rowcount)

    # -- members --------------------------------------------------------------------
    def upsert_member(
        self,
        *,
        provider: str,
        issuer: str,
        subject: str,
        email: str,
        name: str,
        groups: tuple[str, ...],
        make_admin: bool,
        email_verified: bool = False,
    ) -> Member:
        """Create the member a sign-in names, or refresh its labels and groups.

        ``make_admin`` promotes; it never demotes, so an admin made in the portal
        stays one when the provider's group changes. ``email_verified`` is what
        this sign-in says about ``email``, refreshed with it.
        """
        verified = 1 if email and email_verified else 0
        member_id = ids.member_id_for(provider, issuer, subject)
        now = self.clock()
        groups_json = json.dumps(sorted(set(groups)))
        with self._tx() as db:
            existing = db.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
            if existing is None:
                db.execute(
                    "INSERT INTO members (id, provider, issuer, subject, email, email_verified,"
                    " name, role, status, groups_json, created_at, last_seen_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
                    (
                        member_id,
                        provider,
                        issuer,
                        subject,
                        email,
                        verified,
                        name,
                        ROLE_ADMIN if make_admin else ROLE_MEMBER,
                        groups_json,
                        now,
                        now,
                    ),
                )
            else:
                role = ROLE_ADMIN if make_admin else existing["role"]
                db.execute(
                    "UPDATE members SET email = ?, email_verified = ?, name = ?, groups_json = ?,"
                    " role = ?, last_seen_at = ? WHERE id = ?",
                    (email, verified, name, groups_json, role, now, member_id),
                )
            row = db.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
        return _member(row)

    def touch_member(self, member_id: str) -> None:
        """Record that ``member_id`` signed in now, whichever way they did."""
        self._run("UPDATE members SET last_seen_at = ? WHERE id = ?", (self.clock(), member_id))

    def member(self, member_id: str) -> Optional[Member]:
        row = self._one("SELECT * FROM members WHERE id = ?", (member_id,))
        return _member(row) if row else None

    def members(
        self, *, query: str = "", limit: int = 200, verified_email_only: bool = False
    ) -> list[Member]:
        """Members whose name or email holds ``query``; with ``verified_email_only``
        an email matches only when it is verified, as the directory people pick
        from must not find a person by an address they only claimed."""
        if query:
            like = "%" + query.replace("%", "").replace("_", "") + "%"
            email_rule = (
                "email_verified = 1 AND email LIKE ?" if verified_email_only else ("email LIKE ?")
            )
            rows = self._all(
                f"SELECT * FROM members WHERE ({email_rule}) OR name LIKE ?"
                " ORDER BY name, email LIMIT ?",
                (like, like, limit),
            )
        else:
            rows = self._all("SELECT * FROM members ORDER BY name, email LIMIT ?", (limit,))
        return [_member(r) for r in rows]

    def members_by_email(self, email: str) -> list[Member]:
        """Every member whose verified email is ``email``, compared lower-cased.

        An unverified email is a label its holder chose, so it never matches: a
        person could otherwise claim a colleague's address before they first sign in
        and receive what is shared with it.
        """
        rows = self._all(
            "SELECT * FROM members WHERE email = ? AND email_verified = 1 ORDER BY created_at",
            (email.strip().lower(),),
        )
        return [_member(r) for r in rows]

    def has_active_admin(self) -> bool:
        return (
            self._one("SELECT 1 FROM members WHERE role = 'admin' AND status = 'active' LIMIT 1")
            is not None
        )

    def member_count(self) -> int:
        row = self._one("SELECT COUNT(*) AS n FROM members")
        return int(row["n"]) if row else 0

    def set_member_role(self, member_id: str, role: str) -> Optional[Member]:
        if role not in ROLES:
            raise StoreError("invalid_role", "role must be member or admin")
        with self._tx() as db:
            if role == ROLE_MEMBER:
                admins = db.execute(
                    "SELECT COUNT(*) AS n FROM members WHERE role = 'admin' AND status = 'active'"
                    " AND id != ?",
                    (member_id,),
                ).fetchone()
                if not admins["n"]:
                    raise StoreError("last_admin", "the server must keep at least one admin")
            db.execute("UPDATE members SET role = ? WHERE id = ?", (role, member_id))
        return self.member(member_id)

    def set_member_status(self, member_id: str, status: str) -> Optional[Member]:
        if status not in MEMBER_STATUSES:
            raise StoreError("invalid_status", "status must be active or disabled")
        with self._tx() as db:
            if status == STATUS_DISABLED:
                admins = db.execute(
                    "SELECT COUNT(*) AS n FROM members WHERE role = 'admin' AND status = 'active'"
                    " AND id != ?",
                    (member_id,),
                ).fetchone()
                me = db.execute("SELECT role FROM members WHERE id = ?", (member_id,)).fetchone()
                if me is not None and me["role"] == ROLE_ADMIN and not admins["n"]:
                    raise StoreError("last_admin", "the server must keep at least one admin")
                # Every way in ends with the status: sessions, tickets and tokens.
                db.execute("DELETE FROM web_sessions WHERE member_id = ?", (member_id,))
                db.execute("DELETE FROM viewer_sessions WHERE member_id = ?", (member_id,))
                db.execute("DELETE FROM tickets WHERE member_id = ?", (member_id,))
            db.execute("UPDATE members SET status = ? WHERE id = ?", (status, member_id))
        return self.member(member_id)

    def groups(self, *, query: str = "", limit: int = 50) -> list[str]:
        """Active members' groups as :func:`group_key` names them."""
        seen: set[str] = set()
        rows = self._all("SELECT provider, groups_json FROM members WHERE status = 'active'")
        for row in rows:
            seen.update(group_key(row["provider"], str(g)) for g in _loads(row["groups_json"], []))
        needle = query.lower()
        return sorted(g for g in seen if needle in g.lower())[:limit]

    # -- crews ----------------------------------------------------------------------
    def create_crew(
        self,
        *,
        name: str,
        kind: str,
        owner_id: str,
        profile_id: str,
        max_per_owner: int,
        run_as: str = RUN_AS_OWNER,
    ) -> Crew:
        if kind not in CREW_KINDS:
            raise StoreError("invalid_kind", "kind must be personal or team")
        now = self.clock()
        crew_id = ids.new_crew_id()
        with self._tx() as db:
            owned = db.execute(
                "SELECT COUNT(*) AS n FROM crews WHERE owner_id = ?", (owner_id,)
            ).fetchone()
            if owned["n"] >= max_per_owner:
                raise StoreError("crew_limit", f"each person may own at most {max_per_owner} Crews")
            db.execute(
                "INSERT INTO crews (id, endpoint_id, name, kind, owner_id, profile_id, run_as,"
                " desired, state, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'stopped',"
                " 'stopped', ?, ?)",
                (
                    crew_id,
                    ids.new_endpoint_id(),
                    name,
                    kind,
                    owner_id,
                    profile_id,
                    run_as,
                    now,
                    now,
                ),
            )
            row = db.execute("SELECT * FROM crews WHERE id = ?", (crew_id,)).fetchone()
        return _crew(row)

    def crew(self, crew_id: str) -> Optional[Crew]:
        row = self._one("SELECT * FROM crews WHERE id = ?", (crew_id,))
        return _crew(row) if row else None

    def crew_by_endpoint(self, endpoint_id: str) -> Optional[Crew]:
        row = self._one("SELECT * FROM crews WHERE endpoint_id = ?", (endpoint_id,))
        return _crew(row) if row else None

    def all_crews(self) -> list[Crew]:
        return [_crew(r) for r in self._all("SELECT * FROM crews ORDER BY created_at")]

    def crews_visible_to(self, member: Member) -> list[Crew]:
        """Crews ``member`` owns, then team Crews shared with them or their groups."""
        groups = list(member.group_keys)
        marks = ",".join("?" for _ in groups) or "''"
        # Each arm is an index lookup (crews_owner, shares_grantee), so the cost
        # follows what the member can see, never how many Crews the server holds.
        rows = self._all(
            "SELECT * FROM (SELECT * FROM crews WHERE owner_id = ?"
            " UNION SELECT c.* FROM shares s JOIN crews c ON c.id = s.crew_id"
            " WHERE c.kind = 'team' AND s.grantee_type = 'member' AND s.grantee = ?"
            " UNION SELECT c.* FROM shares s JOIN crews c ON c.id = s.crew_id"
            f" WHERE c.kind = 'team' AND s.grantee_type = 'group' AND s.grantee IN ({marks}))"
            " ORDER BY owner_id = ? DESC, name",
            (member.id, member.id, *groups, member.id),
        )
        return [_crew(r) for r in rows]

    def can_open(self, member: Member, crew: Crew) -> bool:
        """Whether ``member`` may reach ``crew`` through the relay now."""
        if not member.is_active:
            return False
        if crew.owner_id == member.id:
            return True
        if crew.kind != KIND_TEAM:
            return False
        groups = list(member.group_keys)
        marks = ",".join("?" for _ in groups) or "''"
        row = self._one(
            "SELECT 1 FROM shares WHERE crew_id = ? AND ((grantee_type = 'member' AND grantee = ?)"
            f" OR (grantee_type = 'group' AND grantee IN ({marks}))) LIMIT 1",
            (crew.id, member.id, *groups),
        )
        return row is not None

    def update_crew(self, crew_id: str, **fields: Any) -> Optional[Crew]:
        allowed = {
            "name",
            "desired",
            "state",
            "state_detail",
            "failures",
            "last_activity_at",
            "connected_at",
            "profile_id",
            "run_as",
        }
        sets: list[str] = []
        args: list[Any] = []
        for key, value in fields.items():
            if key == "sandbox":
                sets.append("sandbox_json = ?")
                args.append(json.dumps(value, sort_keys=True))
            elif key in allowed:
                sets.append(f"{key} = ?")
                args.append(value)
            else:
                raise ValueError(f"not a crew field: {key}")
        if set(fields) - {"last_activity_at", "connected_at"}:
            sets.append("updated_at = ?")
            args.append(self.clock())
        if sets:
            self._run(f"UPDATE crews SET {', '.join(sets)} WHERE id = ?", (*args, crew_id))
        return self.crew(crew_id)

    def touch_crew(self, crew_id: str) -> None:
        """Record a relayed request now: the idle stop counts from the last one."""
        self.touch_crews({crew_id: self.clock()})

    def touch_crews(self, touched: dict[str, float]) -> None:
        """Record the last relayed request of each Crew in ``touched``, in one transaction."""
        if not touched:
            return
        with self._tx() as db:
            db.executemany(
                "UPDATE crews SET last_activity_at = ? WHERE id = ? AND last_activity_at < ?",
                [(at, crew_id, at) for crew_id, at in touched.items()],
            )

    def delete_crew(self, crew_id: str) -> bool:
        return self._run("DELETE FROM crews WHERE id = ?", (crew_id,)) > 0

    # -- crew keys and leases --------------------------------------------------------
    def rotate_crew_key(self, crew_id: str) -> str:
        """A fresh crew key for one launch; the previous one stops working."""
        key = ids.new_secret(ids.CREW_KEY_PREFIX)
        self._run(
            "INSERT INTO crew_keys (crew_id, digest, created_at) VALUES (?, ?, ?)"
            " ON CONFLICT (crew_id) DO UPDATE SET digest = excluded.digest,"
            " created_at = excluded.created_at",
            (crew_id, ids.secret_digest(key), self.clock()),
        )
        return key

    def revoke_crew_key(self, crew_id: str) -> None:
        with self._tx() as db:
            db.execute("DELETE FROM crew_keys WHERE crew_id = ?", (crew_id,))
            db.execute("DELETE FROM leases WHERE crew_id = ?", (crew_id,))

    def crew_for_key(self, key: str) -> Optional[Crew]:
        row = self._one(
            "SELECT c.* FROM crews c JOIN crew_keys k ON k.crew_id = c.id WHERE k.digest = ?",
            (ids.secret_digest(key),),
        )
        return _crew(row) if row else None

    def lease(self, crew_id: str) -> Optional[Lease]:
        row = self._one("SELECT * FROM leases WHERE crew_id = ?", (crew_id,))
        if row is None:
            return None
        return Lease(
            crew_id=row["crew_id"],
            instance_id=row["instance_id"],
            lease_version=row["lease_version"],
            expires_at=row["expires_at"],
            host_token_jti=row["host_token_jti"],
            host_token_exp=row["host_token_exp"],
        )

    def hold_lease(
        self, crew_id: str, instance_id: str, ttl: float
    ) -> tuple[Optional[Lease], Optional[Lease]]:
        """Take or renew ``crew_id``'s lease for ``instance_id``, atomically.

        Returns ``(held, blocking)``: the lease now held, or ``None`` and the other
        instance's lease that still holds.
        """
        now = self.clock()
        with self._tx() as db:
            row = db.execute("SELECT * FROM leases WHERE crew_id = ?", (crew_id,)).fetchone()
            if row is not None and row["instance_id"] != instance_id and row["expires_at"] > now:
                blocking = Lease(
                    crew_id,
                    row["instance_id"],
                    row["lease_version"],
                    row["expires_at"],
                    row["host_token_jti"],
                    row["host_token_exp"],
                )
                return None, blocking
            if row is None or row["instance_id"] != instance_id:
                version = (row["lease_version"] + 1) if row is not None else 1
                db.execute(
                    "INSERT INTO leases (crew_id, instance_id, lease_version, expires_at)"
                    " VALUES (?, ?, ?, ?) ON CONFLICT (crew_id) DO UPDATE SET"
                    " instance_id = excluded.instance_id, lease_version = excluded.lease_version,"
                    " expires_at = excluded.expires_at, host_token_jti = '', host_token_exp = 0",
                    (crew_id, instance_id, version, now + ttl),
                )
            else:
                db.execute(
                    "UPDATE leases SET expires_at = ? WHERE crew_id = ?", (now + ttl, crew_id)
                )
            held = db.execute("SELECT * FROM leases WHERE crew_id = ?", (crew_id,)).fetchone()
        return (
            Lease(
                held["crew_id"],
                held["instance_id"],
                held["lease_version"],
                held["expires_at"],
                held["host_token_jti"],
                held["host_token_exp"],
            ),
            None,
        )

    def record_host_token(self, crew_id: str, instance_id: str, jti: str, exp: float) -> None:
        self._run(
            "UPDATE leases SET host_token_jti = ?, host_token_exp = ? WHERE crew_id = ?"
            " AND instance_id = ?",
            (jti, exp, crew_id, instance_id),
        )

    def release_lease(self, crew_id: str, instance_id: str) -> bool:
        return (
            self._run(
                "DELETE FROM leases WHERE crew_id = ? AND instance_id = ?", (crew_id, instance_id)
            )
            > 0
        )

    # -- API tokens -----------------------------------------------------------------
    def create_api_token(
        self, member_id: str, name: str, *, ttl: float = 0
    ) -> tuple[ApiToken, str]:
        """A new API token for ``member_id`` and its secret, shown this once.

        Refused with ``token_limit`` when the member already holds
        :data:`MAX_TOKENS_PER_MEMBER`, counted in the same transaction as the insert.
        """
        secret = ids.new_secret(ids.API_TOKEN_PREFIX)
        token_id = ids.new_token_id()
        now = self.clock()
        expires = now + ttl if ttl else 0.0
        with self._tx() as db:
            held = db.execute(
                "SELECT COUNT(*) FROM api_tokens WHERE member_id = ?", (member_id,)
            ).fetchone()[0]
            if held >= MAX_TOKENS_PER_MEMBER:
                raise StoreError(
                    "token_limit",
                    f"Each person may hold at most {MAX_TOKENS_PER_MEMBER} tokens."
                    " Revoke one first.",
                )
            db.execute(
                "INSERT INTO api_tokens (id, member_id, name, digest, created_at, expires_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (token_id, member_id, name, ids.secret_digest(secret), now, expires),
            )
        return ApiToken(token_id, member_id, name, now, expires, 0.0), secret

    def api_tokens(self, member_id: str) -> list[ApiToken]:
        rows = self._all(
            "SELECT * FROM api_tokens WHERE member_id = ? ORDER BY created_at", (member_id,)
        )
        return [
            ApiToken(
                r["id"],
                r["member_id"],
                r["name"],
                r["created_at"],
                r["expires_at"],
                r["last_used_at"],
            )
            for r in rows
        ]

    def member_for_api_token(self, secret: str) -> Optional[Member]:
        now = self.clock()
        digest = ids.secret_digest(secret)
        row = self._one(
            "SELECT m.*, t.last_used_at AS token_used_at FROM members m"
            " JOIN api_tokens t ON t.member_id = m.id"
            " WHERE t.digest = ? AND (t.expires_at = 0 OR t.expires_at > ?)",
            (digest, now),
        )
        if row is None:
            return None
        # A script calling every second must not cost a write each time.
        if now - row["token_used_at"] >= TOKEN_USE_RECORD_SECONDS:
            self._run("UPDATE api_tokens SET last_used_at = ? WHERE digest = ?", (now, digest))
        return _member(row)

    def delete_api_token(self, member_id: str, token_id: str) -> bool:
        return (
            self._run(
                "DELETE FROM api_tokens WHERE id = ? AND member_id = ?", (token_id, member_id)
            )
            > 0
        )

    # -- web and viewer sessions, tickets ----------------------------------------------
    def create_web_session(self, member_id: str, ttl: float) -> tuple[str, WebSession]:
        session_id = ids.new_secret("")
        csrf = ids.new_secret("")
        now = self.clock()
        self._run(
            "INSERT INTO web_sessions (digest, member_id, csrf, created_at, expires_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (ids.secret_digest(session_id), member_id, csrf, now, now + ttl),
        )
        return session_id, WebSession(member_id, csrf, now, now + ttl)

    def web_session(self, session_id: str) -> Optional[WebSession]:
        row = self._one(
            "SELECT * FROM web_sessions WHERE digest = ? AND expires_at > ?",
            (ids.secret_digest(session_id), self.clock()),
        )
        if row is None:
            return None
        return WebSession(row["member_id"], row["csrf"], row["created_at"], row["expires_at"])

    def end_web_session(self, session_id: str) -> Optional[str]:
        """End one sign-in and every Crew viewer session of its member; the member id."""
        digest = ids.secret_digest(session_id)
        with self._tx() as db:
            row = db.execute(
                "SELECT member_id FROM web_sessions WHERE digest = ?", (digest,)
            ).fetchone()
            if row is None:
                return None
            db.execute("DELETE FROM web_sessions WHERE digest = ?", (digest,))
            db.execute("DELETE FROM viewer_sessions WHERE member_id = ?", (row["member_id"],))
        return str(row["member_id"])

    def create_ticket(
        self,
        member_id: str,
        crew_id: str,
        path: str,
        ttl: float,
        embed: Optional[EmbedGrant] = None,
    ) -> str:
        ticket = ids.new_secret("")
        self._run(
            "INSERT INTO tickets (digest, member_id, crew_id, path, expires_at, embed_origin,"
            " embed_components) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                ids.secret_digest(ticket),
                member_id,
                crew_id,
                path,
                self.clock() + ttl,
                embed.origin if embed else "",
                ",".join(embed.components) if embed else "",
            ),
        )
        return ticket

    def redeem_ticket(self, ticket: str, crew_id: str) -> Optional[Ticket]:
        """Spend a ticket for ``crew_id``: it works once, before it expires."""
        digest = ids.secret_digest(ticket)
        with self._tx() as db:
            row = db.execute(
                "SELECT * FROM tickets WHERE digest = ? AND crew_id = ? AND expires_at > ?",
                (digest, crew_id, self.clock()),
            ).fetchone()
            db.execute("DELETE FROM tickets WHERE digest = ?", (digest,))
        if row is None:
            return None
        return Ticket(row["member_id"], row["crew_id"], row["path"], _embed_from_row(row))

    def create_viewer_session(
        self, member_id: str, crew_id: str, ttl: float, embed: Optional[EmbedGrant] = None
    ) -> str:
        session_id = ids.new_secret("")
        now = self.clock()
        self._run(
            "INSERT INTO viewer_sessions (digest, member_id, crew_id, created_at, expires_at,"
            " embed_origin, embed_components) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                ids.secret_digest(session_id),
                member_id,
                crew_id,
                now,
                now + ttl,
                embed.origin if embed else "",
                ",".join(embed.components) if embed else "",
            ),
        )
        return session_id

    def viewer_session(self, session_id: str, crew_id: str) -> Optional[ViewerSession]:
        row = self._one(
            "SELECT * FROM viewer_sessions WHERE digest = ? AND crew_id = ? AND expires_at > ?",
            (ids.secret_digest(session_id), crew_id, self.clock()),
        )
        if row is None:
            return None
        return ViewerSession(
            row["member_id"], row["crew_id"], row["expires_at"], _embed_from_row(row)
        )

    # -- runners --------------------------------------------------------------------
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
        else:
            body = json.dumps(
                {k: v for k, v in info.items() if k != RUNNER_PROCESS_CREW}, sort_keys=True
            )
            path = f"$.{RUNNER_PROCESS_CREW}"
            self._run(
                "UPDATE runners SET last_seen_at = ?, info_json = CASE"
                " WHEN json_type(info_json, ?) = 'text'"
                " THEN json_set(?, ?, json_extract(info_json, ?)) ELSE ? END WHERE id = ?",
                (self.clock(), path, body, path, path, body, runner_id),
            )

    def dedicate_runner(self, runner_id: str, crew_id: str) -> bool:
        """Reserve the runner for ``crew_id`` for good; False when it serves another Crew."""
        path = f"$.{RUNNER_PROCESS_CREW}"
        return (
            self._run(
                "UPDATE runners SET info_json = json_set(info_json, ?, ?) WHERE id = ?"
                " AND (json_type(info_json, ?) IS NULL OR json_extract(info_json, ?) = ?)",
                (path, crew_id, runner_id, path, path, crew_id),
            )
            > 0
        )

    def runner_crews(self) -> dict[str, set[str]]:
        """The Crews placed on each runner, in any state: a stopped one keeps its data there."""
        rows = self._all(
            "SELECT json_extract(sandbox_json, '$.runner_id') AS runner_id, id FROM crews"
            " WHERE json_type(sandbox_json, '$.runner_id') = 'text'"
        )
        out: dict[str, set[str]] = {}
        for row in rows:
            out.setdefault(str(row["runner_id"]), set()).add(str(row["id"]))
        return out

    def delete_runner(self, runner_id: str) -> bool:
        return self._run("DELETE FROM runners WHERE id = ?", (runner_id,)) > 0

    def runner_load(self) -> dict[str, int]:
        """Crews each runner holds now: placed there and not stopped."""
        rows = self._all(
            "SELECT json_extract(sandbox_json, '$.runner_id') AS runner_id, COUNT(*) AS n"
            " FROM crews WHERE state != 'stopped'"
            " AND json_type(sandbox_json, '$.runner_id') = 'text' GROUP BY 1"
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
            cursor = db.execute(
                "INSERT INTO runner_work (runner_id, crew_id, action, payload_json, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (runner_id, crew_id, action, json.dumps(payload, sort_keys=True), self.clock()),
            )
            work_id = int(cursor.lastrowid or 0)
        return work_id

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

    # -- leader leases ---------------------------------------------------------------
    def hold_leader(self, name: str, holder: str, ttl: float) -> bool:
        """Take or keep the lease ``name`` for ``holder``; ``False`` while another holds it.

        Lets several server processes share one database while only one of them
        runs a loop that must run once (the sandbox reconciler).
        """
        now = self.clock()
        with self._tx() as db:
            row = db.execute(
                "SELECT holder, expires_at FROM leader_leases WHERE name = ?", (name,)
            ).fetchone()
            if row is not None and row["holder"] != holder and row["expires_at"] > now:
                return False
            db.execute(
                "INSERT INTO leader_leases (name, holder, expires_at) VALUES (?, ?, ?)"
                " ON CONFLICT (name) DO UPDATE SET holder = excluded.holder,"
                " expires_at = excluded.expires_at",
                (name, holder, now + ttl),
            )
        return True

    def release_leader(self, name: str, holder: str) -> None:
        self._run("DELETE FROM leader_leases WHERE name = ? AND holder = ?", (name, holder))

    # -- audit ----------------------------------------------------------------------
    def audit(self, actor: str, action: str, target: str = "", **detail: Any) -> None:
        """Record one access decision. ``detail`` never carries a secret."""
        self._run(
            "INSERT INTO audit (at, actor, action, target, detail_json) VALUES (?, ?, ?, ?, ?)",
            (self.clock(), actor, action, target, json.dumps(detail, sort_keys=True, default=str)),
        )

    def audit_entries(
        self,
        *,
        before_id: int = 0,
        limit: int = 100,
        target: str = "",
        actor: str = "",
        action_prefix: str = "",
    ) -> list[AuditEntry]:
        """A page of the audit log, newest first; ``action_prefix`` is e.g. ``"crew."``."""
        limit = max(1, min(limit, AUDIT_PAGE_MAX))
        clauses: list[str] = []
        args: list[Any] = []
        if before_id:
            clauses.append("id < ?")
            args.append(before_id)
        if target:
            clauses.append("target = ?")
            args.append(target)
        if actor:
            clauses.append("actor = ?")
            args.append(actor)
        if action_prefix:
            clauses.append("substr(action, 1, ?) = ?")
            args.extend((len(action_prefix), action_prefix))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self._all(f"SELECT * FROM audit{where} ORDER BY id DESC LIMIT ?", (*args, limit))
        return [
            AuditEntry(
                r["id"], r["at"], r["actor"], r["action"], r["target"], _loads(r["detail_json"], {})
            )
            for r in rows
        ]

    # -- upkeep ---------------------------------------------------------------------
    def prune(self, batch: int = PRUNE_BATCH_ROWS) -> bool:
        """Drop expired sessions, tickets, registration tokens and old audit rows.

        Deletes at most ``batch`` rows from each table per call and returns
        whether any table had more, so upkeep calls it again (yielding in
        between) until it returns ``False``.
        """
        now = self.clock()
        expired: tuple[tuple[str, str, tuple[Any, ...]], ...] = (
            ("web_sessions", "expires_at <= ?", (now,)),
            ("viewer_sessions", "expires_at <= ?", (now,)),
            ("tickets", "expires_at <= ?", (now,)),
            ("password_links", "expires_at <= ?", (now,)),
            ("registration_tokens", "expires_at <= ?", (now,)),
            ("api_tokens", "expires_at != 0 AND expires_at <= ?", (now,)),
            ("leases", "expires_at <= ?", (now,)),
            ("audit", "at <= ?", (now - AUDIT_RETENTION_SECONDS,)),
            (
                "runner_work",
                "state IN ('done', 'failed') AND created_at <= ?",
                (now - 7 * 86400,),
            ),
        )
        more = False
        with self._tx() as db:
            for table, where, args in expired:
                deleted = db.execute(
                    f"DELETE FROM {table} WHERE rowid IN"
                    f" (SELECT rowid FROM {table} WHERE {where} LIMIT ?)",
                    (*args, batch),
                ).rowcount
                more = more or deleted >= batch
        return more


class _Transaction:
    """``with store._tx() as db``: one ``BEGIN IMMEDIATE`` under the store's lock."""

    def __init__(self, store: Store) -> None:
        self._store = store

    def __enter__(self) -> sqlite3.Connection:
        self._store._lock.acquire()
        try:
            self._store._db.execute("BEGIN IMMEDIATE")
        except BaseException:
            self._store._lock.release()
            raise
        return self._store._db

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            if exc_type is None:
                self._store._db.execute("COMMIT")
            else:
                self._store._db.execute("ROLLBACK")
        finally:
            self._store._lock.release()
