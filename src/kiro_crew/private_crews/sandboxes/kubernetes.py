"""The Kubernetes sandbox backend: one on-demand Job and one PersistentVolumeClaim per Crew.

A Crew runs only while someone uses it or a schedule is due: a start creates a
Job, an idle stop deletes it, and nothing of the Crew runs in between but its
volume. For a Crew whose sandbox name is ``kc-x`` (:func:`~.base.sandbox_name`),
in the profile's namespace:

* ``kc-x-data``, a PersistentVolumeClaim of the profile's ``disk`` (default
  :data:`DEFAULT_DISK`) mounted at the Crew image's home, so the data home, the
  model sign-in and the workspaces survive a stop;
* ``kc-x-launch``, a Secret holding the launch environment, crew key included,
  that the Pod reads with ``envFrom``. It is owned by the Job, so the cluster
  deletes it with the Job, and the backend deletes it itself too;
* ``kc-x``, a ``batch/v1`` Job running one Pod: the profile's image and
  resources, non-root, no privilege escalation, every capability dropped, no
  service account token. ``restartPolicy: OnFailure`` restarts a crashed
  gateway in place up to ``backoffLimit`` (:data:`BACKOFF_LIMIT`); a Job that
  ended (its gateway exited, or it ran out of retries or of the profile's
  ``max_run_seconds``) is removed by the cluster after
  :data:`FINISHED_TTL_SECONDS` and replaced by the next start, so no Crew
  object outlives its use.

Start creates what is missing; stop deletes the Job (its Pod with it) and the
Secret and keeps the claim; destroy deletes all three. Every object carries the
``app.kubernetes.io/managed-by`` and ``kirocrew.dev/crew`` labels, and the backend
deletes only an object whose labels name this server and this Crew, with the
object's UID as a precondition, so a same-named object someone else made is never
touched.

A Crew started before Crews ran as Jobs has a bare Pod named ``kc-x``; every
start, stop and destroy deletes that Pod first (:meth:`KubernetesBackend._retire_bare_pod`),
since it holds the ``ReadWriteOnce`` claim the Job's Pod needs.

Status reads the Job and its Pod: a failed Job's reason, the Pod's phase and
its containers' waiting reasons, so an ``ImagePullBackOff`` or a
``CrashLoopBackOff`` reaches the Crew's owner as the reason it failed. A
reconcile pass reads every Crew's at once (:meth:`KubernetesBackend.statuses`):
one list of the namespace's Jobs and one of its Pods carrying this server's
``managed-by`` label, :data:`LIST_PAGE_SIZE` at a time, instead of a GET per
Crew, so a pass over thousands of Crews is a handful of API calls.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Optional, Sequence
from urllib.parse import quote

from kiro_crew.private_crews.config import SandboxProfile
from kiro_crew.private_crews.sandboxes.base import (
    CONTAINER_HOME,
    CREW_LABEL,
    MANAGED_BY,
    MANAGED_BY_LABEL,
    SANDBOX_FAILED,
    SANDBOX_MISSING,
    SANDBOX_PROVISIONING,
    SANDBOX_RUNNING,
    SANDBOX_STARTING,
    SANDBOX_STOPPED,
    SANDBOX_STOPPING,
    LaunchSpec,
    SandboxError,
    SandboxReport,
    launch_stop_grace,
    sandbox_name,
)
from kiro_crew.private_crews.sandboxes.kube_client import KubeClient, KubeConnection, KubeError
from kiro_crew.private_crews.store import Crew

DEFAULT_DISK = "10Gi"
#: The label this backend puts on a Job's Pods, naming the Job (the Job's own
#: ``job-name`` label is the cluster's, so a selector never depends on it).
JOB_LABEL = "kirocrew.dev/job"
#: The Crew image's user (``deploy/private-crews/Dockerfile.crew``).
CREW_UID = 1000
CONTAINER_NAME = "crew"
#: Objects one list call asks for; the API server pages the rest.
LIST_PAGE_SIZE = 500
#: Crashes of the gateway a Job restarts in place before it counts as failed.
BACKOFF_LIMIT = 3
#: How long the cluster keeps a Job that ended before it deletes it.
FINISHED_TTL_SECONDS = 300

#: Container waiting reasons that do not pass on their own.
FAILED_REASONS = frozenset(
    {
        "ImagePullBackOff",
        "ErrImagePull",
        "ErrImageNeverPull",
        "InvalidImageName",
        "CrashLoopBackOff",
        "CreateContainerError",
        "CreateContainerConfigError",
        "RunContainerError",
    }
)


def _pods(ns: str) -> str:
    return f"/api/v1/namespaces/{ns}/pods"


def _jobs(ns: str) -> str:
    return f"/apis/batch/v1/namespaces/{ns}/jobs"


def _secrets(ns: str) -> str:
    return f"/api/v1/namespaces/{ns}/secrets"


def _claims(ns: str) -> str:
    return f"/api/v1/namespaces/{ns}/persistentvolumeclaims"


def _labels(crew: Crew) -> dict[str, str]:
    return {
        MANAGED_BY_LABEL: MANAGED_BY,
        CREW_LABEL: crew.id,
        "app.kubernetes.io/name": "kirocrew-crew",
    }


def _ours(obj: Mapping[str, Any], crew: Crew) -> bool:
    labels = (obj.get("metadata") or {}).get("labels") or {}
    return labels.get(MANAGED_BY_LABEL) == MANAGED_BY and labels.get(CREW_LABEL) == crew.id


def _resources(profile: SandboxProfile) -> dict[str, Any]:
    wanted = {k: v for k, v in (("cpu", profile.cpu), ("memory", profile.memory)) if v}
    return {"requests": dict(wanted), "limits": dict(wanted)} if wanted else {}


def pod_report(pod: Mapping[str, Any]) -> SandboxReport:
    """What a Pod object says about the Crew's sandbox."""
    meta = pod.get("metadata") or {}
    status = pod.get("status") or {}
    if meta.get("deletionTimestamp"):
        return SandboxReport(SANDBOX_STOPPING, "the pod is being deleted")
    phase = status.get("phase") or "Pending"
    if phase in ("Failed", "Succeeded"):
        reason = status.get("reason") or "the container exited"
        message = status.get("message") or ""
        for cs in status.get("containerStatuses") or []:
            terminated = (cs.get("state") or {}).get("terminated") or {}
            if terminated:
                reason = terminated.get("reason") or reason
                message = message or f"exit code {terminated.get('exitCode')}"
        return SandboxReport(SANDBOX_FAILED, f"the pod ended: {reason} {message}".strip())
    statuses = list(status.get("initContainerStatuses") or []) + list(
        status.get("containerStatuses") or []
    )
    for cs in statuses:
        waiting = (cs.get("state") or {}).get("waiting") or {}
        reason = waiting.get("reason") or ""
        if reason in FAILED_REASONS:
            message = waiting.get("message") or ""
            return SandboxReport(SANDBOX_FAILED, f"{reason}: {message}" if message else reason)
    conditions = {c.get("type"): c for c in status.get("conditions") or [] if isinstance(c, dict)}
    if phase == "Pending":
        scheduled = conditions.get("PodScheduled") or {}
        if scheduled.get("status") == "False":
            reason = scheduled.get("reason") or "not scheduled yet"
            message = scheduled.get("message") or ""
            return SandboxReport(
                SANDBOX_PROVISIONING, f"{reason}: {message}" if message else reason
            )
        for cs in statuses:
            waiting = (cs.get("state") or {}).get("waiting") or {}
            if waiting.get("reason"):
                return SandboxReport(SANDBOX_PROVISIONING, waiting["reason"])
        return SandboxReport(SANDBOX_PROVISIONING, "the pod is starting")
    if phase == "Running":
        ready = (conditions.get("Ready") or {}).get("status") == "True"
        return SandboxReport(SANDBOX_RUNNING if ready else SANDBOX_STARTING)
    return SandboxReport(SANDBOX_STARTING, f"the pod is {phase}")


