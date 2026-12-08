"""How a registered runner runs Crews on its own machine: containers or child processes.

:class:`ContainerEngine` runs each Crew as a ``docker`` or ``podman`` container
named for it (``kc-...``), with a named volume for its home, restarted by the
engine unless stopped, on a bridge network of its own (``kc-...-net``), so one
Crew's container cannot reach another's ports. That network still reaches the
runner host and its link-local range: blocking the cloud metadata endpoint is the
runner host's firewall's job (see the spec's "Network isolation"). The launch environment, crew key included, goes through
an ``--env-file`` written owner-only and deleted the moment ``run`` returns, so
it is never on a command line any user of the machine can list.

:class:`ProcessEngine` runs each Crew as a child process of the runner
(``kirocrew private-crews join``) under its own data home in the runner's state
directory, for a machine with no container engine. That is no isolation from the
runner beyond the data home: the Crew runs as the runner's operating system user
and its agent can read the runner token in ``runner.json``, so the organization
chooses it per profile (``runner.isolation: process``) and a process runner holds
one Crew. The server dedicates the runner to the first process Crew it places
there (``runners.RunnerBackend._pick``), and :meth:`ProcessEngine.start` refuses a
Crew while another Crew's folder is in its state directory. The Crew starts from
an allow-list of the runner's environment (:data:`PROCESS_ENV_KEYS`: the path,
locale, temp folders, proxies and CA bundles) plus its launch environment, so a
token the runner was started with never reaches the Crew's agent. Each Crew still gets its own ``HOME`` beside its
data home (:data:`PROCESS_USER_HOME`), as a container Crew has its volume's: an
agent harness that keeps its sign-in under the home (Codex, Claude Code, GitHub
Copilot CLI and the rest) then keeps it with that Crew, kept on stop and removed on
delete, instead of in the runner user's home, where one person's sign-in would
sign every Crew on the runner in. Each also gets its own port: the gateway is
started with ``--port auto`` (:data:`PROCESS_GATEWAY_ARGS`) and binds whatever free
port the operating system hands it, since every Crew on the runner shares one network
and a fixed default port would let only the first of them start. Nothing outside the
Crew needs that port: the Crew reaches the server outbound, and its relay leg dials
the port the gateway reports it bound (``KIROCREW_BOUND_PORT``). A container Crew
keeps the default port inside its own network namespace.

Both act only on names :func:`~kiro_crew.private_crews.sandboxes.base.checked_name`
accepts, and :meth:`observe` reports each Crew they hold by its id, which the name
encodes.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Protocol, Sequence

from kiro_crew import platform_compat
from kiro_crew.owner_only_files import (
    mkdirs_owner_only,
    open_log_for_append_owner_only,
    restrict_file_to_owner_soft,
    write_text_owner_only,
)
from kiro_crew.private_crews.sandboxes.base import (
    CONTAINER_HOME,
    CREW_LABEL,
    ENV_HOME,
    MANAGED_BY,
    MANAGED_BY_LABEL,
    SANDBOX_FAILED,
    SANDBOX_RUNNING,
    SANDBOX_STARTING,
    SANDBOX_STOPPED,
    SandboxError,
    checked_name,
    launch_stop_grace,
    short_detail,
    stop_grace_seconds,
)

#: The longest one engine command may take.
COMMAND_TIMEOUT = 300.0
#: Seconds a Crew whose launch names no drain gets to stop before it is killed.
#: A launch that names one gets its drain plus this (``launch_stop_grace``).
STOP_GRACE = stop_grace_seconds(0)
#: The suffix of a container Crew's own network's name.
NETWORK_SUFFIX = "-net"
#: Output kept from a failed command, for the detail the owner sees.
_OUTPUT_KEEP = 2000

_ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
_IMAGE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:@+-]{0,511}")
_CPU_RE = re.compile(r"(\d+(?:\.\d+)?)(m?)")
_MEMORY_RE = re.compile(r"(\d+)(Ki|Mi|Gi|Ti|k|m|g|K|M|G)?")


@dataclass(frozen=True)
class Launch:
    """One ``start`` work item, checked."""

    crew_id: str
    name: str
    image: str
    env: Mapping[str, str]
    cpu: str = ""
    memory: str = ""

    def __repr__(self) -> str:
        return f"Launch(crew_id={self.crew_id!r}, name={self.name!r}, image={self.image!r})"


def crew_id_of(name: str) -> str:
    """The Crew id a sandbox name encodes (the inverse of ``sandbox_name``)."""
    return "c-" + checked_name(name)[3:]


def check_env(env: Mapping[str, Any]) -> dict[str, str]:
    """``env`` if every name is a variable name and every value one line of text."""
    out: dict[str, str] = {}
    for key, value in env.items():
        if not isinstance(key, str) or not _ENV_NAME_RE.fullmatch(key):
            raise SandboxError("the launch environment has an invalid variable name")
        if not isinstance(value, str) or any(c in value for c in "\x00\r\n"):
            raise SandboxError(f"the launch variable {key} must be one line of text")
        out[key] = value
    return out


def check_image(image: object) -> str:
    """A container image reference; never anything an engine would read as an option."""
    if not isinstance(image, str) or not _IMAGE_RE.fullmatch(image):
        raise SandboxError("the Crew image is not a valid image reference")
    return image


def docker_cpus(cpu: str) -> str:
    """A Kubernetes-style CPU quantity (``2``, ``500m``) as ``--cpus`` takes it."""
    match = _CPU_RE.fullmatch(cpu.strip())
    if not match:
        raise SandboxError(f"the cpu setting {cpu!r} is not a CPU quantity")
    value = float(match.group(1)) / (1000 if match.group(2) else 1)
    return f"{value:g}"


def docker_memory(memory: str) -> str:
    """A Kubernetes-style memory quantity (``4Gi``, ``512Mi``) as ``--memory`` takes it."""
    match = _MEMORY_RE.fullmatch(memory.strip())
    if not match:
        raise SandboxError(f"the memory setting {memory!r} is not a memory quantity")
    unit = {"Ki": "k", "Mi": "m", "Gi": "g", "Ti": "t", None: "b"}.get(match.group(2))
    if unit is None:
        unit = (match.group(2) or "").lower()
    if unit == "t":
        return f"{int(match.group(1)) * 1024}g"
    return match.group(1) + unit


class Engine(Protocol):
    name: str

    async def start(self, launch: Launch) -> str: ...

    async def stop(self, name: str) -> str: ...

    async def delete(self, name: str) -> str: ...

    async def observe(self) -> dict[str, dict[str, str]]: ...

    async def close(self) -> None: ...


async def run_command(argv: Sequence[str], *, timeout: float = COMMAND_TIMEOUT) -> tuple[int, str]:
    """Run ``argv`` (no shell); its exit code and its output, decoded as UTF-8."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    except OSError as exc:
        raise SandboxError(
            f"{Path(argv[0]).name} could not be run ({type(exc).__name__})"
        ) from None
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        await platform_compat.kill_and_reap(proc)
        raise SandboxError(f"{Path(argv[0]).name} {argv[1]} did not finish in time") from None
    text = (out or b"").decode("utf-8", errors="replace")
    return proc.returncode if proc.returncode is not None else -1, text


