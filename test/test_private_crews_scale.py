"""What keeps one Private Shared Crews server fast at thousands of Crews.

Each test pins one property the load harness (``scripts/private_crews_loadtest``)
measured as a bottleneck: store calls run inline, hot lookups use an index and
never a scan, repeated writes are coalesced, upkeep works in bounded batches,
checkpoints leave the event loop, the collector is tuned while serving, and the
reconciler's leader lease admits one process at a time. No test here measures
time.
"""

from __future__ import annotations

import re
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.private_crews import server as server_module
from kiro_crew.private_crews import store as store_module
from kiro_crew.private_crews.relay.hub import RelayHubImpl
from kiro_crew.private_crews.store import Member, Store


class Clock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture()
def clock() -> Clock:
    return Clock()


@pytest.fixture()
def store(tmp_path: Path, clock: Clock):
    store = Store(tmp_path / "state.db", clock=clock)
    yield store
    store.close()


def _member(store: Store, name: str, groups: tuple[str, ...] = ()) -> Member:
    return store.upsert_member(
        provider="okta",
        issuer="https://example.okta.com",
        subject=name,
        email=f"{name}@example.com",
        name=name.title(),
        groups=groups,
        make_admin=False,
    )


def _plan(store: Store, sql: str, args: tuple[Any, ...]) -> str:
    rows = store._all("EXPLAIN QUERY PLAN " + sql, args)
    return " | ".join(str(r["detail"]) for r in rows)


# -- the store runs inline ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_store_call_runs_on_the_event_loops_own_thread(store: Store) -> None:
    here = threading.get_ident()
    assert await store.call(threading.get_ident) == here


# -- hot lookups ------------------------------------------------------------------------


def test_the_crews_a_member_sees_come_from_index_lookups(store: Store) -> None:
    ada, bob, cy = _member(store, "ada"), _member(store, "bob", ("eng",)), _member(store, "cy")
    own = store.create_crew(
        name="b", kind="personal", owner_id=ada.id, profile_id="p", max_per_owner=9
    )
    shared = store.create_crew(
        name="a", kind="team", owner_id=bob.id, profile_id="p", max_per_owner=9
    )
    by_group = store.create_crew(
        name="c", kind="team", owner_id=cy.id, profile_id="p", max_per_owner=9
    )
    hidden = store.create_crew(
        name="d", kind="team", owner_id=cy.id, profile_id="p", max_per_owner=9
    )
    store.add_share(shared.id, "member", ada.id, bob.id)
    store.add_share(shared.id, "group", bob.group_keys[0], bob.id)
    ada = store.upsert_member(
        provider="okta",
        issuer="https://example.okta.com",
        subject="ada",
        email="ada@example.com",
        name="Ada",
        groups=("eng",),
        make_admin=False,
    )
    store.add_share(by_group.id, "group", ada.group_keys[0], cy.id)

    # Owned first, then by name; a Crew shared twice is listed once.
    assert [c.id for c in store.crews_visible_to(ada)] == [own.id, shared.id, by_group.id]
    assert hidden.id not in [c.id for c in store.crews_visible_to(ada)]

    asked: list[tuple[str, tuple[Any, ...]]] = []
    real = store._all

    def spy(sql: str, args: tuple[Any, ...] = ()) -> Any:
        asked.append((sql, args))
        return real(sql, args)

    store._all = spy  # type: ignore[method-assign]
    store.crews_visible_to(ada)
    store._all = real  # type: ignore[method-assign]
    plan = _plan(store, *asked[0])
    # Only the few rows the lookups found are scanned, never a table.
    assert not re.search(r"SCAN (crews|shares|c|s)\b", plan), plan


@pytest.mark.parametrize(
    ("sql", "args"),
    [
        ("SELECT * FROM runner_work WHERE crew_id = ? ORDER BY id DESC LIMIT 20", ("c",)),
        ("DELETE FROM viewer_sessions WHERE member_id = ?", ("m",)),
        ("DELETE FROM web_sessions WHERE member_id = ?", ("m",)),
        ("DELETE FROM tickets WHERE member_id = ?", ("m",)),
        ("SELECT * FROM audit WHERE target = ? ORDER BY id DESC LIMIT 100", ("c",)),
    ],
)
def test_a_lookup_by_crew_member_or_target_uses_an_index(
    store: Store, sql: str, args: tuple[str, ...]
) -> None:
    plan = _plan(store, sql, args)
    assert "USING" in plan and "SCAN" not in plan, plan


