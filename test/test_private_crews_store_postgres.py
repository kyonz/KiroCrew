"""The server's records on PostgreSQL (``private_crews.store_engine.PostgresEngine``).

The SQL translation is checked everywhere. The records themselves need a
database: set ``KIROCREW_TEST_POSTGRES_URL`` to a ``postgresql://`` URL to run
them; each test works in a schema of its own and drops it after.
"""

from __future__ import annotations

import os
import threading
import uuid
from pathlib import Path
from typing import Iterator

import pytest

from kiro_crew.private_crews.store import Store
from kiro_crew.private_crews.store_engine import PostgresEngine, postgres_ddl, postgres_sql

URL = os.environ.get("KIROCREW_TEST_POSTGRES_URL", "")
needs_postgres = pytest.mark.skipif(not URL, reason="KIROCREW_TEST_POSTGRES_URL is not set")


def test_placeholders_and_a_literal_percent_are_translated() -> None:
    assert postgres_sql("SELECT * FROM t WHERE a = ? AND b LIKE ?") == (
        "SELECT * FROM t WHERE a = %s AND b ILIKE %s"
    )
    # A ``?`` or ``%`` inside a quoted literal is text, not a placeholder.
    assert postgres_sql("SELECT '?', 'a%b' WHERE x = ? AND y % 2 = 0") == (
        "SELECT '?', 'a%%b' WHERE x = %s AND y %% 2 = 0"
    )


def test_column_types_are_widened() -> None:
    ddl = postgres_ddl("CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, n INTEGER, at REAL);")
    assert ddl == "CREATE TABLE t (id BIGSERIAL PRIMARY KEY, n BIGINT, at DOUBLE PRECISION);"


def test_a_schema_name_is_checked() -> None:
    with pytest.raises(ValueError):
        PostgresEngine("postgresql://127.0.0.1/x", schema="x; DROP TABLE y", connect=object)


@pytest.fixture
def schema() -> Iterator[str]:
    name = "t_" + uuid.uuid4().hex[:20]
    yield name
    import psycopg

    with psycopg.connect(URL, autocommit=True) as db:
        db.execute(f'DROP SCHEMA IF EXISTS "{name}" CASCADE')


def _open(tmp_path: Path, schema: str) -> Store:
    return Store.open(tmp_path, database_url=URL, database_schema=schema)


@needs_postgres
def test_two_replicas_share_the_records(tmp_path: Path, schema: str) -> None:
    a = _open(tmp_path / "a", schema)
    b = _open(tmp_path / "b", schema)
    try:
        assert a.shared and b.shared
        member = a.upsert_member(
            provider="okta",
            issuer="https://example.okta.com",
            subject="ada",
            email="ada@example.com",
            email_verified=True,
            name="Ada",
            groups=("eng",),
            make_admin=False,
        )
        crew = a.create_crew(name="c", owner_id=member.id, profile_id="std", max_per_owner=5)
        seen = b.crew(crew.id)
        assert seen is not None and seen.owner_id == member.id
        b.update_crew(crew.id, next_wake_at=123.0, idle_stopped=True)
        again = a.crew(crew.id)
        assert again is not None and again.next_wake_at == 123.0 and again.idle_stopped
        assert [m.id for m in b.members_by_email("ADA@example.com")] == [member.id]
    finally:
        a.close()
        b.close()


@needs_postgres
def test_a_reopened_database_is_not_migrated_twice(tmp_path: Path, schema: str) -> None:
    _open(tmp_path, schema).close()
    store = _open(tmp_path, schema)
    try:
        store.bump_signal("settings")
        assert store.signal("settings") == 1
    finally:
        store.close()


@needs_postgres
def test_transactions_from_many_threads_serialize(tmp_path: Path, schema: str) -> None:
    store = _open(tmp_path, schema)
    try:

        def bump() -> None:
            for _ in range(20):
                store.bump_signal("n")

        threads = [threading.Thread(target=bump) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        assert store.signal("n") == 160
    finally:
        store.close()
