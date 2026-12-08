"""Which agent harnesses a host signs in by delivering their credentials.

Reads :data:`~kiro_crew.agent_sdk.host_auth.AGENT_AUTH_DECLARATIONS`, where each
harness declares the environment variables a host may deliver to sign it in
(``AgentAuthDeclaration.server_credential_env``). A host that hands credentials to
a Crew it runs for people elsewhere (a Private Shared Crews service account) asks
here rather than keeping a list of its own, so a harness that starts reading a
delivered key is offered everywhere by its own declaration alone.
"""

from __future__ import annotations

from typing import Dict, Iterable, Tuple

from kiro_crew.agent_sdk.host_auth import AGENT_AUTH_DECLARATIONS


def server_credential_env_names() -> Tuple[str, ...]:
    """Every variable some harness declares a host may deliver to sign it in, in
    table order, each once."""
    seen: Dict[str, None] = {}
    for declaration in AGENT_AUTH_DECLARATIONS:
        for name in declaration.server_credential_env:
            seen.setdefault(name, None)
    return tuple(seen)


def backends_signed_in_by(env_names: Iterable[str]) -> Tuple[str, ...]:
    """The harnesses (runtime ids), in table order, a host delivering *env_names* signs in."""
    names = frozenset(env_names)
    return tuple(
        d.backend
        for d in AGENT_AUTH_DECLARATIONS
        if any(name in names for name in d.server_credential_env)
    )


def credentials_by_env() -> Tuple[Tuple[str, Tuple[str, ...]], ...]:
    """Each deliverable variable with the harnesses (runtime ids) it signs in."""
    return tuple((name, backends_signed_in_by((name,))) for name in server_credential_env_names())


__all__ = ["backends_signed_in_by", "credentials_by_env", "server_credential_env_names"]