def test_runner_load_counts_the_crews_each_runner_holds(store: Store) -> None:
    owner = _member(store, "ada")
    crews = [
        store.create_crew(
            name=str(i), kind="personal", owner_id=owner.id, profile_id="p", max_per_owner=9
        )
        for i in range(4)
    ]
    store.update_crew(
        crews[0].id, state="running", sandbox={"backend": "runner", "runner_id": "r-a"}
    )
    store.update_crew(
        crews[1].id, state="starting", sandbox={"backend": "runner", "runner_id": "r-a"}
    )
    store.update_crew(
        crews[2].id, state="stopped", sandbox={"backend": "runner", "runner_id": "r-b"}
    )
    store.update_crew(crews[3].id, state="running", sandbox={"backend": "kubernetes"})
    assert store.runner_load() == {"r-a": 2}


# -- coalesced writes ---------------------------------------------------------------------


def test_an_api_token_records_its_use_at_most_once_a_minute(store: Store, clock: Clock) -> None:
    ada = _member(store, "ada")
    token, secret = store.create_api_token(ada.id, "script")
    changes = store._db.total_changes
    assert store.member_for_api_token(secret) is not None
    assert store._db.total_changes == changes + 1
    first = store.api_tokens(ada.id)[0].last_used_at
    clock.now += store_module.TOKEN_USE_RECORD_SECONDS - 1
    assert store.member_for_api_token(secret) is not None
    assert store._db.total_changes == changes + 1
    assert store.api_tokens(ada.id)[0].last_used_at == first
    clock.now += 1
    assert store.member_for_api_token(secret) is not None
    assert store.api_tokens(ada.id)[0].last_used_at == clock.now


def test_touches_are_written_together_and_never_move_backward(store: Store, clock: Clock) -> None:
    owner = _member(store, "ada")
    a, b = (
        store.create_crew(
            name=n, kind="personal", owner_id=owner.id, profile_id="p", max_per_owner=9
        )
        for n in "ab"
    )
    store.touch_crews({a.id: clock.now, b.id: clock.now - 5})
    store.touch_crews({a.id: clock.now - 10})
    assert store.crew(a.id).last_activity_at == clock.now  # type: ignore[union-attr]
    assert store.crew(b.id).last_activity_at == clock.now - 5  # type: ignore[union-attr]


class _HubContext:
    def __init__(self, store: Store, clock: Clock) -> None:
        self.store = store
        self.clock = clock


@pytest.mark.asyncio
async def test_the_hub_notes_requests_and_writes_them_in_one_flush(
    store: Store, clock: Clock
) -> None:
    owner = _member(store, "ada")
    a, b = (
        store.create_crew(
            name=n, kind="personal", owner_id=owner.id, profile_id="p", max_per_owner=9
        )
        for n in "ab"
    )
    ticks = [0.0]
    hub = RelayHubImpl(_HubContext(store, clock), monotonic=lambda: ticks[0])  # type: ignore[arg-type]
    hub.touch(a.id)
    clock.now += 1
    hub.touch(a.id)  # inside the interval: the first note stands
    hub.touch(b.id)
    assert store.crew(a.id).last_activity_at == 0  # type: ignore[union-attr]
    changes = store._db.total_changes
    await hub.flush_touches()
    assert store._db.total_changes == changes + 2
    assert store.crew(a.id).last_activity_at == clock.now - 1  # type: ignore[union-attr]
    assert store.crew(b.id).last_activity_at == clock.now  # type: ignore[union-attr]
    await hub.flush_touches()
    assert store._db.total_changes == changes + 2


