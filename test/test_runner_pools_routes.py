"""Runner pool routes, and runner profiles in a chat's environment picker."""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.handlers import runner_pools as routes
from kiro_crew.dashboard.handlers import session_environments as env_handlers
from kiro_crew.runner_pools import orchestrator as orch
from kiro_crew.runner_pools import views


@pytest.fixture(autouse=True)
def _developer_flag_on(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_DEV_MODE", "1")


@pytest.fixture(autouse=True)
def _no_held_leases():
    orch.reset_for_tests()
    yield
    orch.reset_for_tests()


SECTION = SimpleNamespace(
    coder_url="https://c.example.com",
    profiles=[
        SimpleNamespace(id="a", name="A", workdir="/w", template="t"),
        SimpleNamespace(id="b", name="B", workdir="/w", template="t"),
    ],
    sprites_profiles=[],
    boxd_profiles=[],
    default_profile="",
)
POOL = {
    "id": "fast",
    "name": "Fast",
    "runners": [{"profile": "a", "capacity": 1}, {"profile": "b"}],
}


@contextlib.asynccontextmanager
async def _client(tmp_path, monkeypatch):
    from kiro_crew.config import live, loader, paths

    monkeypatch.setattr(paths, "data_home", lambda: tmp_path)
    monkeypatch.setattr(live, "snapshot", lambda: SimpleNamespace(session_environments=SECTION))
    monkeypatch.setattr(
        loader.KiroCrewConfig,
        "load",
        classmethod(lambda cls: SimpleNamespace(session_environments=SECTION)),
    )
    monkeypatch.setattr(
        views, "person_of_request", lambda request: request.headers.get("X-Person", "p_owner")
    )

    async def gate(request, operation):
        return None

    monkeypatch.setattr(routes, "require_owner_dashboard_request", gate)
    monkeypatch.setattr(env_handlers, "require_owner_dashboard_request", gate)
    monkeypatch.setattr(env_handlers, "effective_session_key", lambda slot: f"dashboard:{slot.key}")
    monkeypatch.setattr(chat_runner, "schedule_eager_spawn", lambda state, slot: None)
    slot = SimpleNamespace(
        key="main",
        _lock=asyncio.Lock(),
        _pending_reset_history_key=None,
        total_messages=0,
        messages=[],
    )
    app = web.Application()
    app["state"] = SimpleNamespace(_slots={"main": slot})
    routes.register(app)
    app.router.add_get("/s/{slot}", env_handlers.api_chat_slot_environment_get)
    app.router.add_put("/s/{slot}", env_handlers.api_chat_slot_environment_put)
    client = TestClient(TestServer(app))
    await client.start_server()
    client.slot = slot  # type: ignore[attr-defined]
    try:
        yield client
    finally:
        await client.close()


def _as(person):
    return {"X-Person": person}


async def _setup(client):
    r = await client.put("/api/runners/pools", json={"pools": [POOL]})
    assert r.status == 200, await r.text()
    r = await client.put(
        "/api/runners/profiles/team",
        json={"name": "Team", "rules": [{"pool": "fast"}], "shared": True},
    )
    assert r.status == 200, await r.text()


@pytest.mark.asyncio
async def test_the_overview_reports_pools_load_and_the_profiles_each_person_sees(
    tmp_path, monkeypatch
):
    async with _client(tmp_path, monkeypatch) as client:
        await _setup(client)
        r = await client.put(
            "/api/runners/profiles/mine",
            json={"name": "Mine", "rules": [{"pool": "fast", "strategy": "first_free"}]},
            headers=_as("p_alice"),
        )
        assert r.status == 200
        alice = await (await client.get("/api/runners", headers=_as("p_alice"))).json()
        bob = await (await client.get("/api/runners", headers=_as("p_bob"))).json()
        assert [p["id"] for p in alice["profiles"]] == ["team", "mine"]
        assert [p["id"] for p in bob["profiles"]] == ["team"]
        assert alice["pools"][0]["capacity"] == 2
        assert alice["pools"][0]["runners"][0]["provider"] == "coder"
        assert [row["id"] for row in alice["choosable"]] == ["team", "mine"]


@pytest.mark.asyncio
async def test_a_personal_profile_is_only_its_authors_to_change(tmp_path, monkeypatch):
    async with _client(tmp_path, monkeypatch) as client:
        await _setup(client)
        await client.put(
            "/api/runners/profiles/mine",
            json={"name": "Mine", "rules": [{"pool": "fast"}]},
            headers=_as("p_alice"),
        )
        r = await client.put(
            "/api/runners/profiles/mine",
            json={"name": "Taken", "rules": [{"pool": "fast"}]},
            headers=_as("p_bob"),
        )
        assert r.status == 403 and (await r.json())["code"] == "not_yours"
        r = await client.delete("/api/runners/profiles/mine", headers=_as("p_bob"))
        assert r.status == 403
        r = await client.delete("/api/runners/profiles/mine", headers=_as("p_alice"))
        assert r.status == 200


@pytest.mark.asyncio
async def test_a_pool_naming_an_unsaved_environment_is_refused(tmp_path, monkeypatch):
    async with _client(tmp_path, monkeypatch) as client:
        r = await client.put(
            "/api/runners/pools",
            json={"pools": [{"id": "x", "name": "X", "runners": [{"profile": "zz"}]}]},
        )
        assert r.status == 400
        assert "names no saved Session Environment" in (await r.json())["error"]


@pytest.mark.asyncio
async def test_the_plan_preview_explains_each_rule(tmp_path, monkeypatch):
    async with _client(tmp_path, monkeypatch) as client:
        await _setup(client)
        r = await client.post("/api/runners/plan", json={"profile": "team"})
        body = await r.json()
        assert body["placed"] and body["runner"] == "a"
        assert body["steps"][0]["outcome"] == "placed"
        r = await client.post("/api/runners/plan", json={"profile": "nope"})
        assert r.status == 404


@pytest.mark.asyncio
async def test_every_route_reports_the_feature_off_without_the_developer_flag(
    tmp_path, monkeypatch, _floor_monkeypatch
):
    _floor_monkeypatch.delenv("KIROCREW_DEV_MODE")
    async with _client(tmp_path, monkeypatch) as client:
        assert await (await client.get("/api/runners")).json() == {"enabled": False}
        r = await client.put("/api/runners/pools", json={"pools": []})
        assert r.status == 409 and (await r.json())["code"] == "feature_off"
        r = await client.post("/api/runners/plan", json={"profile": "team"})
        assert r.status == 409


@pytest.mark.asyncio
async def test_a_chat_picks_a_runner_profile_and_is_charged_to_its_creator(tmp_path, monkeypatch):
    async with _client(tmp_path, monkeypatch) as client:
        await _setup(client)
        env = await (await client.get("/s/main")).json()
        rows = {p["id"]: p for p in env["profiles"]}
        assert rows["team"]["provider"] == "runner_profile"
        r = await client.put("/s/main", json={"profile": "team"}, headers=_as("p_alice"))
        assert r.status == 200, await r.text()
        choices = env_handlers._choices()
        assert choices.resolve_choice("dashboard:main") == (
            "team",
            "dashboard:main",
            "runner_profile",
        )
        assert choices.placement("dashboard:main") == {"person": "p_alice"}
        # Another person's personal profile is not choosable for this chat.
        await client.put(
            "/api/runners/profiles/mine",
            json={"name": "Mine", "rules": [{"pool": "fast"}]},
            headers=_as("p_bob"),
        )
        r = await client.put("/s/main", json={"profile": "mine"}, headers=_as("p_alice"))
        assert r.status == 400 and (await r.json())["code"] == "unknown_profile"


@pytest.mark.asyncio
async def test_the_default_runner_profile_places_every_new_chat(tmp_path, monkeypatch):
    async with _client(tmp_path, monkeypatch) as client:
        await _setup(client)
        r = await client.put(
            "/api/runners/pools", json={"pools": [POOL], "default_profile": "team"}
        )
        assert r.status == 200
        bound = await env_handlers.apply_default_environment(client.slot)
        assert bound
        assert env_handlers._choices().resolve_choice("dashboard:main")[2] == "runner_profile"
