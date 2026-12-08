"""The sign-ins a harness declares that finish from a browser on ANOTHER machine.

A Crew hosted for people elsewhere (a Private Shared Crews sandbox reached through
the relay) is never on the machine of the person who signs it in, so a sign-in
that needs a browser on the Crew's own machine, or a loopback callback, cannot
finish there. These name the sign-ins that can; ``kiro_crew.hosted_sign_in``
decides which of them a given hosted Crew offers. Each harness names its own in
``host_auth.AgentAuthDeclaration`` (``remote_sign_in``, ``server_credential_env``,
``limited_token``), checked here when the declaration is built.

Kept apart from ``host_auth`` only for size; ``host_auth`` re-exports every name.
Like it, this module imports no ``re`` (see the import gate there).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import FrozenSet, Optional, Tuple

#: Kiro Crew's own Kiro sign-in card, on its device-code transport: the person
#: opens the verification page on their own device and approves the code.
REMOTE_SIGN_IN_KIRO_DEVICE = "kiro_device"
#: A credential the harness reads from its environment, delivered to the Crew by
#: whoever hosts it (a Private Shared Crews ``run_as``), so nobody signs in inside
#: the Crew at all. Which variables count is the harness's own
#: ``AgentAuthDeclaration.server_credential_env``.
REMOTE_SIGN_IN_SERVER_KEY = "server_key"
#: A provider key typed into the harness's own card in Settings > Agent Harness,
#: kept in the Crew's secret vault and handed to the harness at spawn.
REMOTE_SIGN_IN_HARNESS_KEY = "harness_key"
#: The harness's own command-line sign-in, run in the dashboard's Terminal, whose
#: flow ends without a browser on the Crew's machine: a device code, a code pasted
#: back into the terminal, or a key typed at its prompt.
REMOTE_SIGN_IN_TERMINAL = "terminal"
#: A long-lived token of the Crew owner's own account that the harness's vendor
#: limits to running the model: the harness's own command mints it after the owner
#: approves it in their browser and pastes back the code the page shows, or the
#: owner pastes one they minted on their own machine. The Crew keeps it in its
#: vault and hands it to the harness at spawn. What the harness reads is its
#: :class:`LimitedTokenSignIn`.
REMOTE_SIGN_IN_LIMITED_TOKEN = "limited_token"

#: The model credentials a host can deliver, by the variable each harness reads.
KIRO_API_KEY_ENV = "KIRO_API_KEY"
ANTHROPIC_API_KEY_ENV = "ANTHROPIC_API_KEY"

REMOTE_SIGN_IN_METHODS: FrozenSet[str] = frozenset(
    {
        REMOTE_SIGN_IN_KIRO_DEVICE,
        REMOTE_SIGN_IN_SERVER_KEY,
        REMOTE_SIGN_IN_HARNESS_KEY,
        REMOTE_SIGN_IN_TERMINAL,
        REMOTE_SIGN_IN_LIMITED_TOKEN,
    }
)


def _is_env_name(name: str) -> bool:
    """A portable environment variable name, checked without ``re`` (see the import gate)."""
    return (
        0 < len(name) <= 128
        and name.isascii()
        and not name[0].isdigit()
        and all(c.isalnum() or c == "_" for c in name)
    )


@dataclass(frozen=True)
class LimitedTokenSignIn:
    """How a harness takes a :data:`REMOTE_SIGN_IN_LIMITED_TOKEN` sign-in.

    Every field is copied from the harness's own documentation and checked
    against the installed command, never guessed: a wrong variable is a sign-in
    that silently does nothing, and a wrong prefix refuses every real token.
    """

    #: The variable the harness reads the token from when it is spawned.
    env: str
    #: The harness's own command that mints a token: it prints an authorization
    #: address, reads the code the page shows, then prints the token and stores it
    #: nowhere. Run by ``kiro_crew.hosted_limited_token_flow``.
    command: Tuple[str, ...]
    #: How every token the command mints begins, so a pasted token can be told
    #: from another credential (a full API key) and found in the command's output.
    token_prefix: str
    #: The variables that outrank :attr:`env` in the harness's own precedence; the
    #: Crew never sets them for this sign-in, and the spec says what each would
    #: override when an operator does.
    outranked_by: Tuple[str, ...] = ()

    @property
    def vault_name(self) -> str:
        """The Crew vault entry the token is kept under, apart from any name an
        operator's own ``agent.env`` reference could use."""
        return f"HARNESS_SIGN_IN_{self.env}"


def check_remote_sign_in(
    backend: str,
    remote_sign_in: Tuple[str, ...],
    server_credential_env: Tuple[str, ...],
    limited_token: Optional[LimitedTokenSignIn],
) -> None:
    """Refuse a declaration's remote sign-ins the host cannot honour (raises ``ValueError``)."""
    unknown_methods = tuple(m for m in remote_sign_in if m not in REMOTE_SIGN_IN_METHODS)
    if unknown_methods:
        raise ValueError(
            f"{backend!r} declares unknown remote sign-in method(s) "
            f"{unknown_methods!r}; known: {sorted(REMOTE_SIGN_IN_METHODS)}"
        )
    delivers = REMOTE_SIGN_IN_SERVER_KEY in remote_sign_in
    if delivers != bool(server_credential_env):
        # Either half alone is a lie: a server_key sign-in with no variable can
        # never be offered, and a variable with no server_key sign-in would be
        # delivered to a Crew that still shows the harness as unavailable.
        raise ValueError(
            f"{backend!r} must declare server_credential_env exactly when its "
            f"remote sign-ins include {REMOTE_SIGN_IN_SERVER_KEY!r}"
        )
    bad_env = tuple(name for name in server_credential_env if not _is_env_name(name))
    if bad_env:
        raise ValueError(f"{backend!r} declares invalid server credential variable(s) {bad_env!r}")
    if (REMOTE_SIGN_IN_LIMITED_TOKEN in remote_sign_in) != (limited_token is not None):
        raise ValueError(
            f"{backend!r} must declare limited_token exactly when its remote sign-ins "
            f"include {REMOTE_SIGN_IN_LIMITED_TOKEN!r}"
        )
    if limited_token is not None:
        names = (limited_token.env, *limited_token.outranked_by)
        if not all(_is_env_name(name) for name in names):
            raise ValueError(f"{backend!r} declares an invalid limited-token variable")
        if not limited_token.command or not limited_token.token_prefix.strip():
            raise ValueError(f"{backend!r} declares a limited token with no command or prefix")


__all__ = [
    "ANTHROPIC_API_KEY_ENV",
    "KIRO_API_KEY_ENV",
    "LimitedTokenSignIn",
    "REMOTE_SIGN_IN_HARNESS_KEY",
    "REMOTE_SIGN_IN_KIRO_DEVICE",
    "REMOTE_SIGN_IN_LIMITED_TOKEN",
    "REMOTE_SIGN_IN_METHODS",
    "REMOTE_SIGN_IN_SERVER_KEY",
    "REMOTE_SIGN_IN_TERMINAL",
    "check_remote_sign_in",
]
