"""The E2B-compatible sandbox backend against a fake E2B API and envd on loopback.

One loopback ``TestServer`` (port 0) plays both the E2B REST API (the paths of
:data:`~kiro_crew.private_crews.sandboxes.e2b.PATHS`) and a sandbox's envd
process service, which the backend reaches through its injected ``envd_url``.
Every request is recorded, so the checks read the backend's real wire traffic.
"""

from __future__ import annotations

import base64
import dataclasses
import json
import secrets
import struct
from pathlib import Path
from typing import Any, Optional

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer

from kiro_crew.private_crews.config import parse_config
from kiro_crew.private_crews.sandboxes import base, e2b
from kiro_crew.private_crews.sandboxes.base import LaunchSpec, SandboxError, SandboxReport
from kiro_crew.private_crews.sandboxes.e2b import E2BApiError, E2BBackend, key_fingerprint
from kiro_crew.private_crews.store import Crew

ISSUER = "https://crews.example.com"
API_KEY = "e2b_test_api_key_0123456789"
CREW_KEY = "pck_" + "e" * 43
MODEL_SECRET = "model-secret-value-e2b"
ENVD_TOKEN = "envd-access-token-1"


def _frame(payload: dict[str, Any], flags: int = 0) -> bytes:
    raw = json.dumps(payload).encode("utf-8")
    return struct.pack(">BI", flags, len(raw)) + raw