class ContainerEngine:
    """Crews as ``docker``/``podman`` containers; see the module docstring."""

    def __init__(self, engine: str, state_dir: Path) -> None:
        found = shutil.which(engine)
        if found is None:
            raise SandboxError(f"{engine} is not installed on this runner")
        self.name = engine
        self.binary = found
        self.state_dir = state_dir
        self.scratch = state_dir / "launch"

    async def _run(
        self, *args: str, ok_codes: tuple[int, ...] = (0,), timeout: float = COMMAND_TIMEOUT
    ) -> str:
        code, out = await run_command([self.binary, *args], timeout=timeout)
        if code not in ok_codes:
            raise SandboxError(
                f"{self.name} {args[0]} failed: {short_detail(out[-_OUTPUT_KEEP:]) or code}"
            )
        return out

    async def start(self, launch: Launch) -> str:
        name = checked_name(launch.name)
        image = check_image(launch.image)
        env = check_env(launch.env)
        # A start always runs a fresh container: the key it held is spent.
        await self._run("rm", "-f", name, ok_codes=(0, 1))
        network = await self._network(name)
        argv = [
            "run",
            "--detach",
            "--name",
            name,
            "--restart",
            "unless-stopped",
            "--label",
            f"{MANAGED_BY_LABEL}={MANAGED_BY}",
            "--label",
            f"{CREW_LABEL}={launch.crew_id}",
            "--security-opt",
            "no-new-privileges",
            # The gateway drains on SIGTERM: every stop of this container, ours or
            # an operator's, waits for the drain and the shutdown after it.
            "--stop-timeout",
            str(launch_stop_grace(launch.env)),
            "--volume",
            f"{name}-data:{CONTAINER_HOME}",
            "--network",
            network,
        ]
        if launch.cpu:
            argv += ["--cpus", docker_cpus(launch.cpu)]
        if launch.memory:
            argv += ["--memory", docker_memory(launch.memory)]
        mkdirs_owner_only(self.scratch)
        env_file = self.scratch / f"{name}-{uuid.uuid4().hex}.env"
        try:
            write_text_owner_only(env_file, "".join(f"{k}={v}\n" for k, v in env.items()))
            restrict_file_to_owner_soft(env_file)
            await self._run(*argv, "--env-file", str(env_file), image)
        finally:
            with contextlib.suppress(FileNotFoundError):
                env_file.unlink()
        return f"container {name} started"

    async def _network(self, name: str) -> str:
        """The Crew's own bridge network, created when missing."""
        network = f"{name}{NETWORK_SUFFIX}"
        code, _ = await run_command([self.binary, "network", "inspect", network])
        if code != 0:
            await self._run(
                "network",
                "create",
                "--label",
                f"{MANAGED_BY_LABEL}={MANAGED_BY}",
                "--label",
                f"{CREW_LABEL}={crew_id_of(name)}",
                network,
            )
        return network

    async def _stop_timeout(self, name: str) -> int:
        """The container's own stop timeout, set at its start; :data:`STOP_GRACE` if unreadable."""
        code, out = await run_command(
            [self.binary, "inspect", "--format", "{{.Config.StopTimeout}}", name]
        )
        text = out.strip()
        return int(text) if code == 0 and text.isdigit() else STOP_GRACE

    async def stop(self, name: str) -> str:
        name = checked_name(name)
        grace = await self._stop_timeout(name)
        await self._run(
            "stop",
            "--time",
            str(grace),
            name,
            ok_codes=(0, 1),
            timeout=max(COMMAND_TIMEOUT, grace + COMMAND_TIMEOUT),
        )
        await self._run("rm", "-f", name, ok_codes=(0, 1))
        return f"container {name} stopped; its volume is kept"

    async def delete(self, name: str) -> str:
        name = checked_name(name)
        await self._run("rm", "-f", name, ok_codes=(0, 1))
        await self._run("volume", "rm", "-f", f"{name}-data", ok_codes=(0, 1))
        await self._run("network", "rm", f"{name}{NETWORK_SUFFIX}", ok_codes=(0, 1))
        return f"container {name}, its volume and its network removed"

    async def observe(self) -> dict[str, dict[str, str]]:
        out = await self._run(
            "ps",
            "--all",
            "--filter",
            f"label={MANAGED_BY_LABEL}={MANAGED_BY}",
            "--format",
            "{{.Names}}\t{{.State}}\t{{.Status}}",
        )
        seen: dict[str, dict[str, str]] = {}
        for line in out.splitlines():
            parts = line.strip().split("\t")
            if len(parts) < 2:
                continue
            try:
                crew_id = crew_id_of(parts[0].lstrip("/"))
            except SandboxError:
                continue
            state = parts[1].strip().lower()
            status = parts[2].strip() if len(parts) > 2 else ""
            if state == "running":
                seen[crew_id] = {"state": SANDBOX_RUNNING, "detail": ""}
            elif state in ("created", "configured", "initialized"):
                seen[crew_id] = {"state": SANDBOX_STARTING, "detail": status}
            elif state == "restarting":
                seen[crew_id] = {"state": SANDBOX_FAILED, "detail": f"keeps restarting: {status}"}
            else:
                seen[crew_id] = {"state": SANDBOX_STOPPED, "detail": status}
        return seen

    async def close(self) -> None:
        """Containers outlive the runner process: the engine restarts them."""


