"""Identifiers the server mints, and the grammar each must match.

Every id is random or a one-way digest, lower-case base32 so it is safe in a DNS
label, a URL path segment and a relay header alike. The secrets (crew keys, API
tokens, runner tokens, tickets, session ids) are stored as SHA-256 only
(:func:`secret_digest`), so a copy of the database admits nobody.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets

from kiro_crew.relay_client.protocol import ENDPOINT_ID_RE, USER_ID_RE

#: Lengths, in base32 characters, of the random part of each id.
CREW_ID_CHARS = 20
ENDPOINT_ID_CHARS = 26
MEMBER_ID_CHARS = 26
SHORT_ID_CHARS = 16

CREW_ID_RE = re.compile(r"c-[a-z2-7]{%d}" % CREW_ID_CHARS)
MEMBER_ID_RE = re.compile(r"m-[a-z2-7]{%d}" % MEMBER_ID_CHARS)
SHARE_ID_RE = re.compile(r"s-[a-z2-7]{%d}" % SHORT_ID_CHARS)
RUNNER_ID_RE = re.compile(r"r-[a-z2-7]{%d}" % SHORT_ID_CHARS)
TOKEN_ID_RE = re.compile(r"t-[a-z2-7]{%d}" % SHORT_ID_CHARS)
INSTANCE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")

#: Secret prefixes, so a leaked value names what it is (and secret scanners can).
CREW_KEY_PREFIX = "pck_"
API_TOKEN_PREFIX = "pcs_pat_"
RUNNER_TOKEN_PREFIX = "pcr_"
REGISTRATION_TOKEN_PREFIX = "pcreg_"
SECRET_BYTES = 32


def _b32(raw: bytes, chars: int) -> str:
    return base64.b32encode(raw).decode("ascii").lower().rstrip("=")[:chars]


def random_b32(chars: int) -> str:
    """``chars`` random lower-case base32 characters (5 bits each)."""
    return _b32(secrets.token_bytes((chars * 5 + 7) // 8 + 1), chars)


def new_crew_id() -> str:
    return "c-" + random_b32(CREW_ID_CHARS)


def new_endpoint_id() -> str:
    endpoint = random_b32(ENDPOINT_ID_CHARS)
    assert ENDPOINT_ID_RE.match(endpoint)
    return endpoint


def new_share_id() -> str:
    return "s-" + random_b32(SHORT_ID_CHARS)


def new_runner_id() -> str:
    return "r-" + random_b32(SHORT_ID_CHARS)


def new_token_id() -> str:
    return "t-" + random_b32(SHORT_ID_CHARS)


def member_id_for(provider: str, issuer: str, subject: str) -> str:
    """The member id for a verified ``(provider, issuer, subject)``.

    Deterministic, so one person is one member however many times they sign in,
    and opaque: it reveals neither the login nor the email. Each part is
    length-prefixed so no two keys share a digest input.
    """
    material = "".join(f"{len(part)}:{part}" for part in (provider, issuer, subject))
    digest = hashlib.sha256(material.encode("utf-8")).digest()
    return "m-" + _b32(digest, MEMBER_ID_CHARS)


def relay_user_id(member_id: str) -> str:
    """The ``user`` the relay names a member by: the member id itself.

    It is opaque already, and the relay user ID grammar admits it, so a Crew
    keys the same Shared Crew principal on every visit.
    """
    if not MEMBER_ID_RE.fullmatch(member_id) or not USER_ID_RE.match(member_id):
        raise ValueError("not a member id")
    return member_id


def new_secret(prefix: str) -> str:
    """A fresh secret: ``prefix`` plus 32 random bytes, base64url."""
    return prefix + secrets.token_urlsafe(SECRET_BYTES)


def secret_digest(secret: str) -> str:
    """The stored form of a secret: hex SHA-256 of its UTF-8 bytes."""
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def same_digest(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("ascii", "replace"), b.encode("ascii", "replace"))