@pytest.mark.asyncio
async def test_a_failed_flush_keeps_its_touches_for_the_next(
    store: Store, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = _member(store, "ada")
    crew = store.create_crew(
        name="a", kind="personal", owner_id=owner.id, profile_id="p", max_per_owner=9
    )
    hub = RelayHubImpl(_HubContext(store, clock), monotonic=lambda: 0.0)  # type: ignore[arg-type]
    hub.touch(crew.id)
    real = store.touch_crews

    def busy(_pending: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "touch_crews", busy)
    with pytest.raises(sqlite3.OperationalError):
        await hub.flush_touches()
    monkeypatch.setattr(store, "touch_crews", real)
    await hub.flush_touches()
    assert store.crew(crew.id).last_activity_at == clock.now  # type: ignore[union-attr]


# -- upkeep -------------------------------------------------------------------------------


def test_prune_deletes_in_bounded_batches_until_done(store: Store, clock: Clock) -> None:
    ada = _member(store, "ada")
    for _ in range(5):
        store.create_web_session(ada.id, 10)
    keep, _ = store.create_web_session(ada.id, 3600)
    clock.now += 60
    assert store.prune(batch=2) is True
    assert store.prune(batch=2) is True
    assert store.prune(batch=2) is False
    assert store.web_session(keep) is not None
    assert store._one("SELECT COUNT(*) AS n FROM web_sessions")["n"] == 1  # type: ignore[index]


def test_the_checkpointer_takes_checkpoints_off_the_stores_connection(store: Store) -> None:
    store.start_checkpointer(interval=3600)
    checkpointer = store._checkpointer
    assert checkpointer is not None
    assert store._one("PRAGMA wal_autocheckpoint")[0] == 0  # type: ignore[index]
    _member(store, "ada")
    store.stop_checkpointer()
    # Stopping takes a last checkpoint, which folds every frame of the WAL in.
    busy, frames, done = checkpointer.last
    assert checkpointer.passes == 1 and busy == 0 and frames > 0 and done == frames
    autocheckpoint = store._one("PRAGMA wal_autocheckpoint")[0]  # type: ignore[index]
    assert autocheckpoint == store_module.WAL_AUTOCHECKPOINT_PAGES


# -- the reconciler's leader lease ----------------------------------------------------------


def test_one_holder_has_the_leader_lease_until_it_lapses_or_is_released(
    store: Store, clock: Clock
) -> None:
    assert store.hold_leader("loop", "a", 90)
    assert store.hold_leader("loop", "a", 90)
    assert not store.hold_leader("loop", "b", 90)
    clock.now += 91
    assert store.hold_leader("loop", "b", 90)
    assert not store.hold_leader("loop", "a", 90)
    store.release_leader("loop", "b")
    assert store.hold_leader("loop", "a", 90)


def test_serving_freezes_the_start_heap_and_raises_the_young_threshold(monkeypatch) -> None:
    calls: list[Any] = []
    monkeypatch.setattr(server_module.gc, "collect", lambda: calls.append("collect"))
    monkeypatch.setattr(server_module.gc, "freeze", lambda: calls.append("freeze"))
    monkeypatch.setattr(server_module.gc, "set_threshold", lambda *t: calls.append(t))
    server_module.tune_gc()
    assert calls == ["collect", "freeze", server_module.GC_THRESHOLDS]
    assert server_module.GC_THRESHOLDS[0] > 700  # the interpreter's default


def test_serve_tunes_the_collector_before_it_listens(monkeypatch, tmp_path) -> None:
    order: list[str] = []
    monkeypatch.setattr(server_module, "build_context", lambda config: _FakeCtx())
    monkeypatch.setattr(server_module, "build_app", lambda ctx: object())
    monkeypatch.setattr(server_module.setup, "announce", lambda ctx: None)
    monkeypatch.setattr(server_module, "tls_context", lambda config: None)
    monkeypatch.setattr(server_module, "tune_gc", lambda: order.append("tune"))
    monkeypatch.setattr(server_module.web, "run_app", lambda *a, **k: order.append("listen"))
    server_module.serve(_FakeConfig())  # type: ignore[arg-type]
    assert order == ["tune", "listen"]


class _FakeStore:
    def close(self) -> None:
        pass


class _FakeCtx:
    store = _FakeStore()


class _FakeConfig:
    listen_host = "127.0.0.1"
    listen_port = 0
    public_url = "http://localhost"
