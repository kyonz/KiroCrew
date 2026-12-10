"""The Kubernetes sandbox backend against a fake Kubernetes API on loopback port 0.

The fake keeps Jobs, Pods, Secrets and PersistentVolumeClaims in memory, answers
the way the API server does for the calls the backend makes (404 for a missing
object, 409 for a duplicate or a failed UID precondition), plays the Job
controller (a created Job gets one Pod from its template; a deleted Job takes its
Pods with it), and records every request, so the backend's real wire traffic is
what is checked.
"""

from __future__ import annotations

import base64
import json
import secrets
from pathlib import Path
from typing import Any, Optional

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer

from kiro_crew.private_crews.config import parse_config
from kiro_crew.private_crews.sandboxes import base, kubernetes
from kiro_crew.private_crews.sandboxes.base import LaunchSpec, SandboxError, SandboxReport
from kiro_crew.private_crews.sandboxes.kube_client import KubeConnection
from kiro_crew.private_crews.sandboxes.kubernetes import KubernetesBackend, pod_report
from kiro_crew.private_crews.store import Crew

ISSUER = "https://crews.example.com"
TOKEN = "kube-bearer-token-123"
CREW_KEY = "pck_" + "k" * 43
MODEL_SECRET = "model-secret-value-789"
KINDS = {
    "pods": "Pod",
    "jobs": "Job",
    "secrets": "Secret",
    "persistentvolumeclaims": "PersistentVolumeClaim",
}


class FakeKube:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], dict[str, Any]] = {}
        self.requests: list[dict[str, Any]] = []
        self.forbid = False
        self._uid = 0
        self.server: Optional[TestServer] = None

    @property
    def url(self) -> str:
        assert self.server is not None
        return str(self.server.make_url("")).rstrip("/")

    async def __aenter__(self) -> "FakeKube":
        app = web.Application()
        app.router.add_route("*", "/api/v1/namespaces/{ns}/{kind}", self.collection)
        app.router.add_route("*", "/api/v1/namespaces/{ns}/{kind}/{name}", self.item)
        app.router.add_route("*", "/apis/batch/v1/namespaces/{ns}/{kind}", self.collection)
        app.router.add_route("*", "/apis/batch/v1/namespaces/{ns}/{kind}/{name}", self.item)
        self.server = TestServer(app, host="127.0.0.1", port=0)
        await self.server.start_server()
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self.server is not None
        await self.server.close()

    async def _record(self, request: web.Request) -> Any:
        body = await request.json() if request.can_read_body else None
        self.requests.append(
            {
                "method": request.method,
                "path": request.path,
                "body": body,
                "auth": request.headers.get("Authorization", ""),
                "content_type": request.headers.get("Content-Type", ""),
            }
        )
        return body

    def _refuse(self) -> Optional[web.Response]:
        if self.forbid:
            return web.json_response(
                {"kind": "Status", "reason": "Forbidden", "message": "pods is forbidden"},
                status=403,
            )
        return None

    async def collection(self, request: web.Request) -> web.Response:
        body = await self._record(request)
        refused = self._refuse()
        if refused is not None:
            return refused
        kind = request.match_info["kind"]
        if request.method == "GET":
            return self._list(request, kind)
        assert request.method == "POST" and kind in KINDS
        name = body["metadata"]["name"]
        if (kind, name) in self.objects:
            return web.json_response({"reason": "AlreadyExists"}, status=409)
        self._uid += 1
        obj = json.loads(json.dumps(body))
        obj["metadata"]["uid"] = f"uid-{self._uid}"
        if kind == "pods":
            obj["status"] = {"phase": "Pending"}
        if kind == "jobs":
            obj["status"] = {}
        self.objects[(kind, name)] = obj
        if kind == "jobs":
            self.run_job(name)
        return web.json_response(obj, status=201)

    def run_job(self, job: str) -> dict[str, Any]:
        """What the Job controller does: a new Pod from the Job's template."""
        template = self.objects[("jobs", job)]["spec"]["template"]
        self._uid += 1
        pod = json.loads(json.dumps(template))
        pod["metadata"]["name"] = f"{job}-{self._uid:05d}"
        pod["metadata"]["uid"] = f"uid-{self._uid}"
        pod["metadata"]["creationTimestamp"] = f"2026-01-01T00:00:{self._uid:02d}Z"
        pod["status"] = {"phase": "Pending"}
        self.objects[("pods", pod["metadata"]["name"])] = pod
        return pod

    async def item(self, request: web.Request) -> web.Response:
        body = await self._record(request)
        refused = self._refuse()
        if refused is not None:
            return refused
        key = (request.match_info["kind"], request.match_info["name"])
        obj = self.objects.get(key)
        if obj is None:
            return web.json_response({"reason": "NotFound"}, status=404)
        if request.method == "GET":
            return web.json_response(obj)
        if request.method == "DELETE":
            want = ((body or {}).get("preconditions") or {}).get("uid")
            if want and want != obj["metadata"]["uid"]:
                return web.json_response({"reason": "Conflict"}, status=409)
            del self.objects[key]
            if key[0] == "jobs":
                for pod_key in [k for k in self.objects if self._of_job(k, key[1])]:
                    del self.objects[pod_key]
            return web.json_response({"kind": "Status", "status": "Success"})
        if request.method == "PATCH":
            obj["metadata"].update(body.get("metadata") or {})
            return web.json_response(obj)
        return web.json_response({}, status=405)

    def _list(self, request: web.Request, kind: str) -> web.Response:
        wanted = dict(
            part.split("=", 1) for part in request.query.get("labelSelector", "").split(",") if part
        )
        items = [
            obj
            for (k, _name), obj in sorted(self.objects.items())
            if k == kind
            and all((obj["metadata"].get("labels") or {}).get(a) == b for a, b in wanted.items())
        ]
        start = int(request.query.get("continue") or 0)
        limit = int(request.query.get("limit") or 0) or len(items) or 1
        meta = {"continue": str(start + limit)} if start + limit < len(items) else {}
        return web.json_response({"items": items[start : start + limit], "metadata": meta})

    def _of_job(self, key: tuple[str, str], job: str) -> bool:
        labels = self.objects[key]["metadata"].get("labels") or {}
        return key[0] == "pods" and labels.get(kubernetes.JOB_LABEL) == job

    def pod(self, job: str) -> Optional[dict[str, Any]]:
        """The newest Pod of the Job ``job``."""
        pods = [k for k in self.objects if self._of_job(k, job)]
        return self.objects[max(pods)] if pods else None

    def job(self, name: str) -> Optional[dict[str, Any]]:
        return self.objects.get(("jobs", name))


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
                        "id": "k8s",
                        "backend": "kubernetes",
                        "image": "ghcr.io/example/crew:1",
                        "cpu": "1",
                        "memory": "2Gi",
                        "disk": "5Gi",
                        "env": {"PLAIN": "1", "MODEL_KEY": "env:PC_TEST_K8S_SECRET"},
                        "kubernetes": {
                            "namespace": "crews",
                            "api_url": api_url,
                            "storage_class": "fast",
                        },
                    }
                ]
            },
        },
        tmp_path,
    )


