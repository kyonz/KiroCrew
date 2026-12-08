"""A hosted Crew owner's limited sign-in of an agent harness: kept, delivered, refused.

A harness that declares a ``limited_token`` sign-in
(``agent_sdk.host_auth_sign_in.LimitedTokenSignIn``; today Claude Code, whose
``claude setup-token`` mints a one-year token limited to inference) can be signed
in on a hosted Crew by its owner with such a token, which teammates' agents on a
shared Crew can use but which its vendor limits to running the model. This module
owns the token once it exists:

* **Kept** in the Crew's vault under the declaration's ``vault_name``
  (:func:`store`, :func:`forget`, :func:`is_stored`). Never logged, never read
  back over HTTP. Minting it is ``hosted_limited_token_flow``; the routes are
  ``dashboard.handlers.harness_limited_login``.
* **Delivered** at spawn (:func:`apply_spawn_env`), in the variable the harness
  reads, by the harness's own ``apply_spawn_env``.

Which Crew offers the method is ``hosted_sign_in.offered_methods``: any hosted
Crew that does not run on a service account.
"""

from __future__ import annotations

from typing import MutableMapping, Optional

from kiro_crew.agent_sdk.host_auth import (
    REMOTE_SIGN_IN_LIMITED_TOKEN,
    LimitedTokenSignIn,
    declaration_for,
)
from kiro_crew.hosted_sign_in import Hosting, hosting, offered_methods

#: The longest token accepted, pasted or captured. A real one is about 110 characters.
MAX_TOKEN_CHARS = 1024


def limited_sign_in(backend: str) -> Optional[LimitedTokenSignIn]:
    """*backend*'s limited-token declaration, or ``None`` when it declares none."""
    return declaration_for(backend).limited_token


def offered(backend: str, host: Optional[Hosting]) -> Optional[LimitedTokenSignIn]:
    """The declaration when *host* offers *backend*'s limited sign-in, else ``None``."""
    sign_in = limited_sign_in(backend)
    if host is None or sign_in is None:
        return None
    # The method's offer does not depend on the Terminal; pass the stricter answer.
    if REMOTE_SIGN_IN_LIMITED_TOKEN not in offered_methods(backend, host, terminal_on=False):
        return None
    return sign_in


def well_formed(sign_in: LimitedTokenSignIn, token: str) -> bool:
    """Whether *token* reads as one the harness's command mints (its prefix, no space)."""
    return (
        token.startswith(sign_in.token_prefix)
        and len(token) <= MAX_TOKEN_CHARS
        and token.isascii()
        and token.isprintable()
        and not any(c.isspace() for c in token)
    )


def _vault():  # type: ignore[no-untyped-def]
    from kiro_crew.config.loader import config_dir
    from kiro_crew.secrets import SecretVault

    return SecretVault(config_dir())


def is_stored(sign_in: LimitedTokenSignIn) -> bool:
    """Whether the vault holds the token. Reads names only. Blocking."""
    return sign_in.vault_name in _vault().list_names()


def store(sign_in: LimitedTokenSignIn, token: str) -> None:
    """Keep *token* in the vault, replacing any earlier one. Blocking."""
    _vault().set_sync(sign_in.vault_name, token)


def forget(sign_in: LimitedTokenSignIn) -> None:
    """Remove the token from the vault; nothing to remove is not an error. Blocking."""
    _vault().delete_sync(sign_in.vault_name)


def _stored_token(sign_in: LimitedTokenSignIn) -> str:
    vault = _vault()
    if sign_in.vault_name not in vault.list_names():
        return ""
    value = vault.get(sign_in.vault_name)
    return value.reveal() if value is not None else ""


def apply_spawn_env(backend: str, env: MutableMapping[str, str]) -> None:
    """Hand *backend* its owner's limited token in the variable it reads, when this
    hosted Crew offers the sign-in and the owner made one. Blocking (vault read).

    The stored token replaces an inherited value of the same variable: on a hosted
    Crew the owner's own sign-in is the one they chose here.
    """
    sign_in = offered(backend, hosting())
    if sign_in is None:
        return
    token = _stored_token(sign_in)
    if token:
        env[sign_in.env] = token


__all__ = [
    "MAX_TOKEN_CHARS",
    "apply_spawn_env",
    "forget",
    "is_stored",
    "limited_sign_in",
    "offered",
    "store",
    "well_formed",
]
