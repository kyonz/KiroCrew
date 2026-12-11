"""Runner pools: the catalog, the lease ledger, the planner and the orchestrator."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from kiro_crew.coder.session_launch import SessionEnvironmentChoices
from kiro_crew.runner_pools import catalog as cat
from kiro_crew.runner_pools import ledger as led
from kiro_crew.runner_pools import orchestrator as orch
from kiro_crew.runner_pools.planner import (
    STEP_NOT_MEMBER,
    STEP_PERSON_CAP,
    STEP_PLACED,
    STEP_POOL_FULL,
    STEP_POOL_MISSING,
    STEP_SPILL,
    plan,
)


@pytest.fixture(autouse=True)
def _developer_flag_on(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_DEV_MODE", "1")


@pytest.fixture(autouse=True)
def _no_held_leases():
    orch.reset_for_tests()
    yield
    orch.reset_for_tests()


def _pool(pool_id="fast", runners=(("a", 1), ("b", 1)), **extra):
    return {
        "id": pool_id,
        "name": pool_id.title(),
        "runners": [{"profile": p, "capacity": c} for p, c in runners],
        **extra,
    }


def _profile(profile_id="team", rules=({"pool": "fast"},), **extra):
    return {"id": profile_id, "name": profile_id.title(), "rules": list(rules), **extra}


def _catalog(pools, profiles, default=""):
    return cat.validate_catalog({"pools": pools, "profiles": profiles, "default_profile": default})


def _state(*leases, cursors=None):
    state = led.LedgerState(leases={}, cursors=dict(cursors or {}))
    for index, (pool, runner, person) in enumerate(leases):
        key = f"s{index}"
        state.leases[key] = led.Lease(
            owner_key=key,
            pool=pool,
            runner=runner,
            person=person,
            profile="team",
            holders=(key,),
            acquired_at=float(index),
            renewed_at=float(index),
            host=led._HOST,
            pid=0,
            boot=led._BOOT,
        )
    return state


# -- catalog ------------------------------------------------------------------


def test_the_catalog_refuses_what_a_placement_could_not_honour():
    with pytest.raises(cat.RunnerCatalogError, match="names no saved pool"):
        _catalog([_pool()], [_profile(rules=[{"pool": "gone"}])])
    with pytest.raises(cat.RunnerCatalogError, match="strategy must be one of"):
        _catalog([_pool()], [_profile(rules=[{"pool": "fast", "strategy": "fastest"}])])
    with pytest.raises(cat.RunnerCatalogError, match="listed twice"):
        _catalog([_pool(runners=(("a", 1), ("a", 2)))], [])
    with pytest.raises(cat.RunnerCatalogError, match="capacity must be a whole number"):
        _catalog([_pool(runners=(("a", 0),))], [])
    with pytest.raises(cat.RunnerCatalogError, match="wait_secs must be above 0"):
        _catalog([_pool()], [_profile(when_full="wait")])
    with pytest.raises(cat.RunnerCatalogError, match="must name a shared runner profile"):
        _catalog([_pool()], [_profile(owner="p_alice")], default="team")
    with pytest.raises(cat.RunnerCatalogError, match="unknown key"):
        _catalog([{**_pool(), "token": "x"}], [])
    with pytest.raises(cat.RunnerCatalogError, match="names no saved Session Environment"):
        cat.validate_catalog({"pools": [_pool()]}, environment_ids={"a"})


def test_a_lenient_load_keeps_every_valid_entry_and_drops_a_dangling_default():
    raw = {
        "pools": [_pool(), {"id": "bad"}],
        "profiles": [_profile(), _profile("mine", owner="p_alice"), {"id": 3}],
        "default_profile": "mine",
    }
    loaded = cat.load_catalog(raw)
    assert [p.id for p in loaded.pools] == ["fast"]
    assert [p.id for p in loaded.profiles] == ["team", "mine"]
    # A personal profile is never everyone's default.
    assert loaded.default_profile == ""
    assert [p.id for p in loaded.profiles_for("p_bob")] == ["team"]
    assert [p.id for p in loaded.profiles_for("p_alice")] == ["team", "mine"]


def test_the_store_holds_only_new_references_to_the_saved_environments(tmp_path):
    store = cat.RunnerCatalogStore(cat.catalog_path(tmp_path))
    saved = store.update(lambda c: _catalog([_pool()], [_profile()]), {"a", "b"})
    assert saved.pool("fast").capacity == 2
    # Environment "b" is removed from Settings later: an unrelated save still works.
    store.update(
        lambda c: cat.RunnerCatalog(pools=c.pools, profiles=c.profiles, default_profile="team"),
        {"a"},
    )
    assert store.load().default_profile == "team"
    # A NEW reference to an unsaved environment is refused.
    with pytest.raises(cat.RunnerCatalogError, match="names no saved Session Environment"):
        store.update(lambda c: _catalog([_pool(), _pool("slow", runners=(("z", 1),))], []), {"a"})
    # A new runner profile may not reuse an environment profile's id.
    with pytest.raises(cat.RunnerCatalogError, match="already the id of a Session Environment"):
        store.update(
            lambda c: cat.RunnerCatalog(
                pools=c.pools, profiles=(*c.profiles, cat.validate_profile(_profile("a")))
            ),
            {"a", "b"},
        )
    on_disk = json.loads(cat.catalog_path(tmp_path).read_text())
    assert on_disk["version"] == cat.CATALOG_VERSION


# -- planner ------------------------------------------------------------------


def test_least_loaded_balances_and_first_free_fills_in_order():
    catalog = _catalog([_pool(runners=(("a", 2), ("b", 2)))], [_profile()])
    profile = catalog.profile("team")
    one_on_a = _state(("fast", "a", "p_x"))
    assert plan(profile, catalog, one_on_a, "p_me", {"a", "b"}).runner == "b"
    first_free = cat.validate_profile(_profile(rules=[{"pool": "fast", "strategy": "first_free"}]))
    assert plan(first_free, catalog, one_on_a, "p_me", {"a", "b"}).runner == "a"


def test_a_busy_pool_spills_to_the_next_rule():
    """'If this one is in use, use that one instead.'"""
    catalog = _catalog(
        [_pool("gpu", runners=(("g", 1),)), _pool("cpu", runners=(("c", 4),))],
        [_profile(rules=[{"pool": "gpu"}, {"pool": "cpu"}])],
    )
    profile = catalog.profile("team")
    free = plan(profile, catalog, _state(), "p_me", {"g", "c"})
    assert (free.pool, free.runner) == ("gpu", "g")
    busy = plan(profile, catalog, _state(("gpu", "g", "p_x")), "p_me", {"g", "c"})
    assert (busy.pool, busy.runner, busy.rule) == ("cpu", "c", 1)
    assert [s.outcome for s in busy.steps] == [STEP_POOL_FULL, STEP_PLACED]


def test_spill_at_moves_on_before_a_pool_is_full():
    catalog = _catalog(
        [_pool("home", runners=(("h", 4),)), _pool("burst", runners=(("x", 4),))],
        [_profile(rules=[{"pool": "home", "spill_at": 50}, {"pool": "burst"}])],
    )
    profile = catalog.profile("team")
    one = _state(("home", "h", "p_x"))
    assert plan(profile, catalog, one, "p_me", {"h", "x"}).pool == "home"
    two = _state(("home", "h", "p_x"), ("home", "h", "p_y"))
    result = plan(profile, catalog, two, "p_me", {"h", "x"})
    assert result.pool == "burst"
    assert result.steps[0].outcome == STEP_SPILL


def test_members_and_the_per_person_cap_are_per_pool():
    catalog = _catalog(
        [
            _pool("private", runners=(("p", 4),), members=["p_alice"]),
            _pool("shared", runners=(("s", 4),), max_per_person=1),
        ],
        [_profile(rules=[{"pool": "private"}, {"pool": "shared"}])],
    )
    profile = catalog.profile("team")
    assert plan(profile, catalog, _state(), "p_alice", {"p", "s"}).pool == "private"
    bob = plan(profile, catalog, _state(), "p_bob", {"p", "s"})
    assert bob.pool == "shared" and bob.steps[0].outcome == STEP_NOT_MEMBER
    capped = plan(profile, catalog, _state(("shared", "s", "p_bob")), "p_bob", {"p", "s"})
    assert not capped.placed
    assert [s.outcome for s in capped.steps] == [STEP_NOT_MEMBER, STEP_PERSON_CAP]


def test_round_robin_advances_its_cursor_and_skips_a_full_runner():
    catalog = _catalog(
        [_pool(runners=(("a", 1), ("b", 1), ("c", 1)))],
        [_profile(rules=[{"pool": "fast", "strategy": "round_robin"}])],
    )
    profile = catalog.profile("team")
    first = plan(profile, catalog, _state(), "p", {"a", "b", "c"})
    assert (first.runner, first.cursor) == ("a", 0)
    after_a = _state(cursors={"fast": 0})
    assert plan(profile, catalog, after_a, "p", {"a", "b", "c"}).runner == "b"
    b_busy = _state(("fast", "b", "p_x"), cursors={"fast": 0})
    assert plan(profile, catalog, b_busy, "p", {"a", "b", "c"}).runner == "c"


def test_weighted_picks_by_weight_times_free_slots():
    catalog = _catalog(
        [
            {
                "id": "fast",
                "name": "Fast",
                "runners": [
                    {"profile": "a", "capacity": 1, "weight": 1},
                    {"profile": "b", "capacity": 1, "weight": 3},
                ],
            }
        ],
        [_profile(rules=[{"pool": "fast", "strategy": "weighted"}])],
    )
    profile = catalog.profile("team")
    # Total weight 4: [0, 1) is a, [1, 4) is b.
    assert plan(profile, catalog, _state(), "p", {"a", "b"}, rng=lambda: 0.1).runner == "a"
    assert plan(profile, catalog, _state(), "p", {"a", "b"}, rng=lambda: 0.5).runner == "b"


def test_a_missing_pool_and_an_unsaved_environment_are_skipped_with_a_reason():
    raw = {"pools": [_pool()], "profiles": [_profile(rules=[{"pool": "gone"}, {"pool": "fast"}])]}
    catalog = cat.load_catalog({**raw, "profiles": raw["profiles"]})
    # The strict validator refuses this; a hand-edited file can still hold it.
    catalog = cat.RunnerCatalog(
        pools=catalog.pools,
        profiles=(
            cat.RunnerProfile(
                id="team",
                name="Team",
                rules=(cat.PlacementRule(pool="gone"), cat.PlacementRule(pool="fast")),
            ),
        ),
    )
    result = plan(catalog.profile("team"), catalog, _state(), "p", {"b"})
    assert result.steps[0].outcome == STEP_POOL_MISSING
    assert result.runner == "b"


# -- ledger -------------------------------------------------------------------


def test_a_lease_ends_with_its_last_holder(tmp_path):
    ledger = led.LeaseLedger(led.ledger_path(tmp_path))
    with ledger.transaction() as state:
        state.leases["root"] = ledger.new_lease("root", "fast", "a", "p", "team", "root")
    assert ledger.join("root", "child").holders == ("root", "child")
    assert ledger.release("root") == []
    assert ledger.snapshot().load_of("fast", "a") == 1
    ended = ledger.release("child")
    assert [lease.owner_key for lease in ended] == ["root"]
    assert ledger.snapshot().leases == {}


def test_a_lease_of_a_gone_process_or_an_expired_host_is_swept(tmp_path, monkeypatch):
    now = {"t": 10_000.0}
    ledger = led.LeaseLedger(led.ledger_path(tmp_path), clock=lambda: now["t"])
    with ledger.transaction() as state:
        mine = ledger.new_lease("mine", "fast", "a", "p", "team", "mine")
        state.leases["mine"] = mine
        state.leases["dead"] = led._replace(mine, owner_key="dead", boot="old", pid=424242)
        state.leases["far"] = led._replace(mine, owner_key="far", host="other-host", boot="x")
    monkeypatch.setattr(led, "pid_exists", lambda pid: False)
    assert set(ledger.snapshot().leases) == {"mine", "far"}
    now["t"] += led.FOREIGN_LEASE_TTL_SECS + 1
    assert set(ledger.snapshot().leases) == {"mine"}


def test_an_unreadable_ledger_frees_capacity_rather_than_blocking(tmp_path):
    path = led.ledger_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    assert led.LeaseLedger(path).snapshot().leases == {}


# -- orchestrator -------------------------------------------------------------


def _section(*coder_ids):
    return SimpleNamespace(
        coder_url="https://c.example.com",
        profiles=[SimpleNamespace(id=i) for i in coder_ids],
        sprites_profiles=[],
        boxd_profiles=[],
    )


@pytest.fixture
def home(tmp_path, monkeypatch):
    from kiro_crew.config import paths

    monkeypatch.setattr(paths, "data_home", lambda: tmp_path)
    return tmp_path


def _save(home, pools, profiles, default=""):
    cat.RunnerCatalogStore(cat.catalog_path(home)).update(
        lambda _c: _catalog(pools, profiles, default)
    )


def _choices(home):
    return SessionEnvironmentChoices(home / "coder" / "session-choices.json")


def test_placing_a_chat_pins_its_row_to_the_runner_and_takes_a_lease(home):
    _save(home, [_pool(runners=(("a", 1), ("b", 1)))], [_profile()])
    choices = _choices(home)
    choices.set("chat-1", "team", orch.RUNNER_PROFILE_PROVIDER_ID, placement={"person": "p_me"})
    assert choices.resolve_choice("chat-1") == ("team", "chat-1", "runner_profile")

    runner, provider = asyncio.run(
        orch.place_session(home, _section("a", "b"), choices, "chat-1", "team", "p_me")
    )
    assert (runner, provider) == ("a", "coder")
    assert choices.resolve_choice("chat-1") == ("a", "chat-1", "coder")
    assert choices.placement("chat-1") == {
        "pool": "fast",
        "runner_profile": "team",
        "person": "p_me",
    }
    assert orch.ledger_for(home).snapshot().load_of("fast", "a") == 1

    # The second chat goes to the other runner; the third finds both busy.
    choices.set("chat-2", "team", orch.RUNNER_PROFILE_PROVIDER_ID)
    assert asyncio.run(
        orch.place_session(home, _section("a", "b"), choices, "chat-2", "team", "p_you")
    ) == ("b", "coder")
    with pytest.raises(orch.RunnerUnavailable, match="every runner of pool fast is busy"):
        asyncio.run(orch.place_session(home, _section("a", "b"), choices, "chat-3", "team", "p"))

    # The first runtime ends: its lease goes, and the next chat takes runner a.
    orch.release_session("chat-1")
    assert asyncio.run(
        orch.place_session(home, _section("a", "b"), choices, "chat-3", "team", "p")
    ) == ("a", "coder")


def test_a_waiting_profile_waits_for_a_free_runner_then_refuses(home):
    _save(home, [_pool(runners=(("a", 1),))], [_profile(when_full="wait", wait_secs=6)])
    choices = _choices(home)
    asyncio.run(orch.place_session(home, _section("a"), choices, "chat-1", "team", "p"))
    clock = {"t": 0.0}
    slept: list[float] = []

    async def sleep(secs):
        slept.append(secs)
        clock["t"] += secs

    with pytest.raises(orch.RunnerUnavailable, match="busy"):
        asyncio.run(
            orch.place_session(
                home,
                _section("a"),
                choices,
                "chat-2",
                "team",
                "p",
                clock=lambda: clock["t"],
                sleep=sleep,
            )
        )
    assert slept == [2.0, 2.0, 2.0]

    async def free_then_sleep(secs):
        # Another runtime ended while this start waited.
        await asyncio.to_thread(orch.ledger_for(home).release, "chat-1")
        clock["t"] += secs

    assert asyncio.run(
        orch.place_session(
            home,
            _section("a"),
            choices,
            "chat-2",
            "team",
            "p",
            clock=lambda: clock["t"],
            sleep=free_then_sleep,
        )
    ) == ("a", "coder")


def test_a_placed_chat_restarts_only_on_its_own_runner(home):
    _save(home, [_pool(runners=(("a", 1), ("b", 1)))], [_profile()])
    choices = _choices(home)
    asyncio.run(orch.place_session(home, _section("a", "b"), choices, "chat-1", "team", "p"))
    orch.release_session("chat-1")
    # Someone else takes runner a while chat-1 is idle.
    asyncio.run(orch.place_session(home, _section("a", "b"), choices, "chat-2", "team", "p"))
    placement = choices.placement("chat-1")
    with pytest.raises(orch.RunnerUnavailable, match="this chat's files are there"):
        asyncio.run(orch.admit_placed_session(home, "chat-1", "chat-1", "a", placement))
    orch.release_session("chat-2")
    asyncio.run(orch.admit_placed_session(home, "chat-1", "chat-1", "a", placement))
    assert orch.ledger_for(home).snapshot().leases["chat-1"].runner == "a"


def test_a_subagent_joins_its_roots_lease(home):
    _save(home, [_pool(runners=(("a", 1),))], [_profile()])
    choices = _choices(home)
    asyncio.run(orch.place_session(home, _section("a"), choices, "root", "team", "p"))
    placement = choices.placement("root")
    asyncio.run(orch.admit_placed_session(home, "child", "root", "a", placement))
    orch.release_session("root")
    # The child still works on the root's workspace: the runner stays taken.
    assert orch.ledger_for(home).snapshot().load_of("fast", "a") == 1
    orch.release_session("child")
    assert orch.ledger_for(home).snapshot().load_of("fast", "a") == 0


def test_someone_elses_personal_profile_is_refused(home):
    _save(home, [_pool()], [_profile(owner="p_alice")])
    with pytest.raises(orch.RunnerUnavailable, match="belongs to someone else"):
        asyncio.run(
            orch.place_session(home, _section("a", "b"), _choices(home), "c", "team", "p_bob")
        )


def test_a_runtime_end_releases_through_the_placement_entry(home):
    """``forget_remote_workspace`` is the one runtime-end hook the lease rides on."""
    from kiro_crew import session_environment as se

    _save(home, [_pool(runners=(("a", 1),))], [_profile()])
    asyncio.run(orch.place_session(home, _section("a"), _choices(home), "chat-1", "team", "p"))
    owner = object()
    se.remember_remote_workspace("chat-1", "A", "/w", owner=owner)
    se.forget_remote_workspace("chat-1", owner=object())  # a replacement runtime's end
    assert orch.ledger_for(home).snapshot().load_of("fast", "a") == 1
    se.forget_remote_workspace("chat-1", owner=owner)
    assert orch.ledger_for(home).snapshot().load_of("fast", "a") == 0


def test_with_the_developer_flag_off_a_runner_row_reads_as_local(home, _floor_monkeypatch):
    choices = _choices(home)
    choices.set("chat-1", "team", orch.RUNNER_PROFILE_PROVIDER_ID)
    _floor_monkeypatch.delenv("KIROCREW_DEV_MODE")
    assert choices.resolve_choice("chat-1") is None


def test_the_choice_row_refuses_an_unknown_placement_key(home):
    with pytest.raises(ValueError, match="placement is invalid"):
        _choices(home).set("c", "a", "coder", placement={"token": "x"})