def job_report(job: Mapping[str, Any], pod: Optional[Mapping[str, Any]]) -> SandboxReport:
    """What a Crew's Job (and its current Pod, when there is one) says about its sandbox."""
    meta = job.get("metadata") or {}
    status = job.get("status") or {}
    if meta.get("deletionTimestamp"):
        return SandboxReport(SANDBOX_STOPPING, "the job is being deleted")
    conditions = {c.get("type"): c for c in status.get("conditions") or [] if isinstance(c, dict)}
    failed = conditions.get("Failed") or {}
    if failed.get("status") == "True":
        reason = failed.get("reason") or "the job failed"
        message = failed.get("message") or ""
        if pod is not None:
            from_pod = pod_report(pod)
            if from_pod.state == SANDBOX_FAILED and from_pod.detail:
                message = message or from_pod.detail
        return SandboxReport(SANDBOX_FAILED, f"{reason}: {message}" if message else reason)
    complete = conditions.get("Complete") or {}
    if complete.get("status") == "True" or (status.get("succeeded") or 0) > 0:
        # The gateway exited on its own: the Crew is down until it is started again.
        return SandboxReport(SANDBOX_STOPPED, "the job finished")
    if pod is None:
        return SandboxReport(SANDBOX_PROVISIONING, "the job is creating its pod")
    report = pod_report(pod)
    if report.state == SANDBOX_FAILED and report.detail.startswith("the pod ended"):
        # OnFailure: the Job restarts the container or makes a new Pod.
        return SandboxReport(SANDBOX_STARTING, report.detail)
    return report