def _crew() -> Crew:
    tail = base64.b32encode(secrets.token_bytes(15)).decode("ascii").lower()[:20]
    return Crew(
        id="c-" + tail,
        endpoint_id="e" * 20,
        name="c",
        owner_id="m-owner",
        profile_id="k8s",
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
    monkeypatch.setenv("PC_TEST_K8S_SECRET", MODEL_SECRET)
    async with FakeKube() as kube:
        config = _config(tmp_path, kube.url)
        profile = config.profile("k8s")

        def connect(settings: Any) -> KubeConnection:
            return KubeConnection(settings["api_url"], token=lambda: TOKEN)

        backend = KubernetesBackend(connect=connect)
        yield kube, backend, config, profile
        await backend.close()


@pytest.mark.asyncio
async def test_start_creates_claim_secret_and_a_locked_down_job(world) -> None:
    kube, backend, config, profile = world
    crew = _crew()
    name = base.sandbox_name(crew.id)
    launch = LaunchSpec.build(config, crew, profile, _mint, _no_identity)
    report = await backend.ensure_running(crew, profile, launch)
    assert report.state == base.SANDBOX_PROVISIONING
    assert report.sandbox_ref == {"backend": "kubernetes", "namespace": "crews", "name": name}
    assert all(r["auth"] == f"Bearer {TOKEN}" for r in kube.requests)

    claim = kube.objects[("persistentvolumeclaims", f"{name}-data")]
    assert claim["spec"]["resources"]["requests"]["storage"] == "5Gi"
    assert claim["spec"]["storageClassName"] == "fast"

    secret = kube.objects[("secrets", f"{name}-launch")]
    env = secret["stringData"]
    assert env[base.ENV_KEY] == CREW_KEY and env["MODEL_KEY"] == MODEL_SECRET
    assert env[base.ENV_URL] == ISSUER and env[base.ENV_SHARED_CREW_PREVIEW] == "1"
    job = kube.job(name)
    pod = kube.pod(name)
    assert job is not None and pod is not None
    [owner] = secret["metadata"]["ownerReferences"]
    assert owner["kind"] == "Job" and owner["uid"] == job["metadata"]["uid"]
    assert owner["apiVersion"] == "batch/v1"
    # An on-demand Job: a crash restarts in place a bounded number of times, and
    # an ended Job is removed by the cluster.
    assert job["spec"]["backoffLimit"] == kubernetes.BACKOFF_LIMIT
    assert job["spec"]["ttlSecondsAfterFinished"] == kubernetes.FINISHED_TTL_SECONDS
    assert "activeDeadlineSeconds" not in job["spec"]
    assert job["spec"]["template"]["spec"]["restartPolicy"] == "OnFailure"
    assert pod["metadata"]["labels"][kubernetes.JOB_LABEL] == name
    patch = next(r for r in kube.requests if r["method"] == "PATCH")
    assert patch["content_type"] == "application/merge-patch+json"

    # The Pod reads the secret by reference; no secret value is in its spec.
    pod_text = json.dumps(job)
    assert CREW_KEY not in pod_text and MODEL_SECRET not in pod_text
    spec = pod["spec"]
    assert spec["securityContext"]["runAsNonRoot"] is True
    assert spec["automountServiceAccountToken"] is False
    [container] = spec["containers"]
    assert container["image"] == "ghcr.io/example/crew:1"
    assert container["securityContext"]["allowPrivilegeEscalation"] is False
    assert container["securityContext"]["capabilities"] == {"drop": ["ALL"]}
    assert container["envFrom"] == [{"secretRef": {"name": f"{name}-launch"}}]
    assert container["resources"]["limits"] == {"cpu": "1", "memory": "2Gi"}
    for obj in kube.objects.values():
        labels = obj["metadata"]["labels"]
        assert labels[base.MANAGED_BY_LABEL] == base.MANAGED_BY
        assert labels[base.CREW_LABEL] == crew.id

    # A second start while the job exists creates nothing.
    before = len(kube.objects)
    again = await backend.ensure_running(
        crew, profile, LaunchSpec.build(config, crew, profile, _mint, _no_identity)
    )
    assert again.state == base.SANDBOX_PROVISIONING and len(kube.objects) == before
    assert not any(r["method"] == "POST" for r in kube.requests[-2:])


@pytest.mark.asyncio
async def test_status_reads_the_job_and_a_failed_job_is_replaced(world) -> None:
    kube, backend, config, profile = world
    crew = _crew()
    name = base.sandbox_name(crew.id)
    assert (await backend.status(crew, profile)).state == base.SANDBOX_MISSING
    await backend.ensure_running(
        crew, profile, LaunchSpec.build(config, crew, profile, _mint, _no_identity)
    )
    pod = kube.pod(name)
    assert pod is not None

    pod["status"] = {
        "phase": "Pending",
        "conditions": [
            {
                "type": "PodScheduled",
                "status": "False",
                "reason": "Unschedulable",
                "message": "0/3 nodes are available: insufficient memory",
            }
        ],
    }
    seen = await backend.status(crew, profile)
    assert seen.state == base.SANDBOX_PROVISIONING
    assert "insufficient memory" in seen.detail

    pod["status"] = {
        "phase": "Running",
        "conditions": [{"type": "Ready", "status": "True"}],
    }
    assert (await backend.status(crew, profile)).state == base.SANDBOX_RUNNING

    pod["status"] = {
        "phase": "Pending",
        "containerStatuses": [
            {
                "name": "crew",
                "state": {
                    "waiting": {
                        "reason": "ImagePullBackOff",
                        "message": 'Back-off pulling image "ghcr.io/example/crew:1"',
                    }
                },
            }
        ],
    }
    failed = await backend.status(crew, profile)
    assert failed.state == base.SANDBOX_FAILED
    assert failed.detail.startswith("ImagePullBackOff") and "crew:1" in failed.detail

    old_uid = pod["metadata"]["uid"]
    replaced = await backend.ensure_running(
        crew, profile, LaunchSpec.build(config, crew, profile, _mint, _no_identity)
    )
    assert replaced.state == base.SANDBOX_PROVISIONING
    assert "ImagePullBackOff" in replaced.detail
    assert kube.pod(name) is None and kube.job(name) is None
    assert ("persistentvolumeclaims", f"{name}-data") in kube.objects
    # The next pass creates a fresh job.
    await backend.ensure_running(
        crew, profile, LaunchSpec.build(config, crew, profile, _mint, _no_identity)
    )
    fresh = kube.pod(name)
    assert fresh is not None and fresh["metadata"]["uid"] != old_uid


@pytest.mark.asyncio
async def test_an_ended_job_reads_as_its_condition_and_is_replaced(world) -> None:
    kube, backend, config, profile = world
    crew = _crew()
    name = base.sandbox_name(crew.id)
    await backend.ensure_running(
        crew, profile, LaunchSpec.build(config, crew, profile, _mint, _no_identity)
    )
    job = kube.job(name)
    pod = kube.pod(name)
    assert job is not None and pod is not None

    # A crashed container the Job is about to restart is not a failure yet.
    pod["status"] = {
        "phase": "Failed",
        "containerStatuses": [{"state": {"terminated": {"reason": "Error", "exitCode": 1}}}],
    }
    assert (await backend.status(crew, profile)).state == base.SANDBOX_STARTING

    job["status"] = {
        "conditions": [
            {
                "type": "Failed",
                "status": "True",
                "reason": "BackoffLimitExceeded",
                "message": "Job has reached the specified backoff limit",
            }
        ]
    }
    failed = await backend.status(crew, profile)
    assert failed.state == base.SANDBOX_FAILED
    assert failed.detail.startswith("BackoffLimitExceeded")

    job["status"] = {"succeeded": 1, "conditions": [{"type": "Complete", "status": "True"}]}
    assert (await backend.status(crew, profile)).state == base.SANDBOX_STOPPED
    replaced = await backend.ensure_running(
        crew, profile, LaunchSpec.build(config, crew, profile, _mint, _no_identity)
    )
    assert replaced.state == base.SANDBOX_PROVISIONING and "finished" in replaced.detail
    assert kube.job(name) is None


@pytest.mark.asyncio
async def test_max_run_seconds_bounds_the_job(tmp_path: Path, world) -> None:
    kube, backend, _config_, _profile = world
    raw_profile = {
        "id": "k8s",
        "backend": "kubernetes",
        "image": "ghcr.io/example/crew:1",
        "kubernetes": {"namespace": "crews", "api_url": kube.url, "max_run_seconds": 3600},
    }
    config = parse_config(
        {
            "public_url": ISSUER,
            "auth": {
                "providers": [
                    {"id": "okta", "issuer": "https://example.okta.com", "client_id": "abc"}
                ]
            },
            "sandboxes": {"profiles": [raw_profile]},
        },
        tmp_path,
    )
    profile = config.profile("k8s")
    crew = _crew()
    await backend.ensure_running(
        crew, profile, LaunchSpec.build(config, crew, profile, _mint, _no_identity)
    )
    job = kube.job(base.sandbox_name(crew.id))
    assert job is not None and job["spec"]["activeDeadlineSeconds"] == 3600


@pytest.mark.asyncio
async def test_a_crew_started_as_a_bare_pod_moves_to_a_job(world) -> None:
    kube, backend, config, profile = world
    crew = _crew()
    name = base.sandbox_name(crew.id)
    labels = {base.MANAGED_BY_LABEL: base.MANAGED_BY, base.CREW_LABEL: crew.id}
    kube.objects[("pods", name)] = {
        "metadata": {"name": name, "uid": "old-pod", "labels": labels},
        "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]},
    }
    # Until it is replaced, the bare Pod is what the Crew's status reads.
    assert (await backend.status(crew, profile)).state == base.SANDBOX_RUNNING

    moved = await backend.ensure_running(
        crew, profile, LaunchSpec.build(config, crew, profile, _mint, _no_identity)
    )
    assert moved.state == base.SANDBOX_PROVISIONING
    assert ("pods", name) not in kube.objects and kube.job(name) is None
    await backend.ensure_running(
        crew, profile, LaunchSpec.build(config, crew, profile, _mint, _no_identity)
    )
    assert kube.job(name) is not None

    # Stop and destroy clear a bare Pod as well.
    other = _crew()
    other_name = base.sandbox_name(other.id)
    kube.objects[("pods", other_name)] = {
        "metadata": {
            "name": other_name,
            "uid": "old-pod-2",
            "labels": {**labels, base.CREW_LABEL: other.id},
        },
        "status": {"phase": "Running"},
    }
    assert (await backend.ensure_stopped(other, profile)).state == base.SANDBOX_STOPPING
    assert ("pods", other_name) not in kube.objects


@pytest.mark.asyncio
async def test_stop_keeps_the_claim_and_destroy_removes_everything(world) -> None:
    kube, backend, config, profile = world
    crew = _crew()
    name = base.sandbox_name(crew.id)
    await backend.ensure_running(
        crew, profile, LaunchSpec.build(config, crew, profile, _mint, _no_identity)
    )

    stopping = await backend.ensure_stopped(crew, profile)
    assert stopping.state == base.SANDBOX_STOPPING
    assert set(kube.objects) == {("persistentvolumeclaims", f"{name}-data")}
    delete = next(r for r in kube.requests if r["method"] == "DELETE" and "/jobs/" in r["path"])
    assert delete["body"]["preconditions"]["uid"]
    assert (await backend.ensure_stopped(crew, profile)).state == base.SANDBOX_STOPPED
    assert (await backend.status(crew, profile)).state == base.SANDBOX_STOPPED

    await backend.ensure_running(
        crew, profile, LaunchSpec.build(config, crew, profile, _mint, _no_identity)
    )
    await backend.destroy(crew, profile)
    assert kube.objects == {}
    assert (await backend.status(crew, profile)).state == base.SANDBOX_MISSING
    await backend.destroy(crew, profile)  # nothing there is not an error


@pytest.mark.asyncio
async def test_an_object_this_server_did_not_create_is_never_touched(world) -> None:
    kube, backend, config, profile = world
    crew = _crew()
    name = base.sandbox_name(crew.id)
    kube.objects[("jobs", name)] = {
        "metadata": {"name": name, "uid": "someone-else", "labels": {"app": "other"}},
        "status": {},
    }
    with pytest.raises(SandboxError, match="did not create"):
        await backend.ensure_running(
            crew, profile, LaunchSpec.build(config, crew, profile, _mint, _no_identity)
        )
    with pytest.raises(SandboxError):
        await backend.destroy(crew, profile)
    assert ("jobs", name) in kube.objects
    assert not any(r["method"] == "DELETE" for r in kube.requests)


@pytest.mark.asyncio
async def test_an_api_refusal_reads_as_the_api_message(world) -> None:
    kube, backend, config, profile = world
    kube.forbid = True
    crew = _crew()
    with pytest.raises(SandboxError) as caught:
        await backend.status(crew, profile)
    assert "403" in str(caught.value) and "pods is forbidden" in str(caught.value)


@pytest.mark.asyncio
async def test_a_refused_name_is_never_sent(world) -> None:
    kube, backend, _config_, profile = world
    crew = _crew()
    bad = Crew(**{**crew.__dict__, "id": "../../secrets"})
    with pytest.raises(SandboxError):
        await backend.status(bad, profile)
    assert kube.requests == []


def test_pod_report_reads_a_crash_loop_and_an_exit() -> None:
    crash = pod_report(
        {
            "status": {
                "phase": "Running",
                "containerStatuses": [
                    {"state": {"waiting": {"reason": "CrashLoopBackOff", "message": "back-off"}}}
                ],
            }
        }
    )
    assert crash.state == base.SANDBOX_FAILED and "CrashLoopBackOff" in crash.detail
    ended = pod_report(
        {
            "status": {
                "phase": "Failed",
                "containerStatuses": [
                    {"state": {"terminated": {"reason": "Error", "exitCode": 2}}}
                ],
            }
        }
    )
    assert ended.state == base.SANDBOX_FAILED and "exit code 2" in ended.detail


# -- the connection ------------------------------------------------------------------------


def _kubeconfig(tmp_path: Path, user: dict[str, Any], **cluster: Any) -> Path:
    path = tmp_path / "kubeconfig"
    doc = {
        "apiVersion": "v1",
        "kind": "Config",
        "current-context": "ctx",
        "contexts": [{"name": "ctx", "context": {"cluster": "c", "user": "u"}}],
        "clusters": [{"name": "c", "cluster": {"server": "http://127.0.0.1:1", **cluster}}],
        "users": [{"name": "u", "user": user}],
    }
    # JSON is YAML, so the kubeconfig reader takes it as written.
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


@pytest.mark.asyncio
async def test_a_kubeconfig_token_reaches_the_api(tmp_path: Path, world) -> None:
    kube, _backend, _config_, _profile = world
    path = _kubeconfig(tmp_path, {"token": TOKEN})
    connection = KubeConnection.from_settings({"kubeconfig": str(path), "api_url": kube.url})
    assert TOKEN not in repr(connection)
    assert connection.headers() == {"Authorization": f"Bearer {TOKEN}"}
    assert connection.api_url == kube.url


def test_a_kubeconfig_credential_plugin_is_refused(tmp_path: Path) -> None:
    path = _kubeconfig(tmp_path, {"exec": {"command": "aws", "args": ["eks", "get-token"]}})
    with pytest.raises(SandboxError, match="credential plugin"):
        KubeConnection.from_settings({"kubeconfig": str(path)})


def test_a_kubeconfig_skipping_tls_verification_is_refused(tmp_path: Path) -> None:
    path = _kubeconfig(
        tmp_path,
        {"token": TOKEN},
        server="https://kube.example.com",
        **{"insecure-skip-tls-verify": True},
    )
    with pytest.raises(SandboxError, match="insecure-skip-tls-verify"):
        KubeConnection.from_settings({"kubeconfig": str(path)})


def test_plain_http_is_only_for_loopback(tmp_path: Path) -> None:
    path = _kubeconfig(tmp_path, {"token": TOKEN}, server="http://kube.example.com")
    with pytest.raises(SandboxError, match="https"):
        KubeConnection.from_settings({"kubeconfig": str(path)})


def test_no_api_outside_a_cluster_says_what_to_set(tmp_path: Path) -> None:
    with pytest.raises(SandboxError, match="api_url"):
        KubeConnection.from_settings(
            {}, environ={}, service_account_dir=tmp_path / "no-service-account"
        )


def test_in_cluster_credentials_are_read_from_the_service_account(tmp_path: Path) -> None:
    sa = tmp_path / "sa"
    sa.mkdir()
    (sa / "token").write_text(TOKEN + "\n", encoding="utf-8")
    connection = KubeConnection.from_settings(
        {"api_url": "http://127.0.0.1:6443"}, environ={}, service_account_dir=sa
    )
    assert connection.headers() == {"Authorization": f"Bearer {TOKEN}"}


@pytest.mark.asyncio
async def test_a_pass_reads_every_job_from_paged_lists_not_one_get_each(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    kube, backend, config, profile = world
    monkeypatch.setattr(kubernetes, "LIST_PAGE_SIZE", 1)
    crews = [_crew() for _ in range(5)]
    for crew in crews[:3] + crews[4:]:
        await backend.ensure_running(
            crew, profile, LaunchSpec.build(config, crew, profile, _mint, _no_identity)
        )
    running = kube.pod(base.sandbox_name(crews[0].id))
    assert running is not None
    running["status"] = {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]}
    stopped = crews[1]
    stopped_name = base.sandbox_name(stopped.id)
    del kube.objects[("jobs", stopped_name)]
    for key in [k for k in kube.objects if kube._of_job(k, stopped_name)]:
        del kube.objects[key]
    # Someone else's Job under a Crew's name is never read as the Crew's.
    foreign = crews[2]
    kube.objects[("jobs", base.sandbox_name(foreign.id))]["metadata"]["labels"] = {}
    never = crews[3]
    kube.requests.clear()

    reports = await backend.statuses(crews, profile)

    # Only Crews whose own Job is up are answered; the rest are asked alone.
    assert reports == {
        crews[0].id: SandboxReport(base.SANDBOX_RUNNING),
        crews[4].id: SandboxReport(base.SANDBOX_PROVISIONING, "the pod is starting"),
    }
    # Two of this server's Jobs and three of its Pods, one per page.
    assert [(r["method"], r["path"]) for r in kube.requests] == [
        ("GET", "/apis/batch/v1/namespaces/crews/jobs")
    ] * 2 + [("GET", "/api/v1/namespaces/crews/pods")] * 3
    assert (await backend.status(stopped, profile)).state == base.SANDBOX_STOPPED
    with pytest.raises(SandboxError):
        await backend.status(foreign, profile)
    assert (await backend.status(never, profile)).state == base.SANDBOX_MISSING
