"""A small Kubernetes API client over aiohttp: only what the sandbox backend calls.

No client library: the backend reads and writes three kinds of object (Pods,
PersistentVolumeClaims and Secrets) in one namespace, which plain JSON over HTTPS
covers. The connection comes from one of:

* **In cluster** (no ``api_url`` and no ``kubeconfig``): the service account the
  server's pod runs as, ``KUBERNETES_SERVICE_HOST``/``PORT`` and the token and CA
  under ``/var/run/secrets/kubernetes.io/serviceaccount``. The token is read again
  every minute, because a projected token rotates.
* **A kubeconfig** (``kubeconfig``, optional ``context``): its cluster's server and
  CA, and its user's bearer token, token file or client certificate. An ``exec``
  credential plugin is not run: the server never executes a program a config file
  names. ``insecure-skip-tls-verify`` is refused.
* **An API URL alone** (``api_url``): for a ``kubectl proxy`` on loopback, or with
  the in-cluster credentials when they exist.

``api_url`` always wins over the kubeconfig's server. Tokens and keys are held in
memory only: a client certificate given as data is written to an owner-only
temporary file for the TLS library to load, then deleted.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import ssl
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

import aiohttp
import yaml  # type: ignore[import-untyped]

from kiro_crew.owner_only_files import write_text_owner_only
from kiro_crew.private_crews.sandboxes.base import SandboxError, short_detail
from kiro_crew.relay_client.protocol import is_loopback_host

SERVICE_ACCOUNT_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
REQUEST_TIMEOUT = 30.0
TOKEN_REREAD_SECONDS = 60.0
KUBECONFIG_MAX_BYTES = 1024 * 1024


class KubeError(SandboxError):
    """A Kubernetes API call that failed; ``status`` is the HTTP status (0: no answer)."""

    def __init__(self, message: str, status: int = 0, reason: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.reason = reason


def _b64(value: str, what: str) -> bytes:
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise SandboxError(f"the kubeconfig's {what} is not base64") from None


def _named(entries: object, name: str, kind: str) -> dict[str, Any]:
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict) and entry.get("name") == name:
            body = entry.get(kind)
            if isinstance(body, dict):
                return body
    raise SandboxError(f"the kubeconfig has no {kind} named {name!r}")


class _TokenFile:
    """A bearer token read from a file, again every :data:`TOKEN_REREAD_SECONDS`."""

    def __init__(self, path: Path, clock: Callable[[], float]) -> None:
        self.path = path
        self.clock = clock
        self._value = ""
        self._read_at = 0.0

    def __repr__(self) -> str:
        return f"_TokenFile({str(self.path)!r})"

    def __call__(self) -> str:
        now = self.clock()
        if not self._value or now - self._read_at >= TOKEN_REREAD_SECONDS:
            try:
                self._value = self.path.read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise SandboxError(
                    f"the Kubernetes token file is unreadable ({type(exc).__name__})"
                ) from None
            self._read_at = now
        return self._value


class KubeConnection:
    """Where the API is and how to authenticate to it. ``repr`` never shows a token."""

    def __init__(
        self,
        api_url: str,
        *,
        ssl_context: Optional[ssl.SSLContext] = None,
        token: Optional[Callable[[], str]] = None,
    ) -> None:
        self.api_url = api_url.rstrip("/")
        self.ssl_context = ssl_context
        self._token = token

    def __repr__(self) -> str:
        return f"KubeConnection(api_url={self.api_url!r})"

    def headers(self) -> dict[str, str]:
        token = self._token() if self._token else ""
        return {"Authorization": f"Bearer {token}"} if token else {}

    @classmethod
    def from_settings(
        cls,
        settings: Mapping[str, Any],
        *,
        environ: Optional[Mapping[str, str]] = None,
        service_account_dir: Path = SERVICE_ACCOUNT_DIR,
        clock: Callable[[], float] = time.time,
    ) -> "KubeConnection":
        env = os.environ if environ is None else environ
        api_url = str(settings.get("api_url") or "")
        kubeconfig = str(settings.get("kubeconfig") or "")
        if kubeconfig:
            return cls._from_kubeconfig(
                Path(kubeconfig).expanduser(), str(settings.get("context") or ""), api_url, clock
            )
        token_path = service_account_dir / "token"
        ca_path = service_account_dir / "ca.crt"
        in_cluster = token_path.is_file()
        if not api_url:
            host, port = env.get("KUBERNETES_SERVICE_HOST", ""), env.get(
                "KUBERNETES_SERVICE_PORT", "443"
            )
            if not host or not in_cluster:
                raise SandboxError(
                    "no Kubernetes API: set kubernetes.api_url or kubernetes.kubeconfig, "
                    "or run the server in the cluster"
                )
            api_url = f"https://{host if ':' not in host else '[' + host + ']'}:{port}"
        context = None
        if api_url.startswith("https://"):
            context = ssl.create_default_context(cafile=str(ca_path) if ca_path.is_file() else None)
        _check_scheme(api_url)
        return cls(
            api_url,
            ssl_context=context,
            token=_TokenFile(token_path, clock) if in_cluster else None,
        )

    @classmethod
    def _from_kubeconfig(
        cls, path: Path, context_name: str, api_url: str, clock: Callable[[], float]
    ) -> "KubeConnection":
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise SandboxError(f"the kubeconfig is unreadable ({type(exc).__name__})") from None
        if len(raw) > KUBECONFIG_MAX_BYTES:
            raise SandboxError("the kubeconfig is too large")
        try:
            data = yaml.safe_load(raw.decode("utf-8"))
        except (UnicodeDecodeError, yaml.YAMLError):
            raise SandboxError("the kubeconfig is not valid YAML") from None
        if not isinstance(data, dict):
            raise SandboxError("the kubeconfig is not a mapping")
        name = context_name or str(data.get("current-context") or "")
        if not name:
            raise SandboxError("the kubeconfig names no context: set kubernetes.context")
        context = _named(data.get("contexts"), name, "context")
        cluster = _named(data.get("clusters"), str(context.get("cluster", "")), "cluster")
        user = _named(data.get("users"), str(context.get("user", "")), "user")
        server = api_url or str(cluster.get("server") or "")
        if not server:
            raise SandboxError("the kubeconfig's cluster names no server")
        _check_scheme(server)
        if cluster.get("insecure-skip-tls-verify"):
            raise SandboxError("a kubeconfig with insecure-skip-tls-verify is refused")
        if "exec" in user or "auth-provider" in user:
            raise SandboxError(
                "the kubeconfig's user runs a credential plugin, which this server never "
                "runs: use a service account token or a client certificate"
            )
        ssl_context: Optional[ssl.SSLContext] = None
        if server.startswith("https://"):
            ssl_context = ssl.create_default_context()
            if cluster.get("certificate-authority-data"):
                ca = _b64(str(cluster["certificate-authority-data"]), "certificate-authority-data")
                ssl_context.load_verify_locations(cadata=ca.decode("ascii", "replace"))
            elif cluster.get("certificate-authority"):
                ssl_context.load_verify_locations(
                    cafile=_relative(path, cluster["certificate-authority"])
                )
            _load_client_cert(ssl_context, path, user)
        token: Optional[Callable[[], str]] = None
        if user.get("token"):
            static = str(user["token"])
            token = lambda: static  # noqa: E731 - a closure keeps the value out of repr
        elif user.get("tokenFile"):
            token = _TokenFile(Path(_relative(path, user["tokenFile"])), clock)
        return cls(server, ssl_context=ssl_context, token=token)


def _relative(config: Path, value: object) -> str:
    candidate = Path(str(value)).expanduser()
    return str(candidate if candidate.is_absolute() else config.parent / candidate)


def _check_scheme(url: str) -> None:
    if url.startswith("https://"):
        return
    host = (
        url[len("http://") :].split("/")[0].rsplit(":", 1)[0] if url.startswith("http://") else ""
    )
    if host and is_loopback_host(host.strip("[]")):
        return
    raise SandboxError("the Kubernetes API URL must be https:// (http:// only on loopback)")


def _load_client_cert(context: ssl.SSLContext, config: Path, user: Mapping[str, Any]) -> None:
    cert_data, key_data = user.get("client-certificate-data"), user.get("client-key-data")
    cert_file, key_file = user.get("client-certificate"), user.get("client-key")
    if cert_file and key_file:
        context.load_cert_chain(_relative(config, cert_file), _relative(config, key_file))
        return
    if not (cert_data and key_data):
        return
    cert = _b64(str(cert_data), "client-certificate-data").decode("ascii", "replace")
    key = _b64(str(key_data), "client-key-data").decode("ascii", "replace")
    with tempfile.TemporaryDirectory(prefix="kc-kube-") as scratch:
        cert_path, key_path = Path(scratch) / "client.crt", Path(scratch) / "client.key"
        write_text_owner_only(cert_path, cert)
        write_text_owner_only(key_path, key)
        try:
            context.load_cert_chain(str(cert_path), str(key_path))
        except ssl.SSLError:
            raise SandboxError("the kubeconfig's client certificate does not load") from None


class KubeClient:
    """JSON calls against one connection; one aiohttp session, made on first use."""

    def __init__(self, connection: KubeConnection) -> None:
        self.connection = connection
        self._session: Optional[aiohttp.ClientSession] = None

    async def close(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            await session.close()

    async def request(
        self,
        method: str,
        path: str,
        body: Optional[Mapping[str, Any]] = None,
        *,
        content_type: str = "application/json",
    ) -> Optional[dict[str, Any]]:
        """The decoded answer; ``None`` for a 404. Any other failure is :class:`KubeError`."""
        if self._session is None:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)
            )
        headers = {"Accept": "application/json", **self.connection.headers()}
        data = None
        if body is not None:
            headers["Content-Type"] = content_type
            data = json.dumps(body).encode("utf-8")
        try:
            async with self._session.request(
                method,
                self.connection.api_url + path,
                data=data,
                headers=headers,
                ssl=self.connection.ssl_context if self.connection.ssl_context else True,
                allow_redirects=False,
            ) as resp:
                text = await resp.text(encoding="utf-8", errors="replace")
                status = resp.status
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise KubeError(f"the Kubernetes API is unreachable ({type(exc).__name__})") from None
        if status == 404:
            return None
        try:
            decoded = json.loads(text) if text else {}
        except ValueError:
            decoded = {}
        if not isinstance(decoded, dict):
            decoded = {}
        if status >= 400:
            message = short_detail(decoded.get("message") or "")
            raise KubeError(
                f"the Kubernetes API answered {status}" + (f": {message}" if message else ""),
                status,
                str(decoded.get("reason") or ""),
            )
        return decoded
