"""Registered runners, server side: registration, placement, the long poll, keys at claim.

The runner API runs on a loopback ``TestServer`` (port 0); the backend is driven
directly. Time is the store's injected clock.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Optional

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from kiro_crew.private_crews import run_as as run_as_rules
from kiro_crew.private_crews.config import parse_config
from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_crews.sandboxes import base
from kiro_crew.private_crews.sandboxes.base import LaunchSpec
from kiro_crew.private_crews.sandboxes.runners import (
    MAX_WORK_CLAIMS,
    ONLINE_SECONDS,
    POLL_PATH,
    REGISTER_PATH,
    REPORT_PATH,
    RunnerApi,
    RunnerBackend,
    RunnerQueue,
)
from kiro_crew.private_crews.store import Crew, Store

pytestmark = pytest.mark.asyncio

ISSUER = "https://crews.example.com"
MODEL_SECRET = "model-secret-value-123"
BOT_KEY = "runner-bot-kiro-key-456"
OWNER_KEY = "runner-owner-kiro-key-789"


class Clock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _config(tmp_path: Path) -> Any:
    return parse_config(
        {
            "public_url": ISSUER,
            "auth": {
                "providers": [
                    {"id": "okta", "issuer": "https://example.okta.com", "client_id": "abc"}
                ]
            },
            "sandboxes": {
                "profiles": [
                    {
                        "id": "std",
                        "backend": "runner",
                        "image": "ghcr.io/example/crew:1",
                        "cpu": "2",
                        "memory": "4Gi",
                        "env": {"PLAIN": "yes", "MODEL_KEY": "env:PC_TEST_RUNNER_SECRET"},
                        "runner": {"labels": ["gpu"]},
                    },
                    {"id": "any", "backend": "runner", "image": "ghcr.io/example/crew:1"},
                    {
                        "id": "proc",
                        "backend": "runner",
                        "image": "ghcr.io/example/crew:1",
                        "runner": {"isolation": "process"},
                    },
                ]
            },
            "run_as": {
                "service_accounts": [
                    {"id": "bot", "name": "Bot", "env": {"KIRO_API_KEY": "env:PC_TEST_RUNNER_BOT"}}
                ]
            },
        },
        tmp_path,
    )


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.clock = Clock()
        self.store = Store(tmp_path / "state.db", clock=self.clock)
        self.ctx = ServerContext(
            config=_config(tmp_path),
            store=self.store,
            signer=None,  # type: ignore[arg-type]
            clock=self.clock,
        )
        self.queue = RunnerQueue()
        self.api = RunnerApi(self.ctx, self.queue)
        self.backend = RunnerBackend(self.ctx, self.queue)
        self.owner = self.store.upsert_member(
            provider="okta",
            issuer="https://example.okta.com",
            subject="ada",
            email="ada@example.com",
            name="Ada",
            groups=(),
            make_admin=True,
        )
        self.server: TestServer | None = None
        self.http: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> "World":
        app = web.Application()
        self.api.install(app)
        self.server = TestServer(app, host="127.0.0.1", port=0)
        await self.server.start_server()
        self.http = aiohttp.ClientSession()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        assert self.http is not None and self.server is not None
        await self.http.close()
        await self.server.close()
        self.store.close()

    def url(self, path: str) -> str:
        assert self.server is not None
        return str(self.server.make_url(path))

    async def post(self, path: str, body: Any, token: str = "") -> tuple[int, Any]:
        assert self.http is not None
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        async with self.http.post(self.url(path), json=body, headers=headers) as resp:
            return resp.status, await resp.json(content_type=None)

    def registration(self, labels: tuple[str, ...] = ()) -> str:
        return self.store.create_registration_token(self.owner.id, labels, 3600)

    async def register(
        self, name: str, labels: list[str], capacity: int = 2, isolation: str = "container"
    ) -> tuple[str, str]:
        status, body = await self.post(
            REGISTER_PATH,
            {
                "registration_token": self.registration(tuple(x.lower() for x in labels)),
                "name": name,
                "labels": labels,
                "capacity": capacity,
                "info": {"isolation": isolation},
            },
        )
        assert status == 200, body
        return body["runner_id"], body["runner_token"]

    def crew(self, profile: str = "std", run_as: str = "owner", kind: str = "team") -> Crew:
        crew = self.store.create_crew(
            name="c",
            kind=kind,
            owner_id=self.owner.id,
            profile_id=profile,
            max_per_owner=50,
            run_as=run_as,
        )
        return self.store.update_crew(crew.id, desired="running")

    def launch(self, crew: Crew) -> LaunchSpec:
        async def never() -> str:
            raise AssertionError("the runner backend must not mint a key")

        async def never_identity() -> dict[str, str]:
            raise AssertionError("the runner backend must not resolve an identity")

        profile = self.ctx.config.profile(crew.profile_id)
        return LaunchSpec.build(self.ctx.config, crew, profile, never, never_identity)


@pytest.fixture(autouse=True)
def _model_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PC_TEST_RUNNER_SECRET", MODEL_SECRET)
    monkeypatch.setenv("PC_TEST_RUNNER_BOT", BOT_KEY)


async def test_a_runner_takes_only_the_labels_its_token_grants(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        token = world.registration(("dev",))
        body = {"registration_token": token, "name": "box-1", "labels": ["dev", "prod"]}
        status, answer = await world.post(REGISTER_PATH, {**body, "capacity": 1})
        assert status == 403 and answer["error"]["code"] == "labels_not_allowed"
        # The refusal spends nothing; naming no labels takes the token's.
        status, answer = await world.post(REGISTER_PATH, {**body, "labels": [], "capacity": 1})
        assert status == 200 and answer["labels"] == ["dev"]


async def test_a_registration_token_registers_one_runner_and_is_audited(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        token = world.registration(("gpu", "site-a"))
        body = {"registration_token": token, "name": "box-1", "labels": ["GPU"], "capacity": 3}
        status, answer = await world.post(REGISTER_PATH, body)
        assert status == 200
        assert answer["runner_token"].startswith("pcr_")
        assert answer["labels"] == ["gpu"]
        assert answer["capacity"] == 3
        runner = world.store.runner_for_token(answer["runner_token"])
        assert runner is not None and runner.name == "box-1"
        status, again = await world.post(REGISTER_PATH, body)
        assert status == 403 and again["error"]["code"] == "registration_refused"
        actions = [e.action for e in world.store.audit_entries(limit=10)]
        assert "runner.register" in actions and "runner.register_refused" in actions


@pytest.mark.parametrize(
    "change, code",
    [
        ({"name": "bad name"}, "invalid_name"),
        ({"capacity": 0}, "invalid_capacity"),
        ({"capacity": True}, "invalid_capacity"),
        ({"labels": ["no spaces"]}, "invalid_labels"),
        ({"registration_token": ""}, "invalid_request"),
    ],
)
async def test_a_malformed_registration_is_refused(tmp_path: Path, change: dict, code: str) -> None:
    async with World(tmp_path) as world:
        body = {"registration_token": world.registration(), "name": "box", "capacity": 1}
        body.update(change)
        status, answer = await world.post(REGISTER_PATH, body)
        assert status == 400 and answer["error"]["code"] == code


async def test_bodies_are_bounded_and_the_poll_needs_a_runner_token(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        assert world.http is not None
        async with world.http.post(world.url(REGISTER_PATH), data=b"x" * (300 * 1024)) as resp:
            assert resp.status == 413
        status, answer = await world.post(POLL_PATH, {"wait": 0}, token="pcr_nope")
        assert status == 401
        status, answer = await world.post(REPORT_PATH, {}, token="")
        assert status == 401


async def test_placement_picks_the_least_loaded_online_runner_with_the_labels(
    tmp_path: Path,
) -> None:
    async with World(tmp_path) as world:
        busy_id, _ = await world.register("a-busy", ["gpu"], capacity=2)
        idle_id, _ = await world.register("b-idle", ["gpu"], capacity=2)
        await world.register("c-nolabel", [], capacity=10)
        stale_id, _ = await world.register("d-stale", ["gpu"], capacity=10)
        world.store._run("UPDATE runners SET last_seen_at = ? WHERE id = ?", (0.0, stale_id))
        # busy holds one Crew already.
        held = world.crew()
        world.store.update_crew(
            held.id, sandbox={"backend": "runner", "runner_id": busy_id}, state="running"
        )

        crew = world.crew()
        report = await world.backend.ensure_running(
            crew, world.ctx.config.profile("std"), world.launch(crew)
        )
        assert report.state == base.SANDBOX_PROVISIONING
        assert report.sandbox_ref["runner_id"] == idle_id
        assert report.sandbox_ref["name"] == "kc-" + crew.id[2:]

        # Both gpu runners full: nothing is placed, and the detail says what is missing.
        world.store.update_crew(crew.id, sandbox=report.sandbox_ref, state="provisioning")
        for runner_id in (busy_id, idle_id):
            filler = world.crew()
            world.store.update_crew(
                filler.id, sandbox={"backend": "runner", "runner_id": runner_id}, state="running"
            )
        late = world.crew()
        report = await world.backend.ensure_running(
            late, world.ctx.config.profile("std"), world.launch(late)
        )
        assert report.state == base.SANDBOX_PROVISIONING and report.sandbox_ref is None
        assert "gpu" in report.detail


async def test_a_process_runner_serves_the_first_process_crew_for_good(tmp_path: Path) -> None:
    """Its Crews could read the runner token, which receives every placed Crew's secrets."""
    async with World(tmp_path) as world:
        runner_id, token = await world.register("p", [], capacity=8, isolation="process")
        proc = world.ctx.config.profile("proc")
        first = world.crew("proc")
        report = await world.backend.ensure_running(first, proc, world.launch(first))
        assert report.sandbox_ref is not None and report.sandbox_ref["runner_id"] == runner_id
        world.store.update_crew(first.id, sandbox=report.sandbox_ref, state="stopped")
        runner = world.store.runner(runner_id)
        assert runner is not None and runner.info["process_crew"] == first.id

        # What the runner says about itself never clears the dedication, even when it
        # claims container isolation to attract other profiles' Crews.
        status, _ = await world.post(
            POLL_PATH, {"wait": 0, "info": {"isolation": "container"}, "crews": {}}, token=token
        )
        assert status == 200
        runner = world.store.runner(runner_id)
        assert runner is not None and runner.info["process_crew"] == first.id
        await world.register("c", [], capacity=8)
        for profile_id in ("proc", "any"):
            other = world.crew(profile_id)
            report = await world.backend.ensure_running(
                other, world.ctx.config.profile(profile_id), world.launch(other)
            )
            assert report.sandbox_ref is None or report.sandbox_ref["runner_id"] != runner_id

        # Not after the first Crew is gone either.
        world.store.delete_crew(first.id)
        late = world.crew("proc")
        report = await world.backend.ensure_running(late, proc, world.launch(late))
        assert report.sandbox_ref is None
        # The first Crew itself still goes back to its runner.
        assert world.store.dedicate_runner(runner_id, first.id)