class FakeE2B:
    def __init__(self) -> None:
        self.sandboxes: dict[str, dict[str, Any]] = {}
        self.requests: list[dict[str, Any]] = []
        self.starts: list[dict[str, Any]] = []
        self.envd_error = ""
        self.create_error: Optional[tuple[int, str]] = None
        self._n = 0
        self.server: Optional[TestServer] = None

    @property
    def url(self) -> str:
        assert self.server is not None
        return str(self.server.make_url("")).rstrip("/")

    def envd_url(self, sandbox_id: str, domain: str) -> str:
        return f"{self.url}/envd/{sandbox_id}"

    async def __aenter__(self) -> "FakeE2B":
        app = web.Application()
        r = app.router
        r.add_post("/sandboxes", self.create)
        r.add_get("/v2/sandboxes", self.list)
        r.add_get("/sandboxes/{id}", self.get)
        r.add_delete("/sandboxes/{id}", self.kill)
        r.add_post("/sandboxes/{id}/pause", self.pause)
        r.add_post("/sandboxes/{id}/connect", self.connect)
        r.add_post("/sandboxes/{id}/timeout", self.timeout)
        r.add_post("/envd/{id}/process.Process/Start", self.envd_start)
        self.server = TestServer(app, host="127.0.0.1", port=0)
        await self.server.start_server()
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self.server is not None
        await self.server.close()

    async def _record(self, request: web.Request) -> Any:
        raw = await request.read()
        body = json.loads(raw) if raw and request.path.startswith("/sandboxes") else None
        self.requests.append(
            {
                "method": request.method,
                "path": request.path,
                "query": dict(request.query),
                "body": body,
                "key": request.headers.get("X-API-Key", ""),
            }
        )
        return body

    def _authorized(self, request: web.Request) -> bool:
        return request.headers.get("X-API-Key") == API_KEY

    def _public(self, sandbox: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in sandbox.items() if k != "envVars"}

    async def create(self, request: web.Request) -> web.Response:
        body = await self._record(request)
        if not self._authorized(request):
            return web.json_response({"message": "unauthorized"}, status=401)
        if self.create_error is not None:
            status, message = self.create_error
            return web.json_response({"code": status, "message": message}, status=status)
        self._n += 1
        sandbox_id = f"sbx{self._n}"
        self.sandboxes[sandbox_id] = {
            "sandboxID": sandbox_id,
            "templateID": body["templateID"],
            "metadata": body["metadata"],
            "envVars": body["envVars"],
            "envdAccessToken": ENVD_TOKEN,
            "domain": None,
            "state": "running",
        }
        return web.json_response(self._public(self.sandboxes[sandbox_id]), status=201)

    async def list(self, request: web.Request) -> web.Response:
        await self._record(request)
        wanted = dict(
            part.split("=", 1) for part in request.query.get("metadata", "").split("&") if part
        )
        found = [
            self._public(s)
            for s in self.sandboxes.values()
            if all(s["metadata"].get(k) == v for k, v in wanted.items())
        ]
        states = request.query.getall("state", [])
        if states:
            found = [s for s in found if s["state"] in states]
        start = int(request.query.get("nextToken") or 0)
        limit = int(request.query.get("limit") or 0) or len(found) or 1
        headers = {"x-next-token": str(start + limit)} if start + limit < len(found) else {}
        return web.json_response(found[start : start + limit], headers=headers)

    def _sandbox(self, request: web.Request) -> Optional[dict[str, Any]]:
        return self.sandboxes.get(request.match_info["id"])

    async def get(self, request: web.Request) -> web.Response:
        await self._record(request)
        sandbox = self._sandbox(request)
        if sandbox is None:
            return web.json_response({"message": "not found"}, status=404)
        return web.json_response(self._public(sandbox))

    async def kill(self, request: web.Request) -> web.Response:
        await self._record(request)
        if self.sandboxes.pop(request.match_info["id"], None) is None:
            return web.json_response({"message": "not found"}, status=404)
        return web.Response(status=204)

    async def pause(self, request: web.Request) -> web.Response:
        await self._record(request)
        sandbox = self._sandbox(request)
        if sandbox is None:
            return web.json_response({"message": "not found"}, status=404)
        if sandbox["state"] == "paused":
            return web.json_response({"message": "already paused"}, status=409)
        sandbox["state"] = "paused"
        return web.Response(status=204)

    async def connect(self, request: web.Request) -> web.Response:
        await self._record(request)
        sandbox = self._sandbox(request)
        if sandbox is None:
            return web.json_response({"message": "not found"}, status=404)
        sandbox["state"] = "running"
        return web.json_response(self._public(sandbox), status=201)

    async def timeout(self, request: web.Request) -> web.Response:
        await self._record(request)
        if self._sandbox(request) is None:
            return web.json_response({"message": "not found"}, status=404)
        return web.Response(status=204)

    async def envd_start(self, request: web.Request) -> web.StreamResponse:
        raw = await request.read()
        flags, size = struct.unpack(">BI", raw[:5])
        message = json.loads(raw[5 : 5 + size])
        self.starts.append(
            {
                "sandbox": request.match_info["id"],
                "process": message["process"],
                "authorization": request.headers.get("Authorization", ""),
                "access_token": request.headers.get("X-Access-Token", ""),
                "content_type": request.headers.get("Content-Type", ""),
            }
        )
        response = web.StreamResponse(headers={"Content-Type": "application/connect+json"})
        await response.prepare(request)
        if self.envd_error:
            await response.write(_frame({"error": {"message": self.envd_error}}, flags=0x02))
        else:
            await response.write(_frame({"event": {"start": {"pid": 42}}}))
            await response.write(_frame({}, flags=0x02))
        await response.write_eof()
        return response


def _config(tmp_path: Path, api_url: str) -> Any:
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
                        "id": "e2",
                        "backend": "e2b",
                        "env": {"PLAIN": "1", "MODEL_KEY": "env:PC_TEST_E2B_MODEL"},
                        "e2b": {
                            "api_url": api_url,
                            "api_key": "env:PC_TEST_E2B_API_KEY",
                            "template": "kirocrew-crew",
                            "timeout_seconds": 1800,
                        },
                    }
                ]
            },
        },
        tmp_path,
    )


def _crew(kind: str = "personal") -> Crew:
    tail = base64.b32encode(secrets.token_bytes(15)).decode("ascii").lower()[:20]
    return Crew(
        id="c-" + tail,
        endpoint_id="e" * 20,
        name="c",
        kind=kind,
        owner_id="m-owner",
        profile_id="e2",
        desired="running",
        state="provisioning",
        state_detail="",
        sandbox={},
        failures=0,
        created_at=1.0,
        updated_at=1.0,
        last_activity_at=0.0,
        connected_at=0.0,
    )


