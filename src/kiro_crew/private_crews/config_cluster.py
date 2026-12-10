"""The ``cluster`` section of the server's config: replicas sharing one database.

Without it the server is one process on ``state.db`` under its home. With it,
any number of identical replicas run behind one load balancer on a shared
PostgreSQL database (:mod:`~kiro_crew.private_crews.cluster`)::

    "cluster": {
        "database_url": "env:KIROCREW_PRIVATE_CREWS_DATABASE_URL",
        "database_schema": "private_crews",
        "secret": "env:KIROCREW_PRIVATE_CREWS_CLUSTER_SECRET",
        "replica_url": "env:KIROCREW_PRIVATE_CREWS_REPLICA_URL"
    }

* ``database_url`` -- a ``postgresql://`` URL, as an ``env:`` or ``file:``
  reference: it carries the database password.
* ``database_schema`` -- optional; the schema the records live in (created when
  missing), so one database can hold several servers.
* ``secret`` -- a reference to at least 32 characters every replica shares. It
  signs the calls replicas make to each other (a viewer's request handed to the
  replica holding its Crew's connection, a lifecycle call handed to the
  reconciler's leader), so nothing outside the replicas can make one.
* ``replica_url`` -- how the other replicas reach this one, ``http://<pod
  address>:<port>``: a reference (each replica has its own) or, on one host, the
  URL itself.

The section lives in ``server.json`` only: like ``listen``, the server needs it
before it can read anything else.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from kiro_crew.private_crews.config import (
    _SECRET_REF_RE,
    ClusterSettings,
    ConfigError,
    _known,
    _obj,
    _text,
    resolve_secret,
)

_SCHEMA_RE = re.compile(r"[a-z_][a-z0-9_]{0,62}")
#: The shortest shared secret replicas sign their calls with.
MIN_SECRET_CHARS = 32


def cluster_settings(raw: Any) -> ClusterSettings:
    """Read ``cluster``; raises :class:`ConfigError` naming the bad field."""
    data = _obj(raw, "cluster")
    _known(data, "cluster", ("database_url", "database_schema", "secret", "replica_url"))
    database_url = _reference(data, "database_url")
    schema = _text(data, "database_schema", "cluster", limit=63)
    if schema and not _SCHEMA_RE.fullmatch(schema):
        raise ConfigError("cluster.database_schema must be lower-case letters, digits and _")
    secret = _reference(data, "secret")
    replica_url = _text(data, "replica_url", "cluster", limit=1024)
    if replica_url and not _SECRET_REF_RE.fullmatch(replica_url):
        check_replica_url(replica_url)
    if database_url and not (secret and replica_url):
        raise ConfigError("cluster.secret and cluster.replica_url are required with a database")
    if (secret or replica_url or schema) and not database_url:
        raise ConfigError("cluster.database_url is required for a cluster")
    return ClusterSettings(
        database_url=database_url,
        database_schema=schema,
        secret=secret,
        replica_url=replica_url,
    )


def _reference(data: dict[str, Any], key: str) -> str:
    value = _text(data, key, "cluster", limit=1100)
    if value and (not _SECRET_REF_RE.fullmatch(value) or value.startswith("vault:")):
        raise ConfigError(f"cluster.{key} must be an env:NAME or file:/path reference")
    return value


def check_replica_url(url: str) -> str:
    """``url`` when it is a plain ``http(s)://host[:port]`` base; else :class:`ConfigError`."""
    try:
        parts = urlsplit(url)
        parts.port  # raises ValueError for a port that is not a number
    except ValueError as exc:
        raise ConfigError("cluster.replica_url must be http://host:port") from exc
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise ConfigError("cluster.replica_url must be http://host:port, with no path")
    return url.rstrip("/")


def resolved(settings: ClusterSettings) -> tuple[str, str, str]:
    """``(database_url, secret, replica_url)`` resolved now; :class:`ConfigError` if unusable."""
    database_url = resolve_secret(settings.database_url)
    if urlsplit(database_url).scheme not in ("postgresql", "postgres"):
        raise ConfigError("cluster.database_url must name a postgresql:// URL")
    secret = resolve_secret(settings.secret)
    if len(secret) < MIN_SECRET_CHARS:
        raise ConfigError(f"cluster.secret must be at least {MIN_SECRET_CHARS} characters")
    url = settings.replica_url
    if _SECRET_REF_RE.fullmatch(url):
        url = resolve_secret(url)
    return database_url, secret, check_replica_url(url)
