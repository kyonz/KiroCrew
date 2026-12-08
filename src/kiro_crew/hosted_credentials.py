"""What a hosted Crew holds that its owner signed in with, reported to its server as labels.

Every Crew a Private Shared Crews server hosts can be shared, and once it is,
every teammate's chat starts agent processes in the same Crew, under the same
home, with the same environment. Whatever the owner signed the Crew in with is
then within reach of each teammate's agent: read outright (a harness's login
file, an SSH key, a git credential), or used (a Kiro sign-in or a connector's
token, which the agent spends without seeing). The server asks the owner to
confirm that before it adds a share (``private_crews.share_credentials``), so it
has to know what the Crew holds. This module is the Crew's half:

* :func:`inventory` looks, best effort, for the credentials a person's own
  sign-in leaves in the Crew and answers one **label** per kind, never a path,
  a value or a hint of one. The labels are :data:`CREW_LABELS`, plus
  ``harness_login:<harness>`` for each agent harness whose own login file
  (``AgentAuthDeclaration.credential_leaves``) is in the home.
* :class:`CredentialReporter` sends them to the server that launched the Crew
  (``POST <KIROCREW_PRIVATE_CREWS_URL>/cps``, operation
  :data:`REPORT_TARGET`, the crew key as bearer, as the lease renewal does) when
  the gateway starts and whenever they change, checked every
  :data:`CHECK_SECONDS`. It runs only on a Crew whose launch names its server
  (``hosted_sign_in.hosting``); nothing else ever reports.

A label is what a person reads in the share warning. It is never trusted for
access: a Crew that under-reports only weakens its own owner's warning, and the
server adds what it knows itself (the owner's stored Kiro key).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

#: The Crew's own Kiro sign-in (the default engine's, or kiro-cli's): teammates'
#: work runs on that account.
LABEL_KIRO_SIGN_IN = "kiro_sign_in"
#: A harness's limited token (Claude Code's ``setup-token``), in the Crew's vault.
LABEL_LIMITED_TOKEN = "limited_token"
#: A provider key a harness card stored (Strands, DeepSeek Harness).
LABEL_HARNESS_KEY = "harness_key"
#: ``~/.git-credentials`` or git's XDG credential file.
LABEL_GIT_CREDENTIALS = "git_credentials"
#: The GitHub CLI's stored sign-in.
LABEL_GITHUB_CLI = "github_cli"
#: A private key under ``~/.ssh``.
LABEL_SSH_KEYS = "ssh_keys"
#: An MCP server configured with an environment or headers, or a connector's token.
LABEL_MCP_TOKENS = "mcp_tokens"
#: Prefix of a harness's own login file being present: ``harness_login:<harness>``.
HARNESS_LOGIN_PREFIX = "harness_login:"

CREW_LABELS = frozenset(
    {
        LABEL_KIRO_SIGN_IN,
        LABEL_LIMITED_TOKEN,
        LABEL_HARNESS_KEY,
        LABEL_GIT_CREDENTIALS,
        LABEL_GITHUB_CLI,
        LABEL_SSH_KEYS,
        LABEL_MCP_TOKENS,
    }
)
#: A harness id as ``agent.acp_backend`` spells it.
HARNESS_ID_RE = re.compile(r"\A[a-z0-9][a-z0-9_-]{0,31}\Z")
#: The most labels one report carries.
MAX_LABELS = 32

REPORT_TARGET = "KiroControlPlaneBearerService.ReportCrewCredentials"
CHECK_SECONDS = 60.0
#: A report that failed is retried on the next check; a quiet Crew re-sends this often.
RESEND_SECONDS = 3600.0
_REQUEST_TIMEOUT_SECONDS = 10.0
_CREW_KEY_VAULT_NAME = "private-crews-crew-key"


def is_label(value: object) -> bool:
    """Whether *value* is a label a Crew may report."""
    if not isinstance(value, str):
        return False
    if value in CREW_LABELS:
        return True
    return value.startswith(HARNESS_LOGIN_PREFIX) and bool(
        HARNESS_ID_RE.match(value[len(HARNESS_LOGIN_PREFIX) :])
    )


def _exists(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _harness_logins(home: Path) -> list[str]:
    from kiro_crew.agent_sdk.backends import backend_to_stored
    from kiro_crew.agent_sdk.host_auth import AGENT_AUTH_DECLARATIONS

    found = []
    for declaration in AGENT_AUTH_DECLARATIONS:
        harness = backend_to_stored(declaration.backend) or "kiro"
        if not HARNESS_ID_RE.match(harness):
            continue
        if any(_exists(home / leaf) for leaf in declaration.credential_leaves):
            found.append(HARNESS_LOGIN_PREFIX + harness)
    return found


def _ssh_keys(home: Path) -> bool:
    try:
        entries = list((home / ".ssh").iterdir())
    except OSError:
        return False
    return any(
        e.name.startswith("id_") and not e.name.endswith(".pub") and _exists(e) for e in entries
    )


def _kiro_signed_in(home: Path) -> bool:
    from kiro_crew.auth.bridge import default_token_store
    from kiro_crew.identity_stores import Trust, sqlite_dbs

    try:
        if default_token_store().resolve() is not None:
            return True
    except Exception:  # noqa: BLE001 - best effort: an unreadable store reports nothing
        logger.debug("the Kiro sign-in store could not be read", exc_info=True)
    try:
        return any(_exists(db) for db in sqlite_dbs(Trust.TRUSTED, home))
    except Exception:  # noqa: BLE001
        return False


def _vault_labels() -> list[str]:
    from kiro_crew.agent_sdk.host_auth import AGENT_AUTH_DECLARATIONS
    from kiro_crew.config.loader import config_dir
    from kiro_crew.dashboard.handlers.harness_keys import HARNESS_KEY_NAME_RE
    from kiro_crew.secrets import SecretVault

    try:
        names = set(SecretVault(config_dir()).list_names())
    except Exception:  # noqa: BLE001
        return []
    labels = []
    limited = {d.limited_token.vault_name for d in AGENT_AUTH_DECLARATIONS if d.limited_token}
    if names & limited:
        labels.append(LABEL_LIMITED_TOKEN)
    if any(HARNESS_KEY_NAME_RE.match(n) for n in names):
        labels.append(LABEL_HARNESS_KEY)
    if any(n.startswith("CONNECTIONS_") and n.endswith("_OAUTH_TOKENS") for n in names):
        labels.append(LABEL_MCP_TOKENS)
    return labels


def _mcp_secrets() -> bool:
    from kiro_crew.mcp_discovery_config import _load_agent_config

    try:
        servers = _load_agent_config().get("mcpServers", {})
    except Exception:  # noqa: BLE001
        return False
    return any(
        isinstance(spec, dict) and (spec.get("env") or spec.get("headers"))
        for spec in servers.values()
    )


def inventory(home: Optional[Path] = None) -> Tuple[str, ...]:
    """The credential labels this Crew holds now, sorted. Blocking (file and vault reads)."""
    base = Path.home() if home is None else home
    labels = set(_harness_logins(base))
    if _kiro_signed_in(base):
        labels.add(LABEL_KIRO_SIGN_IN)
    labels.update(_vault_labels())
    if _exists(base / ".git-credentials") or _exists(base / ".config" / "git" / "credentials"):
        labels.add(LABEL_GIT_CREDENTIALS)
    if _exists(base / ".config" / "gh" / "hosts.yml"):
        labels.add(LABEL_GITHUB_CLI)
    if _ssh_keys(base):
        labels.add(LABEL_SSH_KEYS)
    if _mcp_secrets():
        labels.add(LABEL_MCP_TOKENS)
    return tuple(sorted(label for label in labels if is_label(label))[:MAX_LABELS])


def _crew_key() -> str:
    from kiro_crew.config.loader import config_dir
    from kiro_crew.secrets import SecretVault

    value = SecretVault(config_dir()).get(_CREW_KEY_VAULT_NAME)
    return value.reveal() if value is not None else ""


async def _post(server_url: str, key: str, labels: Tuple[str, ...]) -> bool:
    import aiohttp

    from kiro_crew.relay_client.lease import AWS_JSON_CONTENT_TYPE

    headers = {
        "Authorization": f"Bearer {key}",
        "TokenType": "API_KEY",
        "X-Amz-Target": REPORT_TARGET,
        "Content-Type": AWS_JSON_CONTENT_TYPE,
    }
    body = json.dumps({"credentials": list(labels)})
    timeout = aiohttp.ClientTimeout(total=_REQUEST_TIMEOUT_SECONDS)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(
            server_url + "/cps", data=body, headers=headers, allow_redirects=False
        ) as answer:
            return answer.status == 200


class CredentialReporter:
    """Reports :func:`inventory` to the Crew's server when it changes, and hourly."""

    def __init__(
        self,
        server_url: str,
        *,
        read: Callable[[], Tuple[str, ...]] = inventory,
        key: Callable[[], str] = _crew_key,
        send: Callable[[str, str, Tuple[str, ...]], Awaitable[bool]] = _post,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._url = server_url.rstrip("/")
        self._read = read
        self._key = key
        self._send = send
        self._monotonic = monotonic
        self._sleep = sleep
        self._sent: Optional[Tuple[str, ...]] = None
        self._sent_at = 0.0

    async def check_once(self) -> bool:
        """Read the inventory and send it when it changed or is due; whether it was sent."""
        labels = await asyncio.to_thread(self._read)
        now = self._monotonic()
        if labels == self._sent and now - self._sent_at < RESEND_SECONDS:
            return False
        key = await asyncio.to_thread(self._key)
        if not key:
            return False
        try:
            sent = await self._send(self._url, key, labels)
        except Exception:  # noqa: BLE001 - retried at the next check
            logger.debug("reporting the Crew's credential labels failed", exc_info=True)
            return False
        if sent:
            self._sent, self._sent_at = labels, now
        return sent

    async def run(self) -> None:
        while True:
            await self.check_once()
            await self._sleep(CHECK_SECONDS)


#: The one reporter this gateway runs, started by :func:`start` and ended by :func:`stop`.
_task: Optional["asyncio.Task[None]"] = None


def start(environ: Optional[Mapping[str, str]] = None) -> Optional["asyncio.Task[None]"]:
    """Start reporting on a Crew a Private Shared Crews server launched; ``None`` elsewhere.

    Runs inside the event loop, after the dashboard app's signal lists are frozen,
    so the gateway's tunnel shutdown ends it through :func:`stop`.
    """
    global _task
    from kiro_crew.hosted_sign_in import hosting

    host = hosting(environ)
    if host is None or (_task is not None and not _task.done()):
        return None
    reporter = CredentialReporter(host.server_url)
    _task = asyncio.get_running_loop().create_task(
        reporter.run(), name="hosted-credential-report"
    )
    return _task


async def stop() -> None:
    """End the reporter :func:`start` began, if any."""
    global _task
    task, _task = _task, None
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception:  # noqa: BLE001 - a reporter that failed has nothing left to stop
        logger.debug("the credential reporter ended with an error", exc_info=True)


__all__ = [
    "CREW_LABELS",
    "CredentialReporter",
    "HARNESS_LOGIN_PREFIX",
    "MAX_LABELS",
    "REPORT_TARGET",
    "inventory",
    "is_label",
    "start",
    "stop",
]