async def _no_identity() -> dict[str, str]:
    return {}


async def _mint() -> str:
    return CREW_KEY


@pytest_asyncio.fixture()
async def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PC_TEST_E2B_API_KEY", API_KEY)
    monkeypatch.setenv("PC_TEST_E2B_MODEL", MODEL_SECRET)
    async with FakeE2B() as fake:
        config = _config(tmp_path, fake.url)
        backend = E2BBackend(envd_url=fake.envd_url)
        yield fake, backend, config, config.profile("e2")
        await backend.close()


async def _start(backend: E2BBackend, config: Any, profile: Any, crew: Crew) -> Crew:
    report = await backend.ensure_running(
        crew, profile, LaunchSpec.build(config, crew, profile, _mint, _no_identity)
    )
    assert report.sandbox_ref is not None
    return dataclasses.replace(crew, sandbox=report.sandbox_ref)


@pytest.mark.asyncio
async def test_start_creates_a_sandbox_and_starts_join_with_the_secrets(world) -> None:
    fake, backend, config, profile = world
    crew = _crew(kind="team")
    report = await backend.ensure_running(
        crew, profile, LaunchSpec.build(config, crew, profile, _mint, _no_identity)
    )
    assert report.state == base.SANDBOX_STARTING
    ref = report.sandbox_ref
    assert ref is not None
    assert ref["sandbox_id"] == "sbx1" and ref["joined"] is True
    assert ref["key"] == key_fingerprint(API_KEY) and API_KEY not in json.dumps(ref)
    assert ref["domain"] == "e2b.app"
    assert all(r["key"] == API_KEY for r in fake.requests)

    create = next(r for r in fake.requests if r["path"] == "/sandboxes")
    body = create["body"]
    assert body["templateID"] == "kirocrew-crew"
    assert body["timeout"] == 1800 and body["autoPause"] is True
    assert body["metadata"] == {e2b.META_MANAGED_BY: base.MANAGED_BY, e2b.META_CREW: crew.id}
    # The sandbox-wide environment is the public part only.
    env_vars = body["envVars"]
    assert env_vars[base.ENV_URL] == ISSUER and env_vars["PLAIN"] == "1"
    assert env_vars[base.ENV_HOME] == e2b.SANDBOX_DATA_HOME
    assert base.ENV_KEY not in env_vars and "MODEL_KEY" not in env_vars
    assert CREW_KEY not in json.dumps(body) and MODEL_SECRET not in json.dumps(body)

    # The secrets go only to the join process.
    [start] = fake.starts
    process = start["process"]
    assert [process["cmd"], *process["args"]] == list(e2b.JOIN_COMMAND)
    assert process["envs"][base.ENV_KEY] == CREW_KEY
    assert process["envs"]["MODEL_KEY"] == MODEL_SECRET
    assert process["envs"][base.ENV_SHARED_CREW_PREVIEW] == "1"
    assert start["access_token"] == ENVD_TOKEN
    assert start["content_type"] == "application/connect+json"
    assert start["authorization"] == "Basic " + base64.b64encode(b"user:").decode("ascii")

    crew = dataclasses.replace(crew, sandbox=ref)
    assert (await backend.status(crew, profile)).state == base.SANDBOX_RUNNING


@pytest.mark.asyncio
async def test_stop_pauses_and_start_resumes_without_a_new_sandbox(world) -> None:
    fake, backend, config, profile = world
    crew = await _start(backend, config, profile, _crew())

    stopped = await backend.ensure_stopped(crew, profile)
    assert stopped.state == base.SANDBOX_STOPPED
    assert fake.sandboxes["sbx1"]["state"] == "paused"
    assert (await backend.status(crew, profile)).state == base.SANDBOX_STOPPED
    assert (await backend.ensure_stopped(crew, profile)).state == base.SANDBOX_STOPPED

    resumed = await backend.ensure_running(
        crew, profile, LaunchSpec.build(config, crew, profile, _mint, _no_identity)
    )
    assert resumed.state == base.SANDBOX_STARTING and resumed.detail == "resumed"
    assert fake.sandboxes["sbx1"]["state"] == "running"
    assert len(fake.sandboxes) == 1 and len(fake.starts) == 1
    assert any(r["path"] == "/sandboxes/sbx1/connect" for r in fake.requests)


