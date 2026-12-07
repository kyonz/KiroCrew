"""The E2B-compatible sandbox backend: one E2B sandbox per Crew, paused when stopped.

Targets the E2B REST API as its OpenAPI document describes it (``e2b-dev/infra``,
``spec/openapi.yml``, ``info.version`` 0.1.0), with ``X-API-Key`` authentication.
Every path the backend calls is in :data:`PATHS`, so a compatible system that
differs only in its paths is a table change:

* create: ``POST /sandboxes`` with ``templateID``, ``timeout``, ``autoPause``
  (so a sandbox whose timeout passes is paused, never killed), ``metadata``
  (this server's marker and the Crew id) and ``envVars`` (the public launch
  environment);
* find: ``GET /sandboxes/{id}``, and ``GET /v2/sandboxes?metadata=...`` to adopt
  a sandbox this server created but did not get to record, and, paged with
  ``limit`` and ``nextToken``, to read every Crew's sandbox in one reconcile pass
  (:meth:`E2BBackend.statuses`) instead of one GET per Crew;
* stop: ``POST /sandboxes/{id}/pause``, which keeps the disk and the memory;
* start again: ``POST /sandboxes/{id}/connect``, which resumes a paused sandbox;
* keep alive: ``POST /sandboxes/{id}/timeout``;
* delete: ``DELETE /sandboxes/{id}``.

**Starting ``join``.** An E2B template's start command runs when the template is
built and is snapshotted with it, so it cannot see the environment a sandbox is
created with. After a create the backend therefore starts
``kirocrew private-crews join`` itself, through the sandbox's process API (envd,
``process.Process/Start`` over the Connect protocol on port 49983), with the crew
key and the profile's resolved secrets in that one process's environment, never in
the sandbox-wide ``envVars``. A resumed sandbox keeps its memory, so the Crew it
ran resumes too and is not started again.

The API key is sent only as ``X-API-Key`` to the profile's API URL; a sandbox is
recorded with a fingerprint of the key it was created under, and a sandbox the
current key cannot see is reported, never treated as deleted.
"""

from __future__ import annotations

import base64
import hashlib
import json
import struct
from typing import Any, Callable, Mapping, Optional, Sequence
from urllib.parse import quote, urlencode

import aiohttp

from kiro_crew.private_crews.config import ConfigError, SandboxProfile, resolve_secret
from kiro_crew.private_crews.sandboxes.base import (
    MANAGED_BY,
    SANDBOX_MISSING,
    SANDBOX_RUNNING,
    SANDBOX_STARTING,
    SANDBOX_STOPPED,
    LaunchSpec,
    SandboxError,
    SandboxReport,
    sandbox_name,
    short_detail,
)
from kiro_crew.private_crews.store import Crew

API_VERSION = "0.1.0"
PATHS: dict[str, str] = {
    "create": "/sandboxes",
    "get": "/sandboxes/{id}",
    "list": "/v2/sandboxes",
    "kill": "/sandboxes/{id}",
    "timeout": "/sandboxes/{id}/timeout",
    "pause": "/sandboxes/{id}/pause",
    "connect": "/sandboxes/{id}/connect",
}
ENVD_PORT = 49983
ENVD_START = "/process.Process/Start"
#: The template's user and the Crew's data home inside the sandbox.
SANDBOX_USER = "user"
SANDBOX_DATA_HOME = "/home/user/.kiro/crew"
JOIN_COMMAND = ("kirocrew", "private-crews", "join")
#: Metadata keys on every sandbox this server creates.
META_MANAGED_BY = "kirocrew_managed_by"
META_CREW = "kirocrew_crew"
REQUEST_TIMEOUT = 60.0
#: Sandboxes one list call asks for, and the answer header naming the next page.
LIST_PAGE_SIZE = 100
NEXT_TOKEN_HEADER = "x-next-token"
#: The largest Connect frame read from envd while waiting for the start event.
ENVD_FRAME_MAX = 1024 * 1024


def key_fingerprint(api_key: str) -> str:
    """A short digest naming which API key created a sandbox; not the key."""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]


def default_envd_url(sandbox_id: str, domain: str) -> str:
    return f"https://{ENVD_PORT}-{sandbox_id}.{domain}"


class E2BApiError(SandboxError):
    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


def _report(ref: Mapping[str, Any], sandbox: Mapping[str, Any]) -> SandboxReport:
    """What one sandbox's record (from a GET or a list) says about its Crew."""
    state = sandbox.get("state")
    if state == "paused":
        return SandboxReport(SANDBOX_STOPPED)
    if state == "running":
        if not ref.get("joined"):
            # The Crew in it was never started: a fresh launch starts it.
            return SandboxReport(SANDBOX_STOPPED, "the Crew in the sandbox is not started")
        return SandboxReport(SANDBOX_RUNNING)
    return SandboxReport(SANDBOX_STARTING, f"the E2B sandbox is {state}")


