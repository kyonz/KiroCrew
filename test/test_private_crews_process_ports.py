"""A process-isolated Crew binds a port of its own, and its runner holds one Crew.

A process Crew shares the runner's network, so a gateway on the default port would
collide with anything else on the machine. :class:`ProcessEngine` starts ``join``
with ``--port auto`` (:data:`PROCESS_GATEWAY_ARGS`), which ``join`` hands to the
gateway. Its Crews run as one operating system user, so it refuses a second Crew
while another Crew's folder is in its state directory, and a Crew starts from the
runner's allow-listed variables only (:data:`PROCESS_ENV_KEYS`).

The children here are a stand-in for ``join`` and its gateway: they bind the port
their ``--port`` names (``auto`` is an ephemeral one), report it over a loopback
control connection the test listens on, and hold it until the test lets go. Waiting
on that report is the only synchronisation; nothing sleeps.
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import socket
import sys
from pathlib import Path

import pytest

from kiro_crew.cli_gateway_boot import _resolve_gateway_args
from kiro_crew.private_crews.sandboxes import join
from kiro_crew.private_crews.sandboxes.base import (
    ENV_HOME,
    ENV_KEY,
    ENV_KIND,
    ENV_RUN_AS,
    ENV_URL,
    SANDBOX_RUNNING,
    SandboxError,
)
from kiro_crew.private_crews.sandboxes.runner_engines import (
    PROCESS_GATEWAY_ARGS,
    Launch,
    ProcessEngine,
    crew_id_of,
    process_base_env,
)

REPORT_TIMEOUT = 30.0

_FAKE_JOIN = """\
import socket, sys
args = sys.argv[1:]
wanted = args[args.index("--port") + 1]
listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
listener.bind(("127.0.0.1", 0 if wanted == "auto" else int(wanted)))
listener.listen(1)
control = socket.create_connection(("127.0.0.1", int(sys.argv[1])))
control.sendall(("%d %s\\n" % (listener.getsockname()[1], " ".join(args[1:]))).encode())
control.recv(1)
"""


def _name() -> str:
    alphabet = "abcdefghijklmnopqrstuvwxyz234567"
    return "kc-" + "".join(secrets.choice(alphabet) for _ in range(20))


class Control:
    """The loopback listener the stand-in children report their bound port to."""

    def __init__(self) -> None:
        self.reports: asyncio.Queue[tuple[int, list[str]]] = asyncio.Queue()
        self.server: asyncio.AbstractServer | None = None
        self.held: list[asyncio.StreamWriter] = []

    async def __aenter__(self) -> "Control":
        self.server = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self.server is not None
        # The server's wait_closed waits for every connection, so let each child go first.
        for writer in self.held:
            writer.close()
        self.server.close()
        await asyncio.wait_for(self.server.wait_closed(), timeout=REPORT_TIMEOUT)

    @property
    def port(self) -> int:
        assert self.server is not None
        return int(self.server.sockets[0].getsockname()[1])

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.held.append(writer)
        line = (await reader.readline()).decode().split()
        await self.reports.put((int(line[0]), line[1:]))

    async def next_report(self) -> tuple[int, list[str]]:
        return await asyncio.wait_for(self.reports.get(), timeout=REPORT_TIMEOUT)


def _engine(tmp_path: Path, control: Control) -> ProcessEngine:
    script = tmp_path / "fake_join.py"
    script.write_text(_FAKE_JOIN, encoding="utf-8")
    return ProcessEngine(
        tmp_path / "runner", join_command=[sys.executable, str(script), str(control.port)]
    )


def _launch(name: str) -> Launch:
    return Launch(crew_id=crew_id_of(name), name=name, image="unused", env={})


def _listening(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


@pytest.mark.asyncio
async def test_a_process_runner_refuses_a_second_crew(tmp_path: Path) -> None:
    async with Control() as control:
        engine = _engine(tmp_path, control)
        first_name, second_name = _name(), _name()
        try:
            await engine.start(_launch(first_name))
            first, first_args = await control.next_report()
            assert first_args == list(PROCESS_GATEWAY_ARGS)
            with pytest.raises(SandboxError, match=f"already holds {first_name}"):
                await engine.start(_launch(second_name))
            assert second_name not in engine._children
            assert not engine.home(second_name).exists()
            assert _listening(first)
            # A stopped Crew keeps its data home there, and still holds the runner.
            await engine.stop(first_name)
            with pytest.raises(SandboxError, match="holds one Crew"):
                await engine.start(_launch(second_name))
            await engine.delete(first_name)
            await engine.start(_launch(second_name))
            await control.next_report()
        finally:
            await engine.close()


def test_a_process_crew_starts_from_the_allow_listed_variables_only() -> None:
    runner_env = {
        "PATH": "/usr/bin",
        "LANG": "C.UTF-8",
        "HTTPS_PROXY": "http://proxy.example:3128",
        "no_proxy": "localhost",
        "Path": "C:\\Windows",
        "GITHUB_TOKEN": "ghp_runner_token",
        "AWS_SECRET_ACCESS_KEY": "runner-secret",
        "DOCKER_HOST": "unix:///var/run/docker.sock",
        "KIROCREW_PRIVATE_CREWS_RUNNER_TOKEN": "pcr_runner",
        "HOME": "/home/runner",
    }
    assert process_base_env(runner_env) == {
        "PATH": "/usr/bin",
        "LANG": "C.UTF-8",
        "HTTPS_PROXY": "http://proxy.example:3128",
        "no_proxy": "localhost",
        "Path": "C:\\Windows",
    }


@pytest.mark.asyncio
async def test_a_restarted_crew_binds_a_free_port_again(tmp_path: Path) -> None:
    async with Control() as control:
        engine = _engine(tmp_path, control)
        name = _name()
        try:
            await engine.start(_launch(name))
            await control.next_report()
            first_child = engine._children[name]
            # A start of a running Crew replaces its child; the new one binds whatever
            # port is free, which never collides with a Crew still running.
            await engine.start(_launch(name))
            after, args = await control.next_report()
            assert first_child.returncode is not None
            assert args == list(PROCESS_GATEWAY_ARGS)
            assert _listening(after)
            assert engine._children[name].returncode is None
            observed = await engine.observe()
            assert observed[crew_id_of(name)]["state"] == SANDBOX_RUNNING
        finally:
            await engine.close()


def test_join_hands_the_process_port_choice_to_a_gateway_that_accepts_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "crew"
    environ = {
        ENV_URL: "https://crews.example.com",
        ENV_KEY: "pck_" + secrets.token_urlsafe(32),
        ENV_KIND: "personal",
        ENV_HOME: str(home),
        ENV_RUN_AS: "owner:m-a",
        "PATH": "/usr/bin:/bin",
    }
    monkeypatch.setenv(ENV_HOME, str(home))
    monkeypatch.delenv(ENV_KEY, raising=False)
    calls: list[list[str]] = []

    def exec_(argv: list[str], env: dict[str, str]) -> int:
        calls.append(list(argv))
        return 0

    def offline(url: str, limit: int) -> bytes:
        raise OSError("offline")

    code = join.main(list(PROCESS_GATEWAY_ARGS), environ=environ, exec_=exec_, fetch=offline)
    assert code == 0
    [argv] = calls
    assert argv[-2:] == ["--port", "auto"]
    resolved = _resolve_gateway_args(argparse.Namespace(port=argv[-1], no_open=True))
    assert resolved["port_override"] == "auto"