def _current_pod(pods: Sequence[Mapping[str, Any]]) -> Optional[Mapping[str, Any]]:
    """The newest Pod a Job made, one not being deleted first."""
    live = [p for p in pods if not (p.get("metadata") or {}).get("deletionTimestamp")]
    chosen = live or list(pods)
    if not chosen:
        return None
    return max(chosen, key=lambda p: str((p.get("metadata") or {}).get("creationTimestamp") or ""))


class KubernetesBackend:
    """The ``kubernetes`` sandbox backend; see the module docstring."""

    name = "kubernetes"

    def __init__(
        self, connect: Callable[[Mapping[str, Any]], KubeConnection] = KubeConnection.from_settings
    ) -> None:
        self._connect = connect
        self._clients: dict[tuple[str, str, str, str], KubeClient] = {}

    def client(self, profile: SandboxProfile) -> KubeClient:
        settings = profile.settings
        key = (
            str(settings.get("api_url") or ""),
            str(settings.get("kubeconfig") or ""),
            str(settings.get("context") or ""),
            profile.id,
        )
        client = self._clients.get(key)
        if client is None:
            client = self._clients[key] = KubeClient(self._connect(settings))
        return client

    async def close(self) -> None:
        for client in self._clients.values():
            await client.close()
        self._clients.clear()

    @staticmethod
    def _ns(profile: SandboxProfile) -> str:
        return str(profile.settings.get("namespace") or "kirocrew")

    async def _get_ours(
        self, kube: KubeClient, collection: str, name: str, crew: Crew
    ) -> Optional[dict[str, Any]]:
        obj = await kube.request("GET", f"{collection}/{name}")
        if obj is not None and not _ours(obj, crew):
            raise SandboxError(f"{name} exists in the namespace but this server did not create it")
        return obj

    async def _delete_ours(
        self, kube: KubeClient, collection: str, name: str, crew: Crew, grace: Optional[int] = None
    ) -> bool:
        """Delete ``name`` if it is this Crew's; whether anything was there."""
        obj = await self._get_ours(kube, collection, name, crew)
        if obj is None:
            return False
        uid = (obj.get("metadata") or {}).get("uid")
        options: dict[str, Any] = {
            "apiVersion": "v1",
            "kind": "DeleteOptions",
            "propagationPolicy": "Background",
        }
        if uid:
            options["preconditions"] = {"uid": uid}
        if grace is not None:
            options["gracePeriodSeconds"] = grace
        try:
            await kube.request("DELETE", f"{collection}/{name}", options)
        except KubeError as exc:
            if exc.status != 409:  # 409: the precondition failed, it is gone or replaced
                raise
        return True

    async def _retire_bare_pod(
        self, kube: KubeClient, ns: str, name: str, crew: Crew, grace: Optional[int] = None
    ) -> bool:
        """Delete the Crew's Pod from before it ran as a Job; whether one was there."""
        pod = await self._get_ours(kube, _pods(ns), name, crew)
        if pod is None:
            return False
        if not (pod.get("metadata") or {}).get("deletionTimestamp"):
            await self._delete_ours(kube, _pods(ns), name, crew, grace)
        return True

    async def _pod_of(
        self, kube: KubeClient, ns: str, name: str, crew: Crew
    ) -> Optional[Mapping[str, Any]]:
        selector = quote(f"{CREW_LABEL}={crew.id},{JOB_LABEL}={name}", safe="")
        page = await kube.request("GET", f"{_pods(ns)}?labelSelector={selector}") or {}
        pods = [p for p in page.get("items") or [] if isinstance(p, dict) and _ours(p, crew)]
        return _current_pod(pods)

    async def ensure_running(
        self, crew: Crew, profile: SandboxProfile, launch: LaunchSpec
    ) -> SandboxReport:
        kube, ns, name = self.client(profile), self._ns(profile), sandbox_name(crew.id)
        ref = {"backend": "kubernetes", "namespace": ns, "name": name}
        job = await self._get_ours(kube, _jobs(ns), name, crew)
        if job is not None:
            report = job_report(job, await self._pod_of(kube, ns, name, crew))
            if report.state not in (SANDBOX_FAILED, SANDBOX_STOPPED):
                return SandboxReport(report.state, report.detail, ref)
            # An ended Job is replaced: it cannot run again.
            await self._delete_ours(kube, _jobs(ns), name, crew, grace=0)
            await self._delete_ours(kube, _secrets(ns), f"{name}-launch", crew)
            what = "a failed" if report.state == SANDBOX_FAILED else "a finished"
            return SandboxReport(
                SANDBOX_PROVISIONING, f"replacing {what} job ({report.detail})", ref
            )
        if await self._retire_bare_pod(kube, ns, name, crew):
            return SandboxReport(SANDBOX_PROVISIONING, "replacing the crew's pod with a job", ref)
        await self._ensure_claim(kube, ns, name, crew, profile)
        await self._delete_ours(kube, _secrets(ns), f"{name}-launch", crew)
        env = dict(launch.env)
        env.update(await launch.secrets())
        await kube.request("POST", _secrets(ns), self._secret(crew, ns, name, env))
        created = await kube.request("POST", _jobs(ns), self._job(crew, ns, name, profile, launch))
        uid = ((created or {}).get("metadata") or {}).get("uid")
        if uid:
            owner = {
                "metadata": {
                    "ownerReferences": [
                        {"apiVersion": "batch/v1", "kind": "Job", "name": name, "uid": uid}
                    ]
                }
            }
            await kube.request(
                "PATCH",
                f"{_secrets(ns)}/{name}-launch",
                owner,
                content_type="application/merge-patch+json",
            )
        return SandboxReport(SANDBOX_PROVISIONING, "the job is being created", ref)

    async def _ensure_claim(
        self, kube: KubeClient, ns: str, name: str, crew: Crew, profile: SandboxProfile
    ) -> None:
        if await self._get_ours(kube, _claims(ns), f"{name}-data", crew) is not None:
            return
        spec: dict[str, Any] = {
            "accessModes": ["ReadWriteOnce"],
            "resources": {"requests": {"storage": profile.disk or DEFAULT_DISK}},
        }
        storage_class = profile.settings.get("storage_class")
        if storage_class:
            spec["storageClassName"] = storage_class
        claim = {
            "apiVersion": "v1",
            "kind": "PersistentVolumeClaim",
            "metadata": {"name": f"{name}-data", "namespace": ns, "labels": _labels(crew)},
            "spec": spec,
        }
        try:
            await kube.request("POST", _claims(ns), claim)
        except KubeError as exc:
            if exc.status != 409:
                raise

    @staticmethod
    def _secret(crew: Crew, ns: str, name: str, env: Mapping[str, str]) -> dict[str, Any]:
        return {
            "apiVersion": "v1",
            "kind": "Secret",
            "type": "Opaque",
            "metadata": {"name": f"{name}-launch", "namespace": ns, "labels": _labels(crew)},
            "stringData": dict(env),
        }

    @staticmethod
    def _pod(
        crew: Crew, ns: str, name: str, profile: SandboxProfile, launch: LaunchSpec
    ) -> dict[str, Any]:
        settings = profile.settings
        container: dict[str, Any] = {
            "name": CONTAINER_NAME,
            "image": launch.image,
            "envFrom": [{"secretRef": {"name": f"{name}-launch"}}],
            "volumeMounts": [{"name": "home", "mountPath": CONTAINER_HOME}],
            "securityContext": {
                "allowPrivilegeEscalation": False,
                "capabilities": {"drop": ["ALL"]},
            },
        }
        resources = _resources(profile)
        if resources:
            container["resources"] = resources
        spec: dict[str, Any] = {
            # A crashed gateway restarts in place; one that exits cleanly ends the Job.
            "restartPolicy": "OnFailure",
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            # The gateway drains on SIGTERM (``hosted_drain``): the drain's bound
            # plus its shutdown, so a Pod deleted by anyone lets its work finish.
            "terminationGracePeriodSeconds": launch_stop_grace(launch.env),
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": CREW_UID,
                "runAsGroup": CREW_UID,
                "fsGroup": CREW_UID,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "containers": [container],
            "volumes": [{"name": "home", "persistentVolumeClaim": {"claimName": f"{name}-data"}}],
        }
        if settings.get("service_account"):
            spec["serviceAccountName"] = settings["service_account"]
        if settings.get("node_selector"):
            spec["nodeSelector"] = dict(settings["node_selector"])
        if settings.get("image_pull_secret"):
            spec["imagePullSecrets"] = [{"name": settings["image_pull_secret"]}]
        return {"metadata": {"labels": {**_labels(crew), JOB_LABEL: name}}, "spec": spec}

    @classmethod
    def _job(
        cls, crew: Crew, ns: str, name: str, profile: SandboxProfile, launch: LaunchSpec
    ) -> dict[str, Any]:
        spec: dict[str, Any] = {
            "parallelism": 1,
            "completions": 1,
            "backoffLimit": BACKOFF_LIMIT,
            "ttlSecondsAfterFinished": FINISHED_TTL_SECONDS,
            "template": cls._pod(crew, ns, name, profile, launch),
        }
        deadline = profile.settings.get("max_run_seconds")
        if isinstance(deadline, int) and not isinstance(deadline, bool) and deadline > 0:
            spec["activeDeadlineSeconds"] = deadline
        return {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": name, "namespace": ns, "labels": _labels(crew)},
            "spec": spec,
        }

    async def ensure_stopped(self, crew: Crew, profile: SandboxProfile) -> SandboxReport:
        kube, ns, name = self.client(profile), self._ns(profile), sandbox_name(crew.id)
        job = await self._get_ours(kube, _jobs(ns), name, crew)
        if job is not None and not (job.get("metadata") or {}).get("deletionTimestamp"):
            # The Pod's own grace (``terminationGracePeriodSeconds``) applies.
            await self._delete_ours(kube, _jobs(ns), name, crew)
        bare = await self._retire_bare_pod(kube, ns, name, crew)
        await self._delete_ours(kube, _secrets(ns), f"{name}-launch", crew)
        if job is not None or bare or await self._pod_of(kube, ns, name, crew) is not None:
            return SandboxReport(SANDBOX_STOPPING, "the job is being deleted")
        return SandboxReport(SANDBOX_STOPPED)

    async def destroy(self, crew: Crew, profile: SandboxProfile) -> None:
        kube, ns, name = self.client(profile), self._ns(profile), sandbox_name(crew.id)
        await self._delete_ours(kube, _jobs(ns), name, crew, grace=0)
        await self._retire_bare_pod(kube, ns, name, crew, grace=0)
        await self._delete_ours(kube, _secrets(ns), f"{name}-launch", crew)
        await self._delete_ours(kube, _claims(ns), f"{name}-data", crew)

    async def _list_ours(self, kube: KubeClient, collection: str) -> dict[str, dict[str, Any]]:
        """Every object in ``collection`` this server manages, by name, a page at a time."""
        selector = quote(f"{MANAGED_BY_LABEL}={MANAGED_BY}", safe="")
        found: dict[str, dict[str, Any]] = {}
        token = ""
        while True:
            query = f"?labelSelector={selector}&limit={LIST_PAGE_SIZE}"
            if token:
                query += f"&continue={quote(token, safe='')}"
            page = await kube.request("GET", collection + query) or {}
            for item in page.get("items") or []:
                name = (item.get("metadata") or {}).get("name") if isinstance(item, dict) else None
                if isinstance(name, str):
                    found[name] = item
            token = str((page.get("metadata") or {}).get("continue") or "")
            if not token:
                return found

    async def statuses(
        self, crews: Sequence[Crew], profile: SandboxProfile
    ) -> dict[str, SandboxReport]:
        """Every Crew whose Job exists, from one paged list of Jobs and one of Pods.

        A Crew with no Job in the list (stopped, never started, or its name taken
        by an object this server did not make) is left out, so it is asked alone
        and answered exactly as :meth:`status` answers.
        """
        kube, ns = self.client(profile), self._ns(profile)
        jobs = await self._list_ours(kube, _jobs(ns))
        by_job: dict[str, list[dict[str, Any]]] = {}
        for pod in (await self._list_ours(kube, _pods(ns))).values():
            owner = ((pod.get("metadata") or {}).get("labels") or {}).get(JOB_LABEL)
            if isinstance(owner, str):
                by_job.setdefault(owner, []).append(pod)
        reports: dict[str, SandboxReport] = {}
        for crew in crews:
            name = sandbox_name(crew.id)
            job = jobs.get(name)
            if job is not None and _ours(job, crew):
                pods = [p for p in by_job.get(name, []) if _ours(p, crew)]
                reports[crew.id] = job_report(job, _current_pod(pods))
        return reports

    async def status(self, crew: Crew, profile: SandboxProfile) -> SandboxReport:
        kube, ns, name = self.client(profile), self._ns(profile), sandbox_name(crew.id)
        job = await self._get_ours(kube, _jobs(ns), name, crew)
        if job is not None:
            return job_report(job, await self._pod_of(kube, ns, name, crew))
        bare = await self._get_ours(kube, _pods(ns), name, crew)
        if bare is not None:
            return pod_report(bare)
        if await self._pod_of(kube, ns, name, crew) is not None:
            return SandboxReport(SANDBOX_STOPPING, "the job's pod is being deleted")
        claim = await self._get_ours(kube, _claims(ns), f"{name}-data", crew)
        return SandboxReport(SANDBOX_STOPPED if claim is not None else SANDBOX_MISSING)