class E2BBackend:
    """The ``e2b`` sandbox backend; see the module docstring."""

    name = "e2b"

    def __init__(
        self,
        *,
        envd_url: Callable[[str, str], str] = default_envd_url,
        resolve: Callable[[str], str] = resolve_secret,
    ) -> None:
        self._envd_url = envd_url
        self._resolve = resolve
        self._session: Optional[aiohttp.ClientSession] = None

    async def close(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            await session.close()

    # -- HTTP --------------------------------------------------------------------------
    def _http(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)
            )
        return self._session

    def _api_key(self, profile: SandboxProfile) -> str:
        try:
            return self._resolve(str(profile.settings.get("api_key") or ""))
        except ConfigError as exc:
            raise SandboxError(str(exc)) from None

    async def _call(
        self,
        profile: SandboxProfile,
        method: str,
        op: str,
        *,
        sandbox_id: str = "",
        body: Optional[Mapping[str, Any]] = None,
        query: Optional[Mapping[str, Any]] = None,
    ) -> tuple[int, Any]:
        status, data, _next = await self._request(
            profile, method, op, sandbox_id=sandbox_id, body=body, query=query
        )
        return status, data

    async def _request(
        self,
        profile: SandboxProfile,
        method: str,
        op: str,
        *,
        sandbox_id: str = "",
        body: Optional[Mapping[str, Any]] = None,
        query: Optional[Mapping[str, Any]] = None,
    ) -> tuple[int, Any, str]:
        """The status, the decoded body and a list answer's ``x-next-token``."""
        path = PATHS[op].replace("{id}", quote(sandbox_id, safe=""))
        url = str(profile.settings.get("api_url") or "").rstrip("/") + path
        if query:
            url += "?" + urlencode(query, doseq=True)
        headers = {"X-API-Key": self._api_key(profile), "Accept": "application/json"}
        try:
            async with self._http().request(
                method, url, json=body, headers=headers, allow_redirects=False
            ) as resp:
                text = await resp.text(encoding="utf-8", errors="replace")
                status = resp.status
                next_token = resp.headers.get(NEXT_TOKEN_HEADER, "")
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise E2BApiError(f"the E2B API is unreachable ({type(exc).__name__})") from None
        try:
            data = json.loads(text) if text else None
        except ValueError:
            data = None
        return status, data, next_token

    @staticmethod
    def _fail(op: str, status: int, data: Any) -> E2BApiError:
        message = data.get("message") if isinstance(data, dict) else ""
        return E2BApiError(
            short_detail(f"E2B {op} answered {status}" + (f": {message}" if message else "")),
            status,
        )

    # -- the sandbox record ------------------------------------------------------------
    def _recorded(self, crew: Crew, profile: SandboxProfile) -> Optional[dict[str, Any]]:
        ref = crew.sandbox
        if ref.get("backend") != "e2b" or not isinstance(ref.get("sandbox_id"), str):
            return None
        if ref.get("key") != key_fingerprint(self._api_key(profile)):
            raise SandboxError(
                "this Crew's sandbox was created under another E2B API key: restore that key, "
                "or delete the Crew"
            )
        return dict(ref)

    def _ref(
        self, crew: Crew, profile: SandboxProfile, sandbox: Mapping[str, Any], **more: Any
    ) -> dict[str, Any]:
        return {
            "backend": "e2b",
            "name": sandbox_name(crew.id),
            "sandbox_id": str(sandbox.get("sandboxID") or sandbox.get("sandbox_id") or ""),
            "domain": str(sandbox.get("domain") or profile.settings.get("domain") or ""),
            "key": key_fingerprint(self._api_key(profile)),
            **more,
        }

    async def _get(self, profile: SandboxProfile, sandbox_id: str) -> Optional[dict[str, Any]]:
        status, data = await self._call(profile, "GET", "get", sandbox_id=sandbox_id)
        if status == 404:
            return None
        if status != 200 or not isinstance(data, dict):
            raise self._fail("get", status, data)
        return data

    async def _adopt(self, crew: Crew, profile: SandboxProfile) -> Optional[dict[str, Any]]:
        """A sandbox this server made for ``crew`` and did not get to record, if any."""
        meta = urlencode({META_MANAGED_BY: MANAGED_BY, META_CREW: crew.id})
        status, data = await self._call(profile, "GET", "list", query={"metadata": meta})
        if status != 200 or not isinstance(data, list):
            return None
        for item in data:
            metadata = item.get("metadata") if isinstance(item, dict) else None
            if (
                isinstance(metadata, dict)
                and metadata.get(META_MANAGED_BY) == MANAGED_BY
                and metadata.get(META_CREW) == crew.id
            ):
                return item
        return None

    async def _list_ours(self, profile: SandboxProfile) -> dict[str, dict[str, Any]]:
        """Every running or paused sandbox this server made, by id, a page at a time."""
        found: dict[str, dict[str, Any]] = {}
        token = ""
        while True:
            query: dict[str, Any] = {
                "metadata": urlencode({META_MANAGED_BY: MANAGED_BY}),
                "state": ["running", "paused"],
                "limit": LIST_PAGE_SIZE,
            }
            if token:
                query["nextToken"] = token
            status, data, token = await self._request(profile, "GET", "list", query=query)
            if status != 200 or not isinstance(data, list):
                raise self._fail("list", status, data)
            for item in data:
                sandbox_id = item.get("sandboxID") if isinstance(item, dict) else None
                if isinstance(sandbox_id, str):
                    found[sandbox_id] = item
            if not token or not data:
                return found

    # -- the backend ---------------------------------------------------------------------
    async def statuses(
        self, crews: Sequence[Crew], profile: SandboxProfile
    ) -> dict[str, SandboxReport]:
        """Every Crew's sandbox from one paged list; a Crew not in it is asked alone."""
        listed = await self._list_ours(profile)
        reports: dict[str, SandboxReport] = {}
        for crew in crews:
            try:
                ref = self._recorded(crew, profile)
            except SandboxError:
                continue
            if ref is None:
                reports[crew.id] = SandboxReport(SANDBOX_MISSING)
            elif ref["sandbox_id"] in listed:
                reports[crew.id] = _report(ref, listed[ref["sandbox_id"]])
        return reports

    async def status(self, crew: Crew, profile: SandboxProfile) -> SandboxReport:
        ref = self._recorded(crew, profile)
        if ref is None:
            return SandboxReport(SANDBOX_MISSING)
        sandbox = await self._get(profile, ref["sandbox_id"])
        if sandbox is None:
            return SandboxReport(SANDBOX_MISSING, "the E2B sandbox is gone")
        return _report(ref, sandbox)

    async def ensure_running(
        self, crew: Crew, profile: SandboxProfile, launch: LaunchSpec
    ) -> SandboxReport:
        ref = self._recorded(crew, profile)
        sandbox: Optional[dict[str, Any]] = None
        if ref is not None:
            sandbox = await self._get(profile, ref["sandbox_id"])
        if sandbox is None:
            adopted = await self._adopt(crew, profile)
            if adopted is not None:
                sandbox = await self._get(profile, str(adopted.get("sandboxID") or ""))
                ref = self._ref(crew, profile, sandbox or adopted, joined=False)
        if sandbox is not None and ref is not None:
            if sandbox.get("state") == "paused":
                answer = await self._connect(profile, ref["sandbox_id"])
                ref.update({"domain": answer.get("domain") or ref.get("domain", "")})
                if ref.get("joined"):
                    return SandboxReport(SANDBOX_STARTING, "resumed", ref)
                sandbox = answer
            elif ref.get("joined"):
                return SandboxReport(SANDBOX_STARTING, "", ref)
            # A running sandbox whose Crew was never started: start it now.
            token = str(sandbox.get("envdAccessToken") or "") if sandbox else ""
            await self._start_join(profile, ref, launch, token)
            ref["joined"] = True
            return SandboxReport(SANDBOX_STARTING, "the Crew is starting", ref)
        created = await self._create(crew, profile, launch)
        ref = self._ref(crew, profile, created, joined=False)
        await self._start_join(profile, ref, launch, str(created.get("envdAccessToken") or ""))
        ref["joined"] = True
        return SandboxReport(SANDBOX_STARTING, "the Crew is starting", ref)

    async def _create(
        self, crew: Crew, profile: SandboxProfile, launch: LaunchSpec
    ) -> dict[str, Any]:
        env = dict(launch.env)
        env["KIROCREW_HOME"] = SANDBOX_DATA_HOME
        body = {
            "templateID": str(profile.settings.get("template") or profile.image),
            "timeout": int(profile.settings.get("timeout_seconds") or 3600),
            "autoPause": True,
            "metadata": {META_MANAGED_BY: MANAGED_BY, META_CREW: crew.id},
            "envVars": env,
        }
        status, data = await self._call(profile, "POST", "create", body=body)
        if status not in (200, 201) or not isinstance(data, dict) or not data.get("sandboxID"):
            raise self._fail("create", status, data)
        return data

    async def _connect(self, profile: SandboxProfile, sandbox_id: str) -> dict[str, Any]:
        body = {"timeout": int(profile.settings.get("timeout_seconds") or 3600)}
        status, data = await self._call(
            profile, "POST", "connect", sandbox_id=sandbox_id, body=body
        )
        if status not in (200, 201) or not isinstance(data, dict):
            raise self._fail("connect", status, data)
        return data

    async def _start_join(
        self, profile: SandboxProfile, ref: Mapping[str, Any], launch: LaunchSpec, token: str
    ) -> None:
        """Start ``join`` in the sandbox through envd, with the secrets in its environment."""
        sandbox_id = str(ref["sandbox_id"])
        envs = dict(launch.env)
        envs["KIROCREW_HOME"] = SANDBOX_DATA_HOME
        envs.update(await launch.secrets())
        request = {
            "process": {"cmd": JOIN_COMMAND[0], "args": list(JOIN_COMMAND[1:]), "envs": envs}
        }
        raw = json.dumps(request).encode("utf-8")
        headers = {
            "Content-Type": "application/connect+json",
            "Connect-Protocol-Version": "1",
            "Authorization": "Basic "
            + base64.b64encode(f"{SANDBOX_USER}:".encode("ascii")).decode("ascii"),
            "E2b-Sandbox-Id": sandbox_id,
            "E2b-Sandbox-Port": str(ENVD_PORT),
        }
        if token:
            headers["X-Access-Token"] = token
        url = self._envd_url(sandbox_id, str(ref.get("domain") or "")) + ENVD_START
        try:
            async with self._http().post(
                url,
                data=struct.pack(">BI", 0, len(raw)) + raw,
                headers=headers,
                allow_redirects=False,
            ) as resp:
                if resp.status != 200:
                    raise E2BApiError(f"the sandbox refused to start the Crew ({resp.status})")
                await self._read_start_event(resp)
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise E2BApiError(f"the sandbox is unreachable ({type(exc).__name__})") from None

    @staticmethod
    async def _read_start_event(resp: aiohttp.ClientResponse) -> None:
        """Read Connect frames until the process's start event; an error frame raises.

        The stream is closed once the process has started: envd keeps a process
        running after its caller disconnects, as the E2B SDKs' background
        commands rely on.
        """
        while True:
            head = await resp.content.readexactly(5)
            flags, size = struct.unpack(">BI", head)
            if size > ENVD_FRAME_MAX:
                raise E2BApiError("the sandbox's answer is too large")
            frame = json.loads((await resp.content.readexactly(size)).decode("utf-8") or "{}")
            if flags & 0x02:
                error = frame.get("error") if isinstance(frame, dict) else None
                message = error.get("message") if isinstance(error, dict) else ""
                raise E2BApiError(short_detail(f"the Crew could not be started: {message}"))
            event = frame.get("event") if isinstance(frame, dict) else None
            if isinstance(event, dict) and "start" in event:
                return

    async def ensure_stopped(self, crew: Crew, profile: SandboxProfile) -> SandboxReport:
        ref = self._recorded(crew, profile)
        if ref is None:
            return SandboxReport(SANDBOX_MISSING)
        status, data = await self._call(profile, "POST", "pause", sandbox_id=ref["sandbox_id"])
        if status in (200, 204, 409):  # 409: already paused
            return SandboxReport(SANDBOX_STOPPED)
        if status == 404:
            return SandboxReport(SANDBOX_MISSING, "the E2B sandbox is gone")
        raise self._fail("pause", status, data)

    async def destroy(self, crew: Crew, profile: SandboxProfile) -> None:
        ref = self._recorded(crew, profile)
        ids = [ref["sandbox_id"]] if ref else []
        adopted = await self._adopt(crew, profile)
        if adopted is not None and adopted.get("sandboxID") not in ids:
            ids.append(str(adopted.get("sandboxID")))
        for sandbox_id in ids:
            status, data = await self._call(profile, "DELETE", "kill", sandbox_id=sandbox_id)
            if status not in (200, 204, 404):
                raise self._fail("kill", status, data)

    async def keepalive(self, crew: Crew, profile: SandboxProfile) -> None:
        ref = self._recorded(crew, profile)
        if ref is None:
            return
        body = {"timeout": int(profile.settings.get("timeout_seconds") or 3600)}
        status, data = await self._call(
            profile, "POST", "timeout", sandbox_id=ref["sandbox_id"], body=body
        )
        if status not in (200, 204):
            raise self._fail("timeout", status, data)
