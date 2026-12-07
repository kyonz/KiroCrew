"""``kirocrew private-crews runner``: the agent an organization runs on its own machines.

It registers with the server once, using the one-time registration token an
admin minted, and keeps the runner token it gets back in an owner-only file in
its state directory, so a restart never needs a new registration. Then it
long-polls the server for work, does each item with its engine
(:mod:`~kiro_crew.private_crews.sandboxes.runner_engines`), and reports the
outcome together with what it observes of every Crew it holds. While the server
cannot be reached it backs off, up to :data:`BACKOFF_MAX` seconds, and the Crews
it runs keep running.

The server URL must be ``https://`` unless it names this machine's loopback: the
runner token and every crew key travel on that connection.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import platform
import signal
import sys
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional, Sequence
from urllib.parse import urlsplit

import aiohttp

from kiro_crew.atomic_write import atomic_write
from kiro_crew.owner_only_files import mkdirs_owner_only
from kiro_crew.private_crews import ids
from kiro_crew.private_crews.sandboxes.base import SandboxError, short_detail
from kiro_crew.private_crews.sandboxes.runner_engines import (
    ContainerEngine,
    Engine,
    Launch,
    ProcessEngine,
    check_env,
    crew_id_of,
)
from kiro_crew.private_crews.sandboxes.runners import (
    ACTION_DELETE,
    ACTION_START,
    ACTION_STOP,
    LONG_POLL_SECONDS,
    POLL_PATH,
    REGISTER_PATH,
    REPORT_PATH,
)
from kiro_crew.relay_client.protocol import is_loopback_host

logger = logging.getLogger(__name__)

DEFAULT_STATE_DIR = Path("~/.kiro/private-crews-runner")
STATE_FILE = "runner.json"
TOKEN_ENV = "KIROCREW_PRIVATE_CREWS_RUNNER_TOKEN"
#: Crews a container runner runs at once unless ``--capacity`` says otherwise.
DEFAULT_CAPACITY = 4
BACKOFF_MIN = 1.0
BACKOFF_MAX = 60.0
#: Seconds a request may take beyond the long poll itself.
REQUEST_SLACK = 20.0

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_REFUSED = 3


class AgentError(Exception):
    """A setting or answer the runner cannot work with; the message never holds a token."""


class Unauthorized(AgentError):
    """The server refused the runner token: it was deleted or disabled."""


def server_url_problem(url: str) -> Optional[str]:
    try:
        parts = urlsplit(url)
        parts.port  # raises ValueError for a port that is not a number
    except ValueError:
        return "the server URL does not parse"
    if not parts.hostname or parts.username is not None or parts.query or parts.fragment:
        return "the server URL must be a scheme, a host and an optional port"
    if parts.scheme == "https":
        return None
    if parts.scheme == "http" and is_loopback_host(parts.hostname):
        return None
    return "the server URL must be https:// (http:// only on this machine's loopback)"


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.lower()}"


class RunnerState:
    """The runner's identity in ``<state dir>/runner.json``, owner-only."""

    def __init__(self, state_dir: Path) -> None:
        self.dir = state_dir
        self.path = state_dir / STATE_FILE

    def load(self, server: str) -> Optional[tuple[str, str]]:
        """``(runner id, runner token)`` stored for ``server``, if any."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("server") != server:
            return None
        runner_id, token = data.get("runner_id"), data.get("runner_token")
        if isinstance(runner_id, str) and isinstance(token, str) and token:
            return runner_id, token
        return None

    def save(self, server: str, runner_id: str, token: str) -> None:
        mkdirs_owner_only(self.dir)
        body = json.dumps({"server": server, "runner_id": runner_id, "runner_token": token})
        atomic_write(self.path, body.encode("utf-8"), mode=0o600, restrict_to_owner=True)


class RunnerAgent:
    def __init__(
        self,
        *,
        server: str,
        token: str,
        name: str,
        labels: Sequence[str],
        capacity: int,
        state_dir: Path,
        isolation: str,
        engine: Engine,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        long_poll: float = LONG_POLL_SECONDS,
    ) -> None:
        problem = server_url_problem(server)
        if problem:
            raise AgentError(problem)
        self.server = _origin(server)
        self._token = token
        self.name = name
        self.labels = list(labels)
        self.capacity = capacity
        self.state = RunnerState(state_dir)
        self.isolation = isolation
        self.engine = engine
        self.sleep = sleep
        self.long_poll = long_poll
        self.runner_id = ""
        self._runner_token = ""
        self._results: list[dict[str, Any]] = []
        self._stopping = asyncio.Event()

    def __repr__(self) -> str:
        return f"RunnerAgent(server={self.server!r}, name={self.name!r})"

    def info(self) -> dict[str, Any]:
        from kiro_crew import __version__

        return {
            "version": __version__,
            "platform": sys.platform,
            "machine": platform.machine(),
            "engine": self.engine.name,
            "isolation": self.isolation,
        }

    # -- the server ------------------------------------------------------------------
    async def _post(
        self,
        http: aiohttp.ClientSession,
        path: str,
        body: dict[str, Any],
        *,
        bearer: str = "",
        timeout: float = REQUEST_SLACK,
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}
        async with http.post(
            self.server + path,
            json=body,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=timeout),
            allow_redirects=False,
        ) as resp:
            if resp.status == 401:
                raise Unauthorized("the server refused this runner's token")
            try:
                data = await resp.json(content_type=None)
            except (ValueError, aiohttp.ContentTypeError):
                data = None
            if resp.status >= 400 or not isinstance(data, dict):
                message = ""
                if isinstance(data, dict) and isinstance(data.get("error"), dict):
                    message = short_detail(data["error"].get("message") or "")
                raise AgentError(f"{path} answered {resp.status} {message}".strip())
            return data

    async def register(self, http: aiohttp.ClientSession) -> None:
        """Become a runner: the stored identity, else spend the registration token."""
        stored = self.state.load(self.server)
        if stored is not None:
            # Already registered with this server: a used registration token stays spent.
            self.runner_id, self._runner_token = stored
            return
        if self._token.startswith(ids.RUNNER_TOKEN_PREFIX):
            self._runner_token = self._token
            return
        if not self._token.startswith(ids.REGISTRATION_TOKEN_PREFIX):
            raise AgentError("--token must be a registration token (pcreg_...) or a runner token")
        answer = await self._post(
            http,
            REGISTER_PATH,
            {
                "registration_token": self._token,
                "name": self.name,
                "labels": self.labels,
                "capacity": self.capacity,
                "info": self.info(),
            },
        )
        runner_id, token = answer.get("runner_id"), answer.get("runner_token")
        if not isinstance(runner_id, str) or not isinstance(token, str) or not token:
            raise AgentError("the server's registration answer is malformed")
        self.state.save(self.server, runner_id, token)
        self.runner_id, self._runner_token = runner_id, token
        logger.info("registered with %s as runner %s", self.server, runner_id)

    async def cycle(self, http: aiohttp.ClientSession, *, wait: Optional[float] = None) -> int:
        """Report what is done, poll once, do the work it brings; the items done."""
        long_poll = self.long_poll if wait is None else wait
        if self._results:
            await self._post(
                http,
                REPORT_PATH,
                {"results": self._results, "crews": await self._observe()},
                bearer=self._runner_token,
            )
            self._results = []
        answer = await self._post(
            http,
            POLL_PATH,
            {"wait": long_poll, "crews": await self._observe(), "info": self.info()},
            bearer=self._runner_token,
            timeout=long_poll + REQUEST_SLACK,
        )
        work = answer.get("work")
        items = work if isinstance(work, list) else []
        for item in items:
            if isinstance(item, dict):
                self._results.append(await self.do(item))
        if self._results:
            await self._post(
                http,
                REPORT_PATH,
                {"results": self._results, "crews": await self._observe()},
                bearer=self._runner_token,
            )
            self._results = []
        return len(items)

    async def _observe(self) -> dict[str, dict[str, str]]:
        try:
            return await self.engine.observe()
        except SandboxError as exc:
            logger.warning("could not list this runner's Crews: %s", exc)
            return {}

    async def do(self, item: dict[str, Any]) -> dict[str, Any]:
        """Do one work item; the result the server is told (never a secret)."""
        work_id = item.get("id")
        action = item.get("action")
        raw_payload = item.get("payload")
        payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
        try:
            name = str(payload.get("name", ""))
            if crew_id_of(name) != item.get("crew_id"):
                raise SandboxError("the work names another Crew's sandbox")
            if action == ACTION_START:
                detail = await self.engine.start(self._launch(item, payload, name))
            elif action == ACTION_STOP:
                detail = await self.engine.stop(name)
            elif action == ACTION_DELETE:
                detail = await self.engine.delete(name)
            else:
                raise SandboxError(f"unknown work {action!r}")
        except SandboxError as exc:
            logger.warning("work %s (%s) failed: %s", work_id, action, exc)
            return {"id": work_id, "ok": False, "detail": short_detail(exc)}
        return {"id": work_id, "ok": True, "detail": short_detail(detail)}

    def _launch(self, item: dict[str, Any], payload: dict[str, Any], name: str) -> Launch:
        isolation = payload.get("isolation") or "container"
        if isolation != self.isolation:
            raise SandboxError(f"this runner runs {self.isolation} isolation, not {isolation}")
        env_raw = payload.get("env")
        secrets_raw = item.get("secrets")
        if not isinstance(env_raw, dict) or not isinstance(secrets_raw, dict):
            raise SandboxError("the start work carries no launch environment")
        env = check_env(env_raw)
        env.update(check_env(secrets_raw))
        raw_resources = payload.get("resources")
        resources: dict[str, Any] = raw_resources if isinstance(raw_resources, dict) else {}
        return Launch(
            crew_id=crew_id_of(name),
            name=name,
            image=str(payload.get("image", "")),
            env=env,
            cpu=str(resources.get("cpu") or ""),
            memory=str(resources.get("memory") or ""),
        )

    # -- the loop --------------------------------------------------------------------
    def stop(self) -> None:
        self._stopping.set()

    async def run(self, http: Optional[aiohttp.ClientSession] = None) -> int:
        owned = http is None
        session = http or aiohttp.ClientSession()
        backoff = BACKOFF_MIN
        try:
            while not self._stopping.is_set():
                try:
                    if not self._runner_token:
                        await self.register(session)
                    await self.cycle(session)
                    backoff = BACKOFF_MIN
                except Unauthorized as exc:
                    logger.error("%s; register this runner again", exc)
                    return EXIT_REFUSED
                except (aiohttp.ClientError, asyncio.TimeoutError, AgentError) as exc:
                    logger.warning(
                        "the server is unreachable (%s); retrying in %.0fs",
                        short_detail(exc) or type(exc).__name__,
                        backoff,
                    )
                    await self._pause(backoff)
                    backoff = min(backoff * 2, BACKOFF_MAX)
            return EXIT_OK
        finally:
            if owned:
                await session.close()
            await self.engine.close()

    async def _pause(self, seconds: float) -> None:
        stopping = asyncio.ensure_future(self._stopping.wait())
        try:
            await asyncio.wait(
                {stopping, asyncio.ensure_future(self.sleep(seconds))},
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            stopping.cancel()


# -- the command ------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kirocrew private-crews runner",
        description="Run Private Shared Crews sandboxes on this machine for a server.",
    )
    parser.add_argument("--server", required=True, help="the server's public URL")
    parser.add_argument(
        "--token",
        default="",
        help=f"a registration token (pcreg_...) or runner token; or set {TOKEN_ENV}",
    )
    parser.add_argument("--name", default=platform.node() or "runner", help="this runner's name")
    parser.add_argument(
        "--labels",
        default="",
        help="comma-separated labels profiles can ask for, each one the registration token grants",
    )
    parser.add_argument(
        "--capacity",
        type=int,
        default=None,
        help=f"the most Crews it runs at once (default {DEFAULT_CAPACITY};"
        " a process runner holds one)",
    )
    parser.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR), help="where it keeps state")
    parser.add_argument("--isolation", choices=("container", "process"), default="container")
    parser.add_argument("--engine", choices=("docker", "podman"), default="docker")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    token = args.token or os.environ.get(TOKEN_ENV, "")
    state_dir = Path(args.state_dir).expanduser().resolve()
    labels = [label.strip().lower() for label in args.labels.split(",") if label.strip()]
    capacity = args.capacity
    if args.isolation == "process":
        if capacity not in (None, 1):
            print(
                "kirocrew private-crews runner: a process runner holds one Crew, since its"
                " Crews would share one operating system user; use --capacity 1 or containers",
                file=sys.stderr,
            )
            return EXIT_USAGE
        capacity = 1
    try:
        mkdirs_owner_only(state_dir)
        engine: Engine = (
            ProcessEngine(state_dir)
            if args.isolation == "process"
            else ContainerEngine(args.engine, state_dir)
        )
        if not token and RunnerState(state_dir).load(_origin(args.server)) is None:
            raise AgentError(f"--token (or {TOKEN_ENV}) is required to register")
        agent = RunnerAgent(
            server=args.server,
            token=token,
            name=args.name,
            labels=labels,
            capacity=DEFAULT_CAPACITY if capacity is None else capacity,
            state_dir=state_dir,
            isolation=args.isolation,
            engine=engine,
        )
    except (AgentError, SandboxError, OSError) as exc:
        print(f"kirocrew private-crews runner: {short_detail(exc)}", file=sys.stderr)
        return EXIT_USAGE
    return asyncio.run(_serve(agent))


async def _serve(agent: RunnerAgent) -> int:
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
            loop.add_signal_handler(signum, agent.stop)
    return await agent.run()
