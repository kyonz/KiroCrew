"""Where the store's statements run: one SQLite file, or a shared PostgreSQL database.

:class:`~kiro_crew.private_crews.store.Store` writes its SQL once, in the dialect
both engines read (``?`` placeholders, ``ON CONFLICT ... DO UPDATE``/``DO NOTHING``,
no ``rowid``), and hands it to an engine:

* :class:`SqliteEngine` -- the file under the server home, one connection under
  one lock, every statement inline on the event loop (the store module says why).
  One process serves it: the single-node deployment.
* :class:`PostgresEngine` -- a database every replica of a horizontally scaled
  server shares (``cluster.database_url``). Each thread holds its own connection,
  and :meth:`Store.call <kiro_crew.private_crews.store.Store.call>` runs a method
  on the engine's bounded thread pool, so a network round trip never holds the
  event loop. Statements are translated once per text (:func:`postgres_sql`):
  ``?`` becomes ``%s``, a literal ``%`` is doubled, ``LIKE`` becomes ``ILIKE``
  (SQLite's ``LIKE`` ignores ASCII case), and a schema step's column types are
  widened (:func:`postgres_ddl`).

Atomicity. In SQLite a ``with store._tx()`` block is one ``BEGIN IMMEDIATE``:
one writer at a time, which is what makes a check and the write it guards (a
lease another instance holds, a single-use ticket) one step. PostgreSQL keeps that
contract with a transaction-scoped advisory lock (:data:`TX_LOCK_KEY`) taken first
in every such block, so a check-then-write is still serialized across every
replica, while a single statement outside a block commits on its own as before.
Migrations take their own advisory lock (:data:`MIGRATE_LOCK_KEY`), so replicas
that start together take each step once.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterator, Optional, Protocol, Sequence, TypeVar

T = TypeVar("T")

#: The advisory lock every multi-statement write transaction takes in PostgreSQL.
TX_LOCK_KEY = 0x4B435043_01  # "KCPC" 1
#: The advisory lock schema migrations take.
MIGRATE_LOCK_KEY = 0x4B435043_02
#: Threads (and so connections) one replica runs PostgreSQL calls on.
POSTGRES_POOL_SIZE = 16
#: How long a PostgreSQL statement may wait for a row or advisory lock before it
#: gives up as busy (``503 busy`` on a request).
POSTGRES_LOCK_TIMEOUT_MS = 5000
#: The SQLSTATEs that mean "another transaction held what this one needed".
_PG_BUSY_STATES = frozenset({"55P03", "40001", "40P01", "57014"})
_IDENT_RE = re.compile(r"[a-z_][a-z0-9_]{0,62}")


class Cursor(Protocol):
    @property
    def rowcount(self) -> int: ...

    def fetchone(self) -> Any: ...

    def fetchall(self) -> list[Any]: ...


class Connection(Protocol):
    """What a ``with store._tx() as db`` block gets."""

    def execute(self, sql: str, args: Sequence[Any] = (), /) -> Any: ...

    def executemany(self, sql: str, rows: Any, /) -> Any: ...


class Engine(Protocol):
    #: ``True`` when :meth:`Store.call` runs a method right on the event loop.
    inline: bool
    #: ``True`` when several server processes share these records (cluster mode).
    shared: bool

    def execute(self, sql: str, args: Sequence[Any] = ()) -> Cursor: ...

    def transaction(self) -> contextlib.AbstractContextManager[Connection]: ...

    def insert_id(self, db: Connection, sql: str, args: Sequence[Any]) -> int: ...

    def json_text(self, column: str, key: str) -> str: ...

    def migrate(self, steps: Sequence[str], label: str) -> None: ...

    def is_busy(self, exc: BaseException) -> bool: ...

    async def call(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T: ...

    def close(self) -> None: ...


def _check_json_path(column: str, key: str) -> None:
    # Both are written into SQL text, so only the store's own names are allowed.
    if not (_IDENT_RE.fullmatch(column) and _IDENT_RE.fullmatch(key)):
        raise ValueError("a JSON column and key are plain lower-case names")


class StoreSchemaError(Exception):
    """The database's schema is newer than this server, or unreadable."""


# -- SQLite ------------------------------------------------------------------------------