#: The folder under a process Crew's state folder that is its ``HOME``.
PROCESS_USER_HOME = "user"
#: The runner's own variables a process Crew starts with, compared upper-cased (an
#: environment on Windows is case-insensitive): how to find programs, the locale and
#: time zone, temp folders, the operating system's own folders on Windows, where the
#: runner's own interpreter finds ``kiro_crew`` (so ``join`` runs the same version),
#: and how to reach the server through a proxy or a private CA. Nothing else passes, so a
#: credential the runner was started with is not handed to the Crew's agent.
PROCESS_ENV_KEYS = frozenset(
    {
        "PATH",
        "PATHEXT",
        "LANG",
        "LANGUAGE",
        "LC_ALL",
        "LC_CTYPE",
        "LC_MESSAGES",
        "TZ",
        "TMPDIR",
        "TEMP",
        "TMP",
        "USER",
        "LOGNAME",
        # Windows' USER: without it getpass.getuser() falls through to ``pwd``,
        # which Windows lacks, and every handler that names the user fails.
        "USERNAME",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "NODE_EXTRA_CA_CERTS",
        "PYTHONPATH",
        "PYTHONHOME",
        "VIRTUAL_ENV",
    }
)


def process_base_env(environ: Mapping[str, str]) -> dict[str, str]:
    """The part of the runner's ``environ`` a process Crew starts from."""
    return {k: v for k, v in environ.items() if k.upper() in PROCESS_ENV_KEYS}