@pytest.mark.asyncio
async def test_keepalive_extends_the_timeout_and_destroy_kills(world) -> None:
    fake, backend, config, profile = world
    crew = await _start(backend, config, profile, _crew())
    await backend.keepalive(crew, profile)
    timeout = next(r for r in fake.requests if r["path"].endswith("/timeout"))
    assert timeout["body"] == {"timeout": 1800}

    await backend.destroy(crew, profile)
    assert fake.sandboxes == {}
    status = await backend.status(crew, profile)
    assert status.state == base.SANDBOX_MISSING
    await backend.destroy(crew, profile)


@pytest.mark.asyncio
async def test_an_unrecorded_sandbox_of_the_crew_is_adopted_not_duplicated(world) -> None:
    fake, backend, config, profile = world
    crew = _crew()
    fake.envd_error = "no such file: kirocrew"
    with pytest.raises(E2BApiError, match="no such file"):
        await backend.ensure_running(
            crew, profile, LaunchSpec.build(config, crew, profile, _mint, _no_identity)
        )
    assert list(fake.sandboxes) == ["sbx1"]
    # The record was never written; the next start finds the sandbox by metadata.
    fake.envd_error = ""
    report = await backend.ensure_running(
        crew, profile, LaunchSpec.build(config, crew, profile, _mint, _no_identity)
    )
    assert report.state == base.SANDBOX_STARTING
    assert report.sandbox_ref is not None and report.sandbox_ref["sandbox_id"] == "sbx1"
    assert list(fake.sandboxes) == ["sbx1"] and len(fake.starts) == 2


@pytest.mark.asyncio
async def test_a_sandbox_made_under_another_api_key_is_reported(world) -> None:
    _fake, backend, config, profile = world
    crew = await _start(backend, config, profile, _crew())
    other = dataclasses.replace(crew, sandbox={**crew.sandbox, "key": key_fingerprint("old")})
    with pytest.raises(SandboxError, match="another E2B API key"):
        await backend.status(other, profile)


@pytest.mark.asyncio
async def test_a_refused_create_reads_as_the_api_message(world) -> None:
    fake, backend, config, profile = world
    fake.create_error = (400, "template kirocrew-crew not found")
    crew = _crew()
    with pytest.raises(E2BApiError) as caught:
        await backend.ensure_running(
            crew, profile, LaunchSpec.build(config, crew, profile, _mint, _no_identity)
        )
    assert "400" in str(caught.value) and "template kirocrew-crew not found" in str(caught.value)
    assert API_KEY not in str(caught.value)
    assert fake.starts == []


@pytest.mark.asyncio
async def test_a_pass_reads_every_sandbox_from_paged_lists_not_one_get_each(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, backend, config, profile = world
    monkeypatch.setattr(e2b, "LIST_PAGE_SIZE", 2)
    crews = [await _start(backend, config, profile, _crew()) for _ in range(3)]
    stopped = crews[2]
    await backend.ensure_stopped(stopped, profile)
    never = _crew()
    gone = dataclasses.replace(crews[1], sandbox={**crews[1].sandbox, "sandbox_id": "sbx-gone"})
    fake.requests.clear()

    reports = await backend.statuses([crews[0], gone, stopped, never], profile)

    assert reports == {
        crews[0].id: SandboxReport(base.SANDBOX_RUNNING),
        stopped.id: SandboxReport(base.SANDBOX_STOPPED),
        never.id: SandboxReport(base.SANDBOX_MISSING),
    }
    # One sandbox the list did not name is left to be asked alone.
    assert gone.id not in reports
    assert {r["path"] for r in fake.requests} == {"/v2/sandboxes"}
    assert len(fake.requests) == 2
    assert all(r["query"]["limit"] == "2" for r in fake.requests)
    assert fake.requests[1]["query"]["nextToken"] == "2"
    for crew in (crews[0], stopped, never):
        assert await backend.status(crew, profile) == reports[crew.id]