class SqliteEngine:
    """One SQLite connection under one re-entrant lock; see the module docstring."""

    inline = True
    shared = False

    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db
        self.lock = threading.RLock()

    def execute(self, sql: str, args: Sequence[Any] = ()) -> Cursor:
        with self.lock:
            return self.db.execute(sql, tuple(args))

    @contextlib.contextmanager
    def transaction(self) -> Iterator[Connection]:
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            self.db.execute("COMMIT")

    def insert_id(self, db: Connection, sql: str, args: Sequence[Any]) -> int:
        cursor: Any = db.execute(sql, tuple(args))
        return int(cursor.lastrowid or 0)

    def json_text(self, column: str, key: str) -> str:
        _check_json_path(column, key)
        return (
            f"(CASE WHEN json_type({column}, '$.{key}') = 'text'"
            f" THEN json_extract({column}, '$.{key}') END)"
        )

    def migrate(self, steps: Sequence[str], label: str) -> None:
        db = self.db
        with self.lock:
            db.execute(
                "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            current = _schema_version(
                db.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone(), steps, label
            )
            for version, script in enumerate(steps[current:], start=current + 1):
                # executescript commits before it runs, so the step names its own
                # transaction and the version moves with the tables it describes.
                try:
                    db.executescript(
                        "BEGIN IMMEDIATE;\n"
                        + script
                        + "\nINSERT INTO meta (key, value)"
                        + f" VALUES ('schema', '{version}') ON CONFLICT (key) DO UPDATE"
                        + " SET value = excluded.value;\nCOMMIT;"
                    )
                except sqlite3.Error:
                    if db.in_transaction:
                        db.execute("ROLLBACK")
                    raise

    def is_busy(self, exc: BaseException) -> bool:
        if not isinstance(exc, sqlite3.OperationalError):
            return False
        # The primary code is the low byte of an extended one (SQLITE_BUSY_SNAPSHOT).
        return exc.sqlite_errorcode & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)

    async def call(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        return fn(*args, **kwargs)

    def close(self) -> None:
        with self.lock:
            self.db.close()


def _schema_version(row: Any, steps: Sequence[str], label: str) -> int:
    if row is None:
        return 0
    value = str(row[0])
    if not value.isdigit() or int(value) > len(steps):
        raise StoreSchemaError(f"{label} has an unknown schema {value}")
    return int(value)


# -- PostgreSQL --------------------------------------------------------------------------


class _Row(tuple):  # type: ignore[type-arg]
    """A result row read by position or by column name, like ``sqlite3.Row``."""

    __slots__ = ()
    _names: dict[str, int]

    def __getitem__(self, key: Any) -> Any:  # type: ignore[override]
        if isinstance(key, str):
            return tuple.__getitem__(self, self._names[key])
        return tuple.__getitem__(self, key)

    def keys(self) -> list[str]:
        return list(self._names)


def _row_factory(cursor: Any) -> Callable[[Sequence[Any]], _Row]:
    description = cursor.description or ()
    names = {col.name: i for i, col in enumerate(description)}
    row_type = type("Row", (_Row,), {"__slots__": (), "_names": names})

    def make(values: Sequence[Any]) -> _Row:
        return row_type(values)  # type: ignore[no-any-return]

    return make


@functools.lru_cache(maxsize=4096)
def postgres_sql(sql: str) -> str:
    """``sql`` as PostgreSQL reads it: placeholders, a literal ``%``, ``LIKE``."""
    out: list[str] = []
    quote = ""
    for ch in sql:
        if quote:
            out.append("%%" if ch == "%" else ch)
            if ch == quote:
                quote = ""
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
        elif ch == "?":
            out.append("%s")
        elif ch == "%":
            out.append("%%")
        else:
            out.append(ch)
    return re.sub(r"\bLIKE\b", "ILIKE", "".join(out))


def postgres_ddl(script: str) -> str:
    """A schema step as PostgreSQL reads it: SQLite's column types widened."""
    script = re.sub(r"\bINTEGER PRIMARY KEY AUTOINCREMENT\b", "BIGSERIAL PRIMARY KEY", script)
    script = re.sub(r"\bREAL\b", "DOUBLE PRECISION", script)
    return re.sub(r"\bINTEGER\b", "BIGINT", script)


def _adapt(args: Sequence[Any]) -> tuple[Any, ...]:
    # SQLite stores a bool as 0/1 in an INTEGER column; PostgreSQL refuses one there.
    return tuple(int(a) if isinstance(a, bool) else a for a in args)


class _PgConnection:
    """One psycopg connection, reading the store's SQL; what a transaction yields."""

    def __init__(self, raw: Any) -> None:
        self.raw = raw

    def execute(self, sql: str, args: Sequence[Any] = ()) -> Any:
        return self.raw.execute(postgres_sql(sql), _adapt(args), prepare=False)

    def executemany(self, sql: str, rows: Sequence[Sequence[Any]]) -> Any:
        with self.raw.cursor() as cursor:
            cursor.executemany(postgres_sql(sql), [_adapt(r) for r in rows])
            return cursor


class PostgresEngine:
    """A connection per thread to one shared database; see the module docstring."""

    inline = False
    shared = True

    def __init__(
        self,
        url: str,
        *,
        schema: str = "",
        pool_size: int = POSTGRES_POOL_SIZE,
        connect: Optional[Callable[..., Any]] = None,
    ) -> None:
        if schema and not _IDENT_RE.fullmatch(schema):
            raise ValueError("a database schema name is lower-case letters, digits and _")
        if connect is None:
            try:
                import psycopg
            except ImportError as exc:  # pragma: no cover - the extra is documented
                raise RuntimeError(
                    "a PostgreSQL database needs the private-crews-cluster extra:"
                    " pip install 'psycopg[binary]>=3.2,<4'"
                ) from exc
            connect = psycopg.connect
        self._url = url
        self._schema = schema
        self._connect = connect
        self._local = threading.local()
        self._all: list[Any] = []
        self._all_lock = threading.Lock()
        self._closed = False
        self._pool = ThreadPoolExecutor(max_workers=pool_size, thread_name_prefix="pcs-db")

    def __repr__(self) -> str:
        return f"<PostgresEngine schema={self._schema or 'public'!r}>"

    # -- connections -----------------------------------------------------------------
    def _conn(self) -> _PgConnection:
        conn: Optional[_PgConnection] = getattr(self._local, "conn", None)
        if conn is not None and not conn.raw.closed:
            return conn
        if self._closed:
            raise RuntimeError("the store is closed")
        raw = self._connect(self._url, autocommit=True, row_factory=_row_factory)
        raw.execute(f"SET lock_timeout = {POSTGRES_LOCK_TIMEOUT_MS}")
        if self._schema:
            raw.execute(f'CREATE SCHEMA IF NOT EXISTS "{self._schema}"')
            raw.execute(f'SET search_path TO "{self._schema}"')
        conn = _PgConnection(raw)
        self._local.conn = conn
        self._local.depth = 0
        with self._all_lock:
            self._all.append(raw)
        return conn

    def execute(self, sql: str, args: Sequence[Any] = ()) -> Any:
        return self._conn().execute(sql, args)

    @contextlib.contextmanager
    def transaction(self) -> Iterator[Connection]:
        conn = self._conn()
        depth = getattr(self._local, "depth", 0)
        if depth:
            # Already inside this thread's transaction: one atomic step, as in SQLite.
            self._local.depth = depth + 1
            try:
                yield conn
            finally:
                self._local.depth = depth
            return
        self._local.depth = 1
        try:
            with conn.raw.transaction():
                conn.execute("SELECT pg_advisory_xact_lock(?)", (TX_LOCK_KEY,))
                yield conn
        finally:
            self._local.depth = 0

    def insert_id(self, db: Connection, sql: str, args: Sequence[Any]) -> int:
        row = db.execute(sql + " RETURNING id", args).fetchone()
        return int(row[0]) if row is not None else 0

    def json_text(self, column: str, key: str) -> str:
        _check_json_path(column, key)
        return (
            f"(CASE WHEN jsonb_typeof({column}::jsonb -> '{key}') = 'string'"
            f" THEN {column}::jsonb ->> '{key}' END)"
        )

    def migrate(self, steps: Sequence[str], label: str) -> None:
        conn = self._conn()
        with conn.raw.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(?)", (MIGRATE_LOCK_KEY,))
            conn.execute(
                "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            current = _schema_version(
                conn.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone(), steps, label
            )
            for version, script in enumerate(steps[current:], start=current + 1):
                conn.raw.execute(postgres_ddl(script))
                conn.execute(
                    "INSERT INTO meta (key, value) VALUES ('schema', ?)"
                    " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                    (str(version),),
                )

    def is_busy(self, exc: BaseException) -> bool:
        state = getattr(exc, "sqlstate", None)
        return isinstance(state, str) and state in _PG_BUSY_STATES

    async def call(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._pool, functools.partial(fn, *args, **kwargs))

    def close(self) -> None:
        self._closed = True
        self._pool.shutdown(wait=True, cancel_futures=True)
        with self._all_lock:
            raws, self._all = self._all, []
        for raw in raws:
            with contextlib.suppress(Exception):
                raw.close()
