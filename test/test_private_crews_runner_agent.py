"""The runner agent against the real runner API on a loopback ``TestServer``.

The container engine is a fake ``docker`` executable on ``PATH`` that records every
argv and keeps a small container table, so the agent's real command lines are
checked: no secret on any of them, the env file owner-only while it exists and
gone after. The process engine runs a stand-in ``join`` that records its
environment and exits.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import textwrap
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from kiro_crew.private_crews.config import parse_config
from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_crews.sandboxes import base
from kiro_crew.private_crews.sandboxes.base import LaunchSpec
from kiro_crew.private_crews.sandboxes.runner_agent import (
    AgentError,
    RunnerAgent,
    RunnerState,
    main,
)
from kiro_crew.private_crews.sandboxes.runner_engines import (
    PROCESS_ENV_KEYS,
    ContainerEngine,
    ProcessEngine,
    docker_cpus,
    docker_memory,
)
from kiro_crew.private_crews.sandboxes.runners import RunnerApi, RunnerBackend, RunnerQueue
from kiro_crew.private_crews.store import Store

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake engine is a POSIX script")

ISSUER = "https://crews.example.com"
MODEL_SECRET = "model-secret-value-456"

FAKE_DOCKER = textwrap.dedent("""\
    #!{python}
    import json, os, stat, sys
    log = os.environ["FAKE_DOCKER_LOG"]
    table_path = os.environ["FAKE_DOCKER_TABLE"]
    args = sys.argv[1:]
    record = {{"argv": args}}
    if "--env-file" in args:
        path = args[args.index("--env-file") + 1]
        record["env_file_mode"] = stat.S_IMODE(os.stat(path).st_mode)
        record["env_file"] = open(path, encoding="utf-8").read()
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\\n")
    try:
        table = json.load(open(table_path, encoding="utf-8"))
    except (OSError, ValueError):
        table = {{}}
    if args[0] == "run":
        table[args[args.index("--name") + 1]] = "running"
    elif args[0] == "stop":
        table[args[-1]] = "exited"
    elif args[0] == "rm":
        table.pop(args[-1], None)
    elif args[:2] == ["network", "inspect"]:
        sys.exit(0 if args[2] in table.get("networks", []) else 1)
    elif args[:2] == ["network", "create"]:
        table.setdefault("networks", []).append(args[-1])
    elif args[:2] == ["network", "rm"]:
        table["networks"] = [n for n in table.get("networks", []) if n != args[-1]]
    elif args[0] == "ps":
        for name, state in table.items():
            if name != "networks":
                print(name + "\\t" + state + "\\tUp 1 second")
    json.dump(table, open(table_path, "w", encoding="utf-8"))
    """)


def _config(tmp_path: Path, isolation: str = "container") -> Any:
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
                        "cpu": "500m",
                        "memory": "2Gi",
                        "env": {"MODEL_KEY": "env:PC_TEST_AGENT_SECRET"},
                        "runner": {"isolation": isolation},
                    }
                ]
            },
        },
        tmp_path,
    )


class Server:
    """The runner API and backend over a real store, on loopback port 0."""

    def __init__(self, tmp_path: Path, isolation: str = "container") -> None:
        self.store = Store(tmp_path / "server" / "state.db")
        self.ctx = ServerContext(
            config=_config(tmp_path, isolation), store=self.store, signer=None  # type: ignore[arg-type]
        )
        self.queue = RunnerQueue()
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
        self.http_server: TestServer | None = None

    async def __aenter__(self) -> "Server":
        app = web.Application()
        RunnerApi(self.ctx, self.queue).install(app)
        self.http_server = TestServer(app, host="127.0.0.1", port=0)
        await self.http_server.start_server()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        assert self.http_server is not None
        await self.http_server.close()
        self.store.close()

    @property
    def url(self) -> str:
        assert self.http_server is not None
        return str(self.http_server.make_url("")).rstrip("/")

    async def start_crew(self):
        crew = self.store.create_crew(
            name="c", kind="team", owner_id=self.owner.id, profile_id="std", max_per_owner=9
        )
        crew = self.store.update_crew(crew.id, desired="running")
        profile = self.ctx.config.profile("std")

        async def never() -> str:
            raise AssertionError("not minted here")

        async def no_identity() -> dict[str, str]:
            raise AssertionError("not resolved here")

        report = await self.backend.ensure_running(
            crew, profile, LaunchSpec.build(self.ctx.config, crew, profile, never, no_identity)
        )
        return self.store.update_crew(crew.id, sandbox=report.sandbox_ref)


@pytest.fixture(autouse=True)
def _model_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PC_TEST_AGENT_SECRET", MODEL_SECRET)


@pytest.fixture()
def fake_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = bindir / "docker"
    script.write_text(FAKE_DOCKER.format(python=sys.executable), encoding="utf-8")
    script.chmod(0o755)
    log = tmp_path / "docker.log"
    monkeypatch.setenv("FAKE_DOCKER_LOG", str(log))
    monkeypatch.setenv("FAKE_DOCKER_TABLE", str(tmp_path / "docker.json"))
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
    return log


def _records(log: Path) -> list[dict[str, Any]]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _agent(server: Server, state_dir: Path, token: str, engine: Any, **kw: Any) -> RunnerAgent:
    return RunnerAgent(
        server=server.url,
        token=token,
        name="box-1",
        labels=["site-a"],
        capacity=2,
        state_dir=state_dir,
        isolation=kw.pop("isolation", "container"),
        engine=engine,
        **kw,
    )


@pytest.mark.asyncio
async def test_the_agent_registers_runs_stops_and_deletes_a_container(
    tmp_path: Path, fake_docker: Path
) -> None:
    async with Server(tmp_path) as server:
        state_dir = tmp_path / "runner"
        token = server.store.create_registration_token(server.owner.id, ("site-a",), 3600)
        agent = _agent(server, state_dir, token, ContainerEngine("docker", state_dir))
        async with aiohttp.ClientSession() as http:
            await agent.register(http)
            state_file = state_dir / "runner.json"
            assert stat.S_IMODE(state_file.stat().st_mode) == 0o600
            stored = json.loads(state_file.read_text(encoding="utf-8"))
            assert stored["runner_token"].startswith("pcr_") and token not in state_file.read_text()
            runner = server.store.runner(agent.runner_id)
            assert runner.labels == ("site-a",) and runner.info["agent"]["engine"] == "docker"

            crew = await server.start_crew()
            assert await agent.cycle(http, wait=0) == 1

            records = _records(fake_docker)
            run = next(r for r in records if r["argv"][0] == "run")
            name = "kc-" + crew.id[2:]
            argv = run["argv"]
            assert argv[argv.index("--name") + 1] == name
            assert f"{name}-data:{base.CONTAINER_HOME}" in argv
            assert argv[-1] == "ghcr.io/example/crew:1"
            assert argv[argv.index("--cpus") + 1] == "0.5"
            assert argv[argv.index("--memory") + 1] == "2g"
            assert "--restart" in argv and "unless-stopped" in argv
            # A bridge network of its own, so no other Crew's container reaches it.
            assert argv[argv.index("--network") + 1] == f"{name}-net"
            created = [r["argv"] for r in records if r["argv"][:2] == ["network", "create"]]
            assert len(created) == 1 and created[0][-1] == f"{name}-net"
            assert run["env_file_mode"] == 0o600
            assert "KIROCREW_PRIVATE_CREWS_KEY=pck_" in run["env_file"]
            assert f"MODEL_KEY={MODEL_SECRET}" in run["env_file"]
            # No secret on any command line, and the env file is gone.
            for record in records:
                joined = " ".join(record["argv"])
                assert "pck_" not in joined and MODEL_SECRET not in joined
            assert not Path(argv[argv.index("--env-file") + 1]).exists()
            profile = server.ctx.config.profile("std")
            crew = server.store.crew(crew.id)
            seen = await server.backend.status(crew, profile)
            assert seen.state == base.SANDBOX_RUNNING

            assert (await server.backend.ensure_stopped(crew, profile)).state == "stopping"
            assert await agent.cycle(http, wait=0) == 1
            assert (await server.backend.status(crew, profile)).state == base.SANDBOX_MISSING
            assert [r["argv"][0] for r in _records(fake_docker)][-3:] == ["stop", "rm", "ps"]

            await server.backend.destroy(crew, profile)
            await agent.cycle(http, wait=0)
            volume = [r["argv"] for r in _records(fake_docker) if r["argv"][0] == "volume"]
            assert volume == [["volume", "rm", "-f", f"{name}-data"]]
            removed = [
                r["argv"] for r in _records(fake_docker) if r["argv"][:2] == ["network", "rm"]
            ]
            assert removed == [["network", "rm", f"{name}-net"]]

        # A restart reuses the stored identity; the spent registration token is not sent.
        again = _agent(server, state_dir, token, ContainerEngine("docker", state_dir))
        async with aiohttp.ClientSession() as http:
            await again.register(http)
            assert again.runner_id == agent.runner_id
            assert await again.cycle(http, wait=0) == 0


@pytest.mark.asyncio
async def test_work_for_another_isolation_or_crew_is_refused(
    tmp_path: Path, fake_docker: Path
) -> None:
    async with Server(tmp_path) as server:
        state_dir = tmp_path / "runner"
        agent = _agent(server, state_dir, "pcr_x", ContainerEngine("docker", state_dir))
        mismatched = await agent.do(
            {
                "id": 1,
                "crew_id": "c-" + "a" * 20,
                "action": "start",
                "payload": {"name": "kc-" + "b" * 20},
            }
        )
        assert mismatched["ok"] is False and "another Crew" in mismatched["detail"]
        process_work = await agent.do(
            {
                "id": 2,
                "crew_id": "c-" + "a" * 20,
                "action": "start",
                "payload": {"name": "kc-" + "a" * 20, "isolation": "process", "env": {}},
                "secrets": {},
            }
        )
        assert process_work["ok"] is False and "container isolation" in process_work["detail"]
        injected = await agent.do(
            {
                "id": 3,
                "crew_id": "c-" + "a" * 20,
                "action": "start",
                "payload": {"name": "kc-" + "a" * 20, "image": "--privileged", "env": {}},
                "secrets": {},
            }
        )
        assert injected["ok"] is False and "image" in injected["detail"]
        assert not [r for r in _records(fake_docker) if r["argv"][0] == "run"]


@pytest.mark.asyncio
async def test_the_agent_backs_off_while_the_server_is_unreachable(tmp_path: Path) -> None:
    async with Server(tmp_path) as server:
        url = server.url
    pauses: list[float] = []

    class Engine:
        name = "fake"

        async def observe(self) -> dict:
            return {}

        async def close(self) -> None:
            pass

    agent: RunnerAgent

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)
        if len(pauses) == 5:
            agent.stop()

    agent = RunnerAgent(
        server=url,
        token="pcr_x",
        name="box",
        labels=[],
        capacity=1,
        state_dir=tmp_path / "runner",
        isolation="container",
        engine=Engine(),  # type: ignore[arg-type]
        sleep=sleep,
    )
    assert await asyncio.wait_for(agent.run(), timeout=30) == 0
    assert pauses == [1.0, 2.0, 4.0, 8.0, 16.0]


@pytest.mark.asyncio
async def test_a_revoked_runner_token_ends_the_agent(tmp_path: Path, fake_docker: Path) -> None:
    async with Server(tmp_path) as server:
        state_dir = tmp_path / "runner"
        agent = _agent(server, state_dir, "pcr_revoked", ContainerEngine("docker", state_dir))
        assert await asyncio.wait_for(agent.run(), timeout=30) == 3


@pytest.mark.asyncio
async def test_the_process_engine_runs_join_under_its_own_data_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with Server(tmp_path, isolation="process") as server:
        state_dir = tmp_path / "runner"
        seen_env = tmp_path / "join-env.json"
        script = tmp_path / "fake_join.py"
        script.write_text(
            "import json, os, sys\n" f"json.dump(dict(os.environ), open({str(seen_env)!r}, 'w'))\n",
            encoding="utf-8",
        )
        engine = ProcessEngine(state_dir, join_command=[sys.executable, str(script)])
        token = server.store.create_registration_token(server.owner.id, ("site-a",), 3600)
        monkeypatch.setenv("PC_TEST_RUNNER_GITHUB_TOKEN", "ghp_runner_only")
        agent = _agent(server, state_dir, token, engine, isolation="process")
        async with aiohttp.ClientSession() as http:
            await agent.register(http)
            crew = await server.start_crew()
            assert await agent.cycle(http, wait=0) == 1
            name = "kc-" + crew.id[2:]
            await asyncio.wait_for(engine._children[name].wait(), timeout=30)
            env = json.loads(seen_env.read_text(encoding="utf-8"))
            assert env["KIROCREW_HOME"] == str(state_dir / "crews" / name / "home")
            # Its own HOME, so a harness's own sign-in stays with this Crew.
            assert env["HOME"] == str(state_dir / "crews" / name / "user")
            assert env["KIROCREW_PRIVATE_CREWS_OWNER"] == server.owner.id
            assert env["KIROCREW_PRIVATE_CREWS_KEY"].startswith("pck_")
            assert env["MODEL_KEY"] == MODEL_SECRET
            # The runner's own environment reaches the Crew through the allow-list only.
            assert "PC_TEST_RUNNER_GITHUB_TOKEN" not in env
            extra = {
                k
                for k in env
                if k.upper() not in PROCESS_ENV_KEYS
                and not k.startswith("KIROCREW_")
                and k not in ("HOME", "MODEL_KEY")
            }
            assert extra <= {"__CF_USER_TEXT_ENCODING"}  # macOS adds it to every process
            observed = await engine.observe()
            assert observed[crew.id]["state"] == base.SANDBOX_FAILED
            await engine.delete(name)
            assert not (state_dir / "crews" / name).exists()
            assert await engine.observe() == {}


def test_the_server_url_must_be_https_unless_loopback(tmp_path: Path) -> None:
    with pytest.raises(AgentError):
        RunnerAgent(
            server="http://crews.example.com",
            token="pcr_x",
            name="box",
            labels=[],
            capacity=1,
            state_dir=tmp_path,
            isolation="container",
            engine=None,  # type: ignore[arg-type]
        )
    assert (
        main(
            [
                "--server",
                "http://crews.example.com",
                "--token",
                "pcreg_x",
                "--state-dir",
                str(tmp_path / "s"),
                "--isolation",
                "process",
            ]
        )
        == 2
    )


def test_a_process_runner_holds_one_crew(tmp_path: Path) -> None:
    argv = [
        "--server",
        "https://crews.example.com",
        "--token",
        "pcreg_x",
        "--state-dir",
        str(tmp_path / "s"),
        "--isolation",
        "process",
        "--capacity",
        "2",
    ]
    assert main(argv) == 2


def test_resource_quantities_translate_for_docker() -> None:
    assert docker_cpus("2") == "2"
    assert docker_cpus("1500m") == "1.5"
    assert docker_memory("512Mi") == "512m"
    assert docker_memory("4Gi") == "4g"
    assert docker_memory("1Ti") == "1024g"


def test_the_state_file_is_per_server(tmp_path: Path) -> None:
    state = RunnerState(tmp_path)
    state.save("https://a.example.com", "r-1", "pcr_a")
    assert state.load("https://a.example.com") == ("r-1", "pcr_a")
    assert state.load("https://b.example.com") is None