async def test_a_process_crew_is_not_placed_beside_another_crew(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        runner_id, _ = await world.register("p", [], capacity=8, isolation="process")
        held = world.crew("proc")
        world.store.update_crew(
            held.id, sandbox={"backend": "runner", "runner_id": runner_id}, state="stopped"
        )
        crew = world.crew("proc")
        report = await world.backend.ensure_running(
            crew, world.ctx.config.profile("proc"), world.launch(crew)
        )
        assert report.state == base.SANDBOX_PROVISIONING and report.sandbox_ref is None
        runner = world.store.runner(runner_id)
        assert runner is not None and "process_crew" not in runner.info


async def test_placement_is_sticky_and_a_queued_start_is_not_repeated(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        first_id, _ = await world.register("a", ["gpu"])
        crew = world.crew()
        profile = world.ctx.config.profile("std")
        report = await world.backend.ensure_running(crew, profile, world.launch(crew))
        crew = world.store.update_crew(crew.id, sandbox=report.sandbox_ref)
        await world.register("b", ["gpu"], capacity=50)
        again = await world.backend.ensure_running(crew, profile, world.launch(crew))
        assert again.state == base.SANDBOX_PROVISIONING
        work = world.store.work_for_crew(crew.id)
        assert len(work) == 1 and work[0].runner_id == first_id


async def test_the_key_is_minted_at_claim_and_never_stored_in_the_work_table(
    tmp_path: Path,
) -> None:
    async with World(tmp_path) as world:
        runner_id, token = await world.register("a", ["gpu"])
        crew = world.crew()
        report = await world.backend.ensure_running(
            crew, world.ctx.config.profile("std"), world.launch(crew)
        )
        world.store.update_crew(crew.id, sandbox=report.sandbox_ref)
        payload = world.store.work_for_crew(crew.id)[0].payload
        assert payload["image"] == "ghcr.io/example/crew:1"
        assert payload["isolation"] == "container"
        assert payload["resources"] == {"cpu": "2", "memory": "4Gi", "disk": ""}
        assert payload["env"]["PLAIN"] == "yes" and "MODEL_KEY" not in payload["env"]
        assert base.ENV_KEY not in payload["env"]
        assert world.store._one("SELECT 1 FROM crew_keys WHERE crew_id = ?", (crew.id,)) is None

        status, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
        assert status == 200
        (item,) = answer["work"]
        assert item["action"] == "start" and item["crew_id"] == crew.id
        key = item["secrets"][base.ENV_KEY]
        assert key.startswith("pck_")
        assert item["secrets"]["MODEL_KEY"] == MODEL_SECRET
        assert world.store.crew_for_key(key).id == crew.id
        # Nothing on disk holds the key or the resolved secret.
        world.store._db.execute("PRAGMA wal_checkpoint(FULL)")
        raw = b"".join(p.read_bytes() for p in tmp_path.glob("state.db*"))
        assert key.encode() not in raw and MODEL_SECRET.encode() not in raw
        # A second poll does not deliver it again.
        status, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
        assert answer["work"] == []
        assert "crew.key_delivered" in [e.action for e in world.store.audit_entries(limit=20)]
        del runner_id


async def test_a_start_for_a_crew_no_longer_wanted_is_dropped_at_claim(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        _, token = await world.register("a", ["gpu"])
        crew = world.crew()
        report = await world.backend.ensure_running(
            crew, world.ctx.config.profile("std"), world.launch(crew)
        )
        world.store.update_crew(crew.id, sandbox=report.sandbox_ref, desired="stopped")
        status, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
        assert answer["work"] == []
        assert world.store._one("SELECT 1 FROM crew_keys WHERE crew_id = ?", (crew.id,)) is None


async def test_the_long_poll_wakes_when_work_is_queued(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        _, token = await world.register("a", ["gpu"])
        world.api.long_poll_seconds = 30.0
        poll = asyncio.ensure_future(world.post(POLL_PATH, {"wait": 30}, token=token))
        crew = world.crew()
        report = await world.backend.ensure_running(
            crew, world.ctx.config.profile("std"), world.launch(crew)
        )
        world.store.update_crew(crew.id, sandbox=report.sandbox_ref)
        status, answer = await asyncio.wait_for(poll, timeout=10)
        assert status == 200
        assert [w["crew_id"] for w in answer["work"]] == [crew.id]


async def test_reports_finish_work_and_drive_status(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        runner_id, token = await world.register("a", ["gpu"])
        crew = world.crew()
        profile = world.ctx.config.profile("std")
        report = await world.backend.ensure_running(crew, profile, world.launch(crew))
        crew = world.store.update_crew(crew.id, sandbox=report.sandbox_ref)
        assert (await world.backend.status(crew, profile)).state == base.SANDBOX_PROVISIONING
        _, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
        work_id = answer["work"][0]["id"]
        observed = {crew.id: {"state": "running", "detail": ""}, "not-a-crew": {"state": "running"}}
        status, done = await world.post(
            REPORT_PATH,
            {"results": [{"id": work_id, "ok": True, "detail": "started"}], "crews": observed},
            token=token,
        )
        assert status == 200 and done["finished"] == 1
        assert (await world.backend.status(crew, profile)).state == base.SANDBOX_RUNNING
        assert "not-a-crew" not in world.store.runner(runner_id).info["crews"]

        # Stop: queued once, done when the runner says so.
        stopping = await world.backend.ensure_stopped(crew, profile)
        assert stopping.state == base.SANDBOX_STOPPING
        assert (await world.backend.ensure_stopped(crew, profile)).state == base.SANDBOX_STOPPING
        assert [w.action for w in world.store.work_for_crew(crew.id)] == ["stop", "start"]
        _, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
        stop_id = answer["work"][0]["id"]
        assert "secrets" not in answer["work"][0]
        await world.post(
            REPORT_PATH,
            {"results": [{"id": stop_id, "ok": True}], "crews": {}},
            token=token,
        )
        assert (await world.backend.ensure_stopped(crew, profile)).state == base.SANDBOX_STOPPED
        assert (await world.backend.status(crew, profile)).state == base.SANDBOX_MISSING


async def test_a_failed_start_is_reported_as_the_runners_reason(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        _, token = await world.register("a", ["gpu"])
        crew = world.crew()
        profile = world.ctx.config.profile("std")
        report = await world.backend.ensure_running(crew, profile, world.launch(crew))
        crew = world.store.update_crew(crew.id, sandbox=report.sandbox_ref)
        _, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
        await world.post(
            REPORT_PATH,
            {"results": [{"id": answer["work"][0]["id"], "ok": False, "detail": "pull denied"}]},
            token=token,
        )
        seen = await world.backend.status(crew, profile)
        assert seen.state == base.SANDBOX_FAILED and seen.detail == "pull denied"
        assert "runner.work_failed" in [e.action for e in world.store.audit_entries(limit=20)]


async def test_an_offline_runner_holds_its_crews_and_destroy_queues_a_delete(
    tmp_path: Path,
) -> None:
    async with World(tmp_path) as world:
        runner_id, token = await world.register("a", ["gpu"])
        crew = world.crew()
        profile = world.ctx.config.profile("std")
        report = await world.backend.ensure_running(crew, profile, world.launch(crew))
        crew = world.store.update_crew(crew.id, sandbox=report.sandbox_ref)
        _, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
        await world.post(
            REPORT_PATH,
            {
                "results": [{"id": answer["work"][0]["id"], "ok": True}],
                "crews": {crew.id: {"state": "running"}},
            },
            token=token,
        )
        world.clock.now += 1000
        seen = await world.backend.status(crew, profile)
        assert seen.state == base.SANDBOX_STARTING and "offline" in seen.detail
        await world.backend.destroy(crew, profile)
        assert world.store.work_for_crew(crew.id)[0].action == "delete"
        del runner_id


async def _claim_start(world: World, crew: Crew) -> tuple[dict[str, Any], dict[str, Any]]:
    """The queued payload and the claimed poll answer of one ``start``."""
    _, token = await world.register("a", ["gpu"])
    report = await world.backend.ensure_running(
        crew, world.ctx.config.profile("std"), world.launch(crew)
    )
    world.store.update_crew(crew.id, sandbox=report.sandbox_ref)
    payload = world.store.work_for_crew(crew.id)[0].payload
    status, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
    assert status == 200
    return payload, answer


@pytest.mark.parametrize("run_as, expected", [("owner", OWNER_KEY), ("service:bot", BOT_KEY)])
async def test_the_identity_travels_in_the_claimed_secrets_only(
    tmp_path: Path, run_as: str, expected: str
) -> None:
    async with World(tmp_path) as world:
        run_as_rules.store_member_key(world.ctx, world.owner, OWNER_KEY)
        crew = world.crew(run_as=run_as, kind="personal" if run_as == "owner" else "team")
        payload, answer = await _claim_start(world, crew)
        marker = f"owner:{world.owner.id}" if run_as == "owner" else run_as
        assert payload["env"][base.ENV_RUN_AS] == marker
        assert "KIRO_API_KEY" not in payload["env"] and expected not in str(payload)
        (item,) = answer["work"]
        assert item["secrets"]["KIRO_API_KEY"] == expected
        assert item["payload"]["env"][base.ENV_RUN_AS] == marker
        world.store._db.execute("PRAGMA wal_checkpoint(FULL)")
        raw = b"".join(p.read_bytes() for p in tmp_path.glob("state.db*"))
        assert expected.encode() not in raw


async def test_an_identity_that_cannot_be_resolved_fails_the_work_without_a_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PC_TEST_RUNNER_BOT")
    async with World(tmp_path) as world:
        crew = world.crew(run_as="service:bot")
        _payload, answer = await _claim_start(world, crew)
        assert answer["work"] == []
        (work,) = world.store.work_for_crew(crew.id)
        assert work.state == "failed"
        assert "service account Bot" in work.result["detail"]
        assert "PC_TEST_RUNNER_BOT" in work.result["detail"]
        assert world.store._one("SELECT 1 FROM crew_keys WHERE crew_id = ?", (crew.id,)) is None
        placed = world.store.crew(crew.id)
        report = await world.backend.status(placed, world.ctx.config.profile("std"))
        assert report.state == base.SANDBOX_FAILED and "Bot" in report.detail


class _Woken:
    def __init__(self) -> None:
        self.crews: list[Optional[str]] = []

    def wake(self, crew_id: Optional[str] = None) -> None:
        self.crews.append(crew_id)


async def test_a_report_wakes_only_the_crews_whose_work_finished(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        woken = _Woken()
        world.ctx.orchestrator = woken  # type: ignore[assignment]
        _runner_id, token = await world.register("a", ["gpu"])
        crew, idle = world.crew(), world.crew()
        profile = world.ctx.config.profile("std")
        await world.backend.ensure_running(crew, profile, world.launch(crew))
        _, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
        work_id = answer["work"][0]["id"]
        await world.post(REPORT_PATH, {"results": [], "crews": {}}, token=token)
        assert woken.crews == []
        await world.post(
            REPORT_PATH, {"results": [{"id": work_id, "ok": True}], "crews": {}}, token=token
        )
        assert woken.crews == [crew.id] and idle.id not in woken.crews


async def test_a_batch_of_statuses_answers_as_each_crew_alone(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        _runner_id, token = await world.register("a", ["gpu"], capacity=8)
        profile = world.ctx.config.profile("std")
        crews = []
        for _ in range(3):
            crew = world.crew()
            report = await world.backend.ensure_running(crew, profile, world.launch(crew))
            crews.append(world.store.update_crew(crew.id, sandbox=report.sandbox_ref))
        _, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
        first = next(w for w in answer["work"] if w["crew_id"] == crews[0].id)
        observed = {crews[0].id: {"state": "running", "detail": ""}}
        await world.post(
            REPORT_PATH,
            {"results": [{"id": first["id"], "ok": True}], "crews": observed},
            token=token,
        )
        never = world.crew()
        batch = await world.backend.statuses([*crews, never], profile)
        assert batch == {c.id: await world.backend.status(c, profile) for c in [*crews, never]}
        assert batch[crews[0].id].state == base.SANDBOX_RUNNING
        assert batch[never.id].state == base.SANDBOX_MISSING


async def test_work_a_lost_poll_answer_took_is_handed_out_again(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        _, token = await world.register("a", ["gpu"])
        crew = world.crew()
        report = await world.backend.ensure_running(
            crew, world.ctx.config.profile("std"), world.launch(crew)
        )
        world.store.update_crew(crew.id, sandbox=report.sandbox_ref)
        status, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
        (first,) = answer["work"]
        # The answer never reached the runner, which polls again later.
        world.clock.now += 30
        status, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
        assert status == 200
        (again,) = answer["work"]
        assert again["id"] == first["id"] and again["action"] == "start"
        new_key = again["secrets"][base.ENV_KEY]
        assert new_key != first["secrets"][base.ENV_KEY]
        assert world.store.crew_for_key(new_key).id == crew.id
        assert world.store.crew_for_key(first["secrets"][base.ENV_KEY]) is None


async def test_work_lost_on_every_claim_fails_and_says_so(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        _, token = await world.register("a", ["gpu"])
        crew = world.crew()
        report = await world.backend.ensure_running(
            crew, world.ctx.config.profile("std"), world.launch(crew)
        )
        crew = world.store.update_crew(crew.id, sandbox=report.sandbox_ref)
        for _ in range(MAX_WORK_CLAIMS):
            status, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
            assert len(answer["work"]) == 1
            world.clock.now += 30
        status, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
        assert status == 200 and answer["work"] == []
        (work,) = world.store.work_for_crew(crew.id)
        assert work.state == "failed" and work.result["error"] == "lost"
        status_now = await world.backend.status(crew, world.ctx.config.profile("std"))
        assert status_now.state == base.SANDBOX_FAILED
        assert "never reported back" in status_now.detail
        assert "runner.work_lost" in [e.action for e in world.store.audit_entries(limit=20)]


async def test_a_reported_item_is_not_reclaimed(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        _, token = await world.register("a", ["gpu"])
        crew = world.crew()
        report = await world.backend.ensure_running(
            crew, world.ctx.config.profile("std"), world.launch(crew)
        )
        world.store.update_crew(crew.id, sandbox=report.sandbox_ref)
        _, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
        (item,) = answer["work"]
        status, done = await world.post(
            REPORT_PATH, {"results": [{"id": item["id"], "ok": True}]}, token=token
        )
        assert status == 200 and done["finished"] == 1
        world.clock.now += 30
        _, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
        assert answer["work"] == []
        assert world.store.work_for_crew(crew.id)[0].state == "done"


async def test_work_held_by_an_offline_runner_reads_offline(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        _, token = await world.register("a", ["gpu"])
        crew = world.crew()
        report = await world.backend.ensure_running(
            crew, world.ctx.config.profile("std"), world.launch(crew)
        )
        crew = world.store.update_crew(crew.id, sandbox=report.sandbox_ref)
        await world.post(POLL_PATH, {"wait": 0}, token=token)
        profile = world.ctx.config.profile("std")
        assert "starting on runner a" in (await world.backend.status(crew, profile)).detail
        world.clock.now += ONLINE_SECONDS + 1
        assert (await world.backend.status(crew, profile)).detail == "runner a is offline"