#: What ``join`` passes on to a process Crew's gateway: an ephemeral port of its own.
PROCESS_GATEWAY_ARGS = ("--", "--port", "auto")


class ProcessEngine:
    """Crews as supervised child processes; see the module docstring."""

    name = "process"

    def __init__(self, state_dir: Path, join_command: Optional[Sequence[str]] = None) -> None:
        self.state_dir = state_dir
        self.join_command = list(join_command or default_join_command())
        self._children: dict[str, asyncio.subprocess.Process] = {}
        #: Each child's stop grace, from the drain its launch names.
        self._graces: dict[str, int] = {}

    def home(self, name: str) -> Path:
        return self.state_dir / "crews" / checked_name(name)

    def _other_crew(self, name: str) -> str:
        """Another Crew's folder in the state directory, or ``""``."""
        crews = self.state_dir / "crews"
        try:
            entries = sorted(p.name for p in crews.iterdir())
        except FileNotFoundError:
            return ""
        return next((entry for entry in entries if entry != name), "")

    async def start(self, launch: Launch) -> str:
        name = checked_name(launch.name)
        env = check_env(launch.env)
        other = await asyncio.to_thread(self._other_crew, name)
        if other:
            raise SandboxError(
                f"this process runner already holds {other}: its Crews run as one"
                " operating system user and could read each other's data and the runner"
                " token, so it holds one Crew. Register another runner for this Crew"
            )
        await self._stop_child(name)
        root = self.home(name)
        data_home = root / "home"
        user_home = root / PROCESS_USER_HOME
        mkdirs_owner_only(data_home)
        mkdirs_owner_only(user_home)
        child_env = process_base_env(os.environ)
        child_env.update(env)
        child_env[ENV_HOME] = str(data_home)
        child_env["HOME"] = str(user_home)
        if platform_compat.IS_WINDOWS:
            child_env["USERPROFILE"] = str(user_home)
        with open_log_for_append_owner_only(root / "join.log") as log:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *self.join_command,
                    *PROCESS_GATEWAY_ARGS,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    env=child_env,
                    cwd=str(root),
                    start_new_session=platform_compat.IS_POSIX,
                )
            except OSError as exc:
                raise SandboxError(
                    f"the Crew could not be started ({type(exc).__name__})"
                ) from None
        self._children[name] = proc
        self._graces[name] = launch_stop_grace(env)
        return f"process {proc.pid} started"

    async def _stop_child(self, name: str) -> bool:
        proc = self._children.pop(name, None)
        grace = self._graces.pop(name, STOP_GRACE)
        if proc is None:
            return False
        if proc.returncode is None:
            await platform_compat.terminate_and_reap(proc, grace=grace)
        return True

    async def stop(self, name: str) -> str:
        name = checked_name(name)
        await self._stop_child(name)
        return "process stopped; its data home is kept"

    async def delete(self, name: str) -> str:
        name = checked_name(name)
        await self._stop_child(name)
        root = self.home(name)
        if root.exists():
            await asyncio.to_thread(shutil.rmtree, root)
        return "process stopped and its data home removed"

    async def observe(self) -> dict[str, dict[str, str]]:
        seen: dict[str, dict[str, str]] = {}
        for name, proc in self._children.items():
            if proc.returncode is None:
                seen[crew_id_of(name)] = {"state": SANDBOX_RUNNING, "detail": ""}
            else:
                seen[crew_id_of(name)] = {
                    "state": SANDBOX_FAILED,
                    "detail": f"the Crew exited with code {proc.returncode}",
                }
        return seen

    async def close(self) -> None:
        for name in list(self._children):
            await self._stop_child(name)


def default_join_command() -> list[str]:
    """``kirocrew private-crews join`` with this interpreter, so the versions match."""
    return [sys.executable, "-m", "kiro_crew", "private-crews", "join"]
