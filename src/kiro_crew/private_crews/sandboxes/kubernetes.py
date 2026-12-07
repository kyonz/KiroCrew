"""The Kubernetes sandbox backend: one Pod and one PersistentVolumeClaim per Crew.

For a Crew whose sandbox name is ``kc-x`` (:func:`~.base.sandbox_name`), in the
profile's namespace:

* ``kc-x-data``, a PersistentVolumeClaim of the profile's ``disk`` (default
  :data:`DEFAULT_DISK`) mounted at the Crew image's home, so the data home, the
  model sign-in and the workspaces survive a stop;
* ``kc-x-launch``, a Secret holding the launch environment, crew key included,
  that the Pod reads with ``envFrom``. It is owned by the Pod, so the cluster
  deletes it with the Pod, and the backend deletes it itself too;
* ``kc-x``, the Pod: the profile's image and resources, non-root, no privilege
  escalation, every capability dropped, no service account token.

Start creates what is missing; stop deletes the Pod and the Secret and keeps the
claim; destroy deletes all three. Every object carries the
``app.kubernetes.io/managed-by`` and ``kirocrew.dev/crew`` labels, and the backend
deletes only an object whose labels name this server and this Crew, with the
object's UID as a precondition, so a same-named object someone else made is never
touched.

Status reads the Pod: its phase and its containers' waiting reasons, so an
``ImagePullBackOff`` or a ``CrashLoopBackOff`` reaches the Crew's owner as the
reason it failed.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Optional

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
    sandbox_name,
)
from kiro_crew.private_crews.sandboxes.kube_client import KubeClient, KubeConnection, KubeError
from kiro_crew.private_crews.store import Crew

DEFAULT_DISK = "10Gi"
#: The Crew image's user (``deploy/private-crews/Dockerfile.crew``).
CREW_UID = 1000
STOP_GRACE_SECONDS = 30
CONTAINER_NAME = "crew"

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

    async def ensure_running(
        self, crew: Crew, profile: SandboxProfile, launch: LaunchSpec
    ) -> SandboxReport:
        kube, ns, name = self.client(profile), self._ns(profile), sandbox_name(crew.id)
        ref = {"backend": "kubernetes", "namespace": ns, "name": name}
        pod = await self._get_ours(kube, _pods(ns), name, crew)
        if pod is not None:
            report = pod_report(pod)
            if report.state != SANDBOX_FAILED:
                return SandboxReport(report.state, report.detail, ref)
            await self._delete_ours(kube, _pods(ns), name, crew, grace=0)
            await self._delete_ours(kube, _secrets(ns), f"{name}-launch", crew)
            return SandboxReport(
                SANDBOX_PROVISIONING, f"replacing a failed pod ({report.detail})", ref
            )
        await self._ensure_claim(kube, ns, name, crew, profile)
        await self._delete_ours(kube, _secrets(ns), f"{name}-launch", crew)
        env = dict(launch.env)
        env.update(await launch.secrets())
        await kube.request("POST", _secrets(ns), self._secret(crew, ns, name, env))
        created = await kube.request("POST", _pods(ns), self._pod(crew, ns, name, profile, launch))
        uid = ((created or {}).get("metadata") or {}).get("uid")
        if uid:
            owner = {
                "metadata": {
                    "ownerReferences": [
                        {"apiVersion": "v1", "kind": "Pod", "name": name, "uid": uid}
                    ]
                }
            }
            await kube.request(
                "PATCH",
                f"{_secrets(ns)}/{name}-launch",
                owner,
                content_type="application/merge-patch+json",
            )
        return SandboxReport(SANDBOX_PROVISIONING, "the pod is being created", ref)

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
            "restartPolicy": "Always",
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "terminationGracePeriodSeconds": STOP_GRACE_SECONDS,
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
        return {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {"name": name, "namespace": ns, "labels": _labels(crew)},
            "spec": spec,
        }

    async def ensure_stopped(self, crew: Crew, profile: SandboxProfile) -> SandboxReport:
        kube, ns, name = self.client(profile), self._ns(profile), sandbox_name(crew.id)
        pod = await self._get_ours(kube, _pods(ns), name, crew)
        if pod is not None and not (pod.get("metadata") or {}).get("deletionTimestamp"):
            await self._delete_ours(kube, _pods(ns), name, crew, grace=STOP_GRACE_SECONDS)
        await self._delete_ours(kube, _secrets(ns), f"{name}-launch", crew)
        if pod is not None:
            return SandboxReport(SANDBOX_STOPPING, "the pod is being deleted")
        return SandboxReport(SANDBOX_STOPPED)

    async def destroy(self, crew: Crew, profile: SandboxProfile) -> None:
        kube, ns, name = self.client(profile), self._ns(profile), sandbox_name(crew.id)
        await self._delete_ours(kube, _pods(ns), name, crew, grace=0)
        await self._delete_ours(kube, _secrets(ns), f"{name}-launch", crew)
        await self._delete_ours(kube, _claims(ns), f"{name}-data", crew)

    async def status(self, crew: Crew, profile: SandboxProfile) -> SandboxReport:
        kube, ns, name = self.client(profile), self._ns(profile), sandbox_name(crew.id)
        pod = await self._get_ours(kube, _pods(ns), name, crew)
        if pod is not None:
            return pod_report(pod)
        claim = await self._get_ours(kube, _claims(ns), f"{name}-data", crew)
        return SandboxReport(SANDBOX_STOPPED if claim is not None else SANDBOX_MISSING)
