"""``kirocrew private-crews join``: turn a fresh sandbox into a Crew hosted by the server.

Every sandbox backend starts this with the launch environment of spec section 4
(:func:`~kiro_crew.private_crews.sandboxes.base.launch_env`). It:

1. reads and checks that environment: the server URL is ``https://`` unless it is
   loopback, the crew key has the key's shape, the data home is absolute, and the
   run-as names the owner or a service account;
2. stores the crew key in the Crew's secrets vault (``secret://`` + :data:`VAULT_NAME`).
   The vault is a sandbox-hidden leaf of the data home, so the agent the Crew runs
   cannot read the key that leases its relay endpoint, where a plain file in the
   data home would be readable to it;
3. settles the Kiro identity the Crew runs on (:mod:`.join_identity`): a stored
   Kiro Crew sign-in is removed when the Crew runs on a service account, or its
   run-as changed since the last start, so the launch's ``KIRO_API_KEY`` is the
   one that signs in;
4. on a first run (no ``config.json`` yet) seeds the agent sandbox posture the
   container image's own entrypoint seeds (``agent.sandbox: auto``, plus the
   unsandboxed opt-in only when ``KIROCREW_ALLOW_UNSANDBOXED=1`` says so);
5. writes the relay settings through the locked config writer:
   ``tunnel.relay_enabled``, ``tunnel.relay_lease_url`` (``<url>/cps``),
   ``tunnel.relay_lease_credential`` and ``tunnel.relay_lease_token_type``
   (``API_KEY``); in the same write, the organization's branding from the
   server's public ``/api/v1/info`` (``dashboard.white_label`` and its
   ``managed_fields``) and the consoles the launch contract allows to embed the
   Crew (``dashboard.embedding``), both from :mod:`.join_seed`, so an
   organization's change reaches the Crew at its next start; and, when the
   launch carries ``KIRO_API_KEY``, ``agent.kas_api_key_sign_in``;
6. runs ``kirocrew gateway`` in the foreground with ``KIROCREW_RELAY_LEASE_HOSTS``
   naming the server and, for a team Crew, ``KIROCREW_SHARED_CREW_PREVIEW=1``, and
   with the key taken out of its environment. On POSIX the gateway replaces this
   process (under ``tini`` when this process is a container's PID 1, so the
   gateway's children are reaped); on Windows it is a child this process waits on.

It never prints the key.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence
from urllib.parse import urlsplit

from kiro_crew.private_crews.config import RUN_AS_OWNER, RUN_AS_SERVICE_PREFIX
from kiro_crew.private_crews.sandboxes import join_identity, join_seed
from kiro_crew.private_crews.sandboxes.base import (
    ENV_HOME,
    ENV_KEY,
    ENV_KIND,
    ENV_LEASE_HOSTS,
    ENV_RUN_AS,
    ENV_SHARED_CREW_PREVIEW,
    ENV_URL,
)
from kiro_crew.private_crews.store import CREW_KINDS, KIND_TEAM
from kiro_crew.relay_client.lease import (
    SECRET_URI_PREFIX,
    TOKEN_TYPE_API_KEY,
    lease_url_problem,
)
from kiro_crew.relay_client.protocol import is_loopback_host

#: The vault entry the crew key is stored under.
VAULT_NAME = "private-crews-crew-key"
CREDENTIAL_REF = SECRET_URI_PREFIX + VAULT_NAME
ALLOW_UNSANDBOXED_ENV = "KIROCREW_ALLOW_UNSANDBOXED"

EXIT_USAGE = 2

_KEY_RE = re.compile(r"pck_[A-Za-z0-9_-]{40,64}")


class JoinError(Exception):
    """A launch environment ``join`` must not act on; the message never holds the key."""


@dataclass(frozen=True)
class Launch:
    url: str
    kind: str
    home: Path
    key: str = field(repr=False)

    @property
    def lease_url(self) -> str:
        return self.url + "/cps"

    @property
    def host(self) -> str:
        return urlsplit(self.url).hostname or ""


def read_launch(environ: Mapping[str, str]) -> Launch:
    """The launch environment, checked; :class:`JoinError` names what is wrong."""
    url = environ.get(ENV_URL, "").strip().rstrip("/")
    key = environ.get(ENV_KEY, "").strip()
    kind = environ.get(ENV_KIND, "").strip()
    home = environ.get(ENV_HOME, "").strip()
    if not url:
        raise JoinError(f"{ENV_URL} is not set")
    try:
        parts = urlsplit(url)
        parts.port  # raises ValueError for a port that is not a number
    except ValueError:
        raise JoinError(f"{ENV_URL} does not parse") from None
    if parts.path or parts.query or parts.fragment or parts.username is not None:
        raise JoinError(f"{ENV_URL} must be the server's origin, with no path")
    problem = lease_url_problem(url + "/cps")
    if problem is not None:
        raise JoinError(f"{ENV_URL}: {problem}")
    if not _KEY_RE.fullmatch(key):
        raise JoinError(f"{ENV_KEY} is missing or is not a crew key")
    if kind not in CREW_KINDS:
        raise JoinError(f"{ENV_KIND} must be one of {', '.join(CREW_KINDS)}")
    if not home or not os.path.isabs(home):
        raise JoinError(f"{ENV_HOME} must be an absolute path")
    if (
        not environ.get(ENV_RUN_AS, "")
        .strip()
        .startswith((RUN_AS_OWNER + ":", RUN_AS_SERVICE_PREFIX))
    ):
        raise JoinError(f"{ENV_RUN_AS} must name the owner or a service account")
    return Launch(url=url, kind=kind, home=Path(home), key=key)


def store_key(launch: Launch) -> None:
    from kiro_crew.owner_only_files import mkdirs_owner_only
    from kiro_crew.secrets import SecretVault

    mkdirs_owner_only(launch.home)
    SecretVault(launch.home).set_sync(VAULT_NAME, launch.key)


def _first_run_config(environ: Mapping[str, str]) -> dict[str, Any]:
    agent: dict[str, Any] = {"sandbox": "auto"}
    if environ.get(ALLOW_UNSANDBOXED_ENV) == "1":
        agent["sandbox_allow_unsandboxed_exec"] = True
    return {"agent": agent}


def write_config(
    launch: Launch,
    environ: Mapping[str, str],
    branding: Optional[join_seed.PreparedBranding] = None,
) -> None:
    """Seed a first run, then set the relay, branding and embedding, under the config lock.

    *branding* ``None`` (the server's branding could not be read) leaves
    ``dashboard.white_label`` as it is. A logo it stored that the config did not
    take is removed; once it is taken, the logos it replaced are.
    """
    from kiro_crew.config.loader import update_config_locked

    path = launch.home / "config.json"
    first_run = not path.exists()
    origins = join_seed.embedding_origins(environ)
    previous_logo = [""]

    def mutate(current: dict) -> dict:
        if first_run and not current:
            current.update(_first_run_config(environ))
        tunnel = current.get("tunnel")
        if not isinstance(tunnel, dict):
            tunnel = current["tunnel"] = {}
        tunnel.update(
            {
                "relay_enabled": True,
                "relay_lease_url": launch.lease_url,
                "relay_lease_credential": CREDENTIAL_REF,
                "relay_lease_token_type": TOKEN_TYPE_API_KEY,
            }
        )
        if branding is not None:
            previous_logo[0] = join_seed.apply_branding(current, branding)
        join_seed.apply_embedding(current, origins)
        join_identity.apply_api_key_flag(current, environ)
        return current

    logo = branding.logo if branding is not None else None
    if logo is None:
        update_config_locked(path, mutate=mutate)
        return
    from kiro_crew.white_label import assets

    try:
        update_config_locked(path, mutate=mutate)
    except BaseException:
        assets.remove_other_assets("logo", keep=previous_logo[0])
        raise
    assets.remove_other_assets("logo", keep=logo)


def gateway_env(launch: Launch, environ: Mapping[str, str]) -> dict[str, str]:
    """The gateway's environment: the launch's, less the key, plus what the relay needs."""
    env = {k: v for k, v in environ.items() if k != ENV_KEY}
    env[ENV_HOME] = str(launch.home)
    if not is_loopback_host(launch.host):
        hosts = [h.strip() for h in env.get(ENV_LEASE_HOSTS, "").split(",") if h.strip()]
        if launch.host.lower() not in (h.lower() for h in hosts):
            hosts.append(launch.host.lower())
        env[ENV_LEASE_HOSTS] = ",".join(hosts)
    if launch.kind == KIND_TEAM:
        env[ENV_SHARED_CREW_PREVIEW] = "1"
    return env


def gateway_argv(extra: Sequence[str] = (), *, pid: Optional[int] = None) -> list[str]:
    """``kirocrew gateway --no-open``, under ``tini`` when this is a container's PID 1."""
    kirocrew = shutil.which("kirocrew")
    argv = [kirocrew, "gateway"] if kirocrew else [sys.executable, "-m", "kiro_crew", "gateway"]
    argv += ["--no-open", *extra]
    tini = shutil.which("tini")
    if (os.getpid() if pid is None else pid) == 1 and tini:
        argv = [tini, "--", *argv]
    return argv


def _exec(argv: list[str], env: dict[str, str]) -> int:
    if os.name == "nt":
        return subprocess.call(argv, env=env)
    os.execvpe(argv[0], argv, env)
    return 0  # pragma: no cover - execvpe does not return


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kirocrew private-crews join",
        description=(
            "Start this sandbox's Crew, hosted by a Private Shared Crews server. "
            "Reads the launch environment the server's sandbox backend sets."
        ),
    )
    parser.add_argument(
        "gateway_args",
        nargs=argparse.REMAINDER,
        help="arguments passed on to kirocrew gateway, after --",
    )
    return parser


