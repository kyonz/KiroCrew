"""The server's signing key, its key set, and the relay tokens it mints and checks.

The server is the issuer a hosted Crew trusts: ``iss`` is ``public_url`` and the
key set is published at ``<public_url>/.well-known/jwks.json``, the path relay
protocol v1 fixes for every issuer (``relay_client.access_token.KEY_SET_PATH``).
One ES256 (P-256) key signs everything; it is created on first start under
``<server home>/keys/`` and never leaves that file. A retired key stays in the
key set until every token it signed has expired, so a rotation never cuts a
Crew off mid-lease.

Host tokens let one Crew instance hold its endpoint's host connection; access
tokens name the person a relayed request is from. Every Crew this server hosts
can be shared, so both always carry the relay's ``kind`` ``team``
(:data:`RELAY_CREW_KIND`): a Crew bound as ``team`` admits each person the server
minted an access token for, and tells its owner apart by the launch contract
(``KIROCREW_PRIVATE_CREWS_OWNER``), never by the token. Both last at most 300 seconds,
the most a Crew accepts. A token is never logged or put in a ``repr``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
    encode_dss_signature,
)

from kiro_crew.embedding.claims import EMBED_COMPONENTS_CLAIM, EMBED_ORIGIN_CLAIM
from kiro_crew.owner_only_files import mkdirs_owner_only, write_text_owner_only
from kiro_crew.relay_client.access_token import (
    ACCESS_TOKEN_ALG,
    ACCESS_TOKEN_AUDIENCE,
    ACCESS_TOKEN_TYPE,
    KEY_SET_PATH,
    MAX_TOKEN_LIFETIME_SECONDS,
)
from kiro_crew.relay_client.protocol import ENDPOINT_ID_RE

HOST_TOKEN_TYPE = "kiro-relay-host+jwt"
HOST_TOKEN_AUDIENCE = "kiro-relay/host"
TOKEN_LIFETIME_SECONDS = MAX_TOKEN_LIFETIME_SECONDS
#: Skew allowed when this server checks a token it minted.
CLOCK_SKEW_SECONDS = 30
KEY_DIR = "keys"
KEY_FILE = "signing-key.pem"
RETIRED_KEY_FILE = "retired-key.pem"
#: Where a cluster keeps its signing keys, sealed, in the shared database's ``meta``.
SHARED_KEY_NAME = "signing-key"
SHARED_RETIRED_KEY_NAME = "signing-key-retired"
#: The relay protocol's Crew kind on every token this server mints and accepts.
RELAY_CREW_KIND = "team"
MAX_TOKEN_CHARS = 4096
_P256_COORD_BYTES = 32


class TokenRefused(Exception):
    """A token this server will not honor; ``code`` names the reason only."""

    def __init__(self, code: str) -> None:
        super().__init__(f"token refused ({code})")
        self.code = code


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(part: str) -> bytes:
    if not part or "=" in part:
        raise TokenRefused("malformed")
    try:
        return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
    except ValueError:
        raise TokenRefused("malformed") from None


def _kid(key: ec.EllipticCurvePublicKey) -> str:
    der = key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return "pc-" + b64url(hashlib.sha256(der).digest())[:22]


def _jwk(key: ec.EllipticCurvePublicKey) -> dict[str, str]:
    numbers = key.public_numbers()
    return {
        "kty": "EC",
        "crv": "P-256",
        "alg": ACCESS_TOKEN_ALG,
        "use": "sig",
        "kid": _kid(key),
        "x": b64url(numbers.x.to_bytes(_P256_COORD_BYTES, "big")),
        "y": b64url(numbers.y.to_bytes(_P256_COORD_BYTES, "big")),
    }


def _load_key(path: Path) -> Optional[ec.EllipticCurvePrivateKey]:
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    return _key_from_pem(data, str(path))


def _key_from_pem(data: bytes, where: str) -> ec.EllipticCurvePrivateKey:
    key = serialization.load_pem_private_key(data, password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
        raise ValueError(f"{where} is not a P-256 private key")
    return key


def _pem(key: ec.EllipticCurvePrivateKey) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")


@dataclass(frozen=True)
class HostClaims:
    """What a verified host token names."""

    endpoint_id: str
    subject: str
    instance_id: str
    issued_at: float
    expires_at: float
    jti: str


@dataclass(frozen=True)
class AccessClaims:
    """What a verified access token names."""

    user: str
    endpoint_id: str
    expires_at: float


class Signer:
    """The server's issuer: one current key, at most one retired key still published."""

    def __init__(
        self,
        issuer: str,
        region: str,
        key: ec.EllipticCurvePrivateKey,
        *,
        retired: Optional[ec.EllipticCurvePrivateKey] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.issuer = issuer
        self.region = region
        self._key = key
        self._retired = retired
        self.kid = _kid(key.public_key())
        self.clock = clock

    def __repr__(self) -> str:
        return f"Signer(issuer={self.issuer!r}, kid={self.kid!r})"

    @classmethod
    def load_or_create(
        cls, home: Path, issuer: str, region: str, *, clock: Callable[[], float] = time.time
    ) -> "Signer":
        directory = Path(home) / KEY_DIR
        mkdirs_owner_only(directory)
        key = _load_key(directory / KEY_FILE)
        if key is None:
            key = ec.generate_private_key(ec.SECP256R1())
            write_text_owner_only(directory / KEY_FILE, _pem(key))
        retired = _load_key(directory / RETIRED_KEY_FILE)
        return cls(issuer, region, key, retired=retired, clock=clock)

    @classmethod
    def load_or_create_shared(
        cls,
        store: Any,
        box: Any,
        issuer: str,
        region: str,
        *,
        clock: Callable[[], float] = time.time,
    ) -> "Signer":
        """The cluster's key, sealed in the shared database (``meta``) under ``box``.

        Every replica of a cluster signs with the same key; the first replica (or
        ``kirocrew private-crews migrate``) to find none creates it, and the
        insert-if-absent makes replicas starting together agree on one.
        """
        fresh = box.seal(_pem(ec.generate_private_key(ec.SECP256R1())), SHARED_KEY_NAME)
        sealed = store.keep_meta(SHARED_KEY_NAME, fresh)
        key = _key_from_pem(box.open(sealed, SHARED_KEY_NAME).encode("ascii"), SHARED_KEY_NAME)
        retired_sealed = store.meta_value(SHARED_RETIRED_KEY_NAME)
        retired = (
            _key_from_pem(
                box.open(retired_sealed, SHARED_RETIRED_KEY_NAME).encode("ascii"),
                SHARED_RETIRED_KEY_NAME,
            )
            if retired_sealed
            else None
        )
        return cls(issuer, region, key, retired=retired, clock=clock)

    @staticmethod
    def rotate_shared(store: Any, box: Any) -> None:
        """:meth:`rotate` for a cluster's key in the shared database."""
        current = store.meta_value(SHARED_KEY_NAME)
        fresh = box.seal(_pem(ec.generate_private_key(ec.SECP256R1())), SHARED_KEY_NAME)
        changes: dict[str, str] = {SHARED_KEY_NAME: fresh}
        if current:
            plain = box.open(current, SHARED_KEY_NAME)
            changes[SHARED_RETIRED_KEY_NAME] = box.seal(plain, SHARED_RETIRED_KEY_NAME)
        store.set_meta(changes)

    @staticmethod
    def rotate(home: Path) -> None:
        """Make a new current key and keep the old one published as retired."""
        directory = Path(home) / KEY_DIR
        mkdirs_owner_only(directory)
        current = _load_key(directory / KEY_FILE)
        if current is not None:
            write_text_owner_only(directory / RETIRED_KEY_FILE, _pem(current))
        write_text_owner_only(directory / KEY_FILE, _pem(ec.generate_private_key(ec.SECP256R1())))

    # -- publishing -----------------------------------------------------------------
    def key_set(self) -> dict[str, Any]:
        keys = [_jwk(self._key.public_key())]
        if self._retired is not None:
            keys.append(_jwk(self._retired.public_key()))
        return {"keys": keys}

    @property
    def key_set_url(self) -> str:
        return self.issuer + KEY_SET_PATH

    # -- minting --------------------------------------------------------------------
    def _sign(self, typ: str, claims: Mapping[str, Any]) -> str:
        header = {"alg": ACCESS_TOKEN_ALG, "typ": typ, "kid": self.kid}
        signing_input = (
            b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
            + "."
            + b64url(json.dumps(dict(claims), separators=(",", ":")).encode("utf-8"))
        )
        der = self._key.sign(signing_input.encode("ascii"), ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        raw = r.to_bytes(_P256_COORD_BYTES, "big") + s.to_bytes(_P256_COORD_BYTES, "big")
        return signing_input + "." + b64url(raw)

    def _times(self) -> dict[str, int]:
        now = int(math.floor(self.clock()))
        return {"iat": now, "nbf": now, "exp": now + TOKEN_LIFETIME_SECONDS}

    def mint_host_token(
        self, *, endpoint_id: str, subject: str, instance_id: str
    ) -> tuple[str, HostClaims]:
        if not ENDPOINT_ID_RE.match(endpoint_id):
            raise ValueError("a host token names a valid endpoint")
        times = self._times()
        jti = str(uuid.uuid4())
        claims = {
            "iss": self.issuer,
            "aud": HOST_TOKEN_AUDIENCE,
            "sub": subject,
            "kind": RELAY_CREW_KIND,
            "host": "crew",
            "ep": endpoint_id,
            "rgn": self.region,
            "inst": instance_id,
            "jti": jti,
            **times,
        }
        token = self._sign(HOST_TOKEN_TYPE, claims)
        return token, HostClaims(endpoint_id, subject, instance_id, times["iat"], times["exp"], jti)

    def mint_access_token(
        self,
        *,
        user: str,
        endpoint_id: str,
        embed_origin: str = "",
        embed_components: tuple[str, ...] = (),
    ) -> tuple[str, float]:
        """An access token naming ``user`` for one Crew; with its expiry.

        For an embedded viewer session it also carries ``embed_origin`` and
        ``embed_components`` (comma-joined, landing component first), the claims
        a Crew reads as an embed grant once the token verifies.
        """
        times = self._times()
        embed: dict[str, str] = {}
        if embed_origin and embed_components:
            embed = {
                EMBED_ORIGIN_CLAIM: embed_origin,
                EMBED_COMPONENTS_CLAIM: ",".join(embed_components),
            }
        claims = {
            "iss": self.issuer,
            "aud": ACCESS_TOKEN_AUDIENCE,
            "sub": user,
            "kind": RELAY_CREW_KIND,
            "ep": endpoint_id,
            "rgn": self.region,
            "jti": str(uuid.uuid4()),
            **times,
            **embed,
        }
        return self._sign(ACCESS_TOKEN_TYPE, claims), float(times["exp"])

    # -- checking -------------------------------------------------------------------
    def _verified_claims(self, token: str, typ: str, audience: str) -> dict[str, Any]:
        if not isinstance(token, str) or len(token) > MAX_TOKEN_CHARS or not token.isascii():
            raise TokenRefused("malformed")
        parts = token.split(".")
        if len(parts) != 3:
            raise TokenRefused("malformed")
        try:
            header = json.loads(_b64url_decode(parts[0]))
            claims = json.loads(_b64url_decode(parts[1]))
        except (ValueError, RecursionError):
            raise TokenRefused("malformed") from None
        if not isinstance(header, dict) or not isinstance(claims, dict):
            raise TokenRefused("malformed")
        if header.get("alg") != ACCESS_TOKEN_ALG or header.get("typ") != typ:
            raise TokenRefused("type")
        keys = {self.kid: self._key.public_key()}
        if self._retired is not None:
            retired = self._retired.public_key()
            keys[_kid(retired)] = retired
        public = keys.get(str(header.get("kid")))
        if public is None:
            raise TokenRefused("unknown_key")
        signature = _b64url_decode(parts[2])
        if len(signature) != 2 * _P256_COORD_BYTES:
            raise TokenRefused("signature")
        der = encode_dss_signature(
            int.from_bytes(signature[:_P256_COORD_BYTES], "big"),
            int.from_bytes(signature[_P256_COORD_BYTES:], "big"),
        )
        try:
            public.verify(der, f"{parts[0]}.{parts[1]}".encode("ascii"), ec.ECDSA(hashes.SHA256()))
        except InvalidSignature:
            raise TokenRefused("signature") from None
        if claims.get("iss") != self.issuer or claims.get("aud") != audience:
            raise TokenRefused("audience")
        if claims.get("rgn") != self.region:
            raise TokenRefused("region")
        now = self.clock()
        exp, nbf, iat = claims.get("exp"), claims.get("nbf"), claims.get("iat")
        if not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) for v in (exp, nbf, iat)
        ):
            raise TokenRefused("times")
        assert isinstance(exp, (int, float)) and isinstance(nbf, (int, float))
        assert isinstance(iat, (int, float))
        if exp - iat > TOKEN_LIFETIME_SECONDS:
            raise TokenRefused("lifetime")
        if now > exp + CLOCK_SKEW_SECONDS:
            raise TokenRefused("expired")
        if now + CLOCK_SKEW_SECONDS < nbf:
            raise TokenRefused("not_yet_valid")
        endpoint = claims.get("ep")
        if not isinstance(endpoint, str) or not ENDPOINT_ID_RE.match(endpoint):
            raise TokenRefused("endpoint")
        if claims.get("kind") != RELAY_CREW_KIND:
            raise TokenRefused("kind")
        if not isinstance(claims.get("sub"), str) or not claims["sub"]:
            raise TokenRefused("subject")
        return claims

    def verify_host_token(self, token: str) -> HostClaims:
        claims = self._verified_claims(token, HOST_TOKEN_TYPE, HOST_TOKEN_AUDIENCE)
        instance = claims.get("inst")
        jti = claims.get("jti")
        if not isinstance(instance, str) or not instance or not isinstance(jti, str):
            raise TokenRefused("instance")
        return HostClaims(
            endpoint_id=claims["ep"],
            subject=claims["sub"],
            instance_id=instance,
            issued_at=float(claims["iat"]),
            expires_at=float(claims["exp"]),
            jti=jti,
        )

    def verify_access_token(self, token: str) -> AccessClaims:
        claims = self._verified_claims(token, ACCESS_TOKEN_TYPE, ACCESS_TOKEN_AUDIENCE)
        return AccessClaims(
            user=claims["sub"],
            endpoint_id=claims["ep"],
            expires_at=float(claims["exp"]),
        )