def main(
    argv: Optional[Sequence[str]] = None,
    *,
    environ: Optional[Mapping[str, str]] = None,
    exec_: Callable[[list[str], dict[str, str]], int] = _exec,
    fetch: join_seed.Fetch = join_seed.http_get,
    sign_out: Callable[[], bool] = join_identity.sign_out_stored,
) -> int:
    args = build_parser().parse_args(argv)
    extra = [a for a in args.gateway_args if a != "--"]
    env_in = dict(os.environ if environ is None else environ)
    try:
        launch = read_launch(env_in)
    except JoinError as exc:
        print(f"kirocrew private-crews join: {exc}", file=sys.stderr)
        return EXIT_USAGE
    # The config writer and the vault find the data home through the environment.
    os.environ[ENV_HOME] = str(launch.home)
    os.environ.pop(ENV_KEY, None)
    try:
        store_key(launch)
        join_identity.settle_sign_in(launch.home, env_in, sign_out=sign_out)
        write_config(launch, env_in, join_seed.prepare_branding(launch.url, fetch))
    except Exception as exc:  # noqa: BLE001 - reported by kind; the key never prints
        print(
            f"kirocrew private-crews join: could not prepare the data home ({type(exc).__name__})",
            file=sys.stderr,
        )
        return 1
    print(f"kirocrew private-crews join: starting the {launch.kind} Crew for {launch.url}")
    sys.stdout.flush()
    return exec_(gateway_argv(extra), gateway_env(launch, env_in))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
