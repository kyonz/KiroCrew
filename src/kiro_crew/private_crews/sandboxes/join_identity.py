"""What ``kirocrew private-crews join`` does about the Kiro identity the Crew runs on.

The server decides it per Crew (:mod:`~kiro_crew.private_crews.run_as`) and the
launch carries it in two parts: ``KIROCREW_PRIVATE_CREWS_RUN_AS`` (public,
``owner:<member id>`` or ``service:<id>``) and, in the secret half, the
environment that signs in (``KIRO_API_KEY``: the owner's stored key or the
service account's; a service account may also carry another harness's key, such
as ``ANTHROPIC_API_KEY`` for Claude Code, which that harness reads from the
environment itself and needs nothing here). Two Crew rules turn that into the
Kiro identity the agent uses:

* The default engine (KAS) signs in with ``KIRO_API_KEY`` only when
  ``agent.kas_api_key_sign_in`` is on, so :func:`apply_api_key_flag` turns it on
  whenever the launch carries a key. It never turns it off: without a key the
  flag is inert, and an owner may have set it for a key of their own.
* A Kiro Crew sign-in stored in the Crew's vault wins over the key. A Crew on a
  service account must never keep running on a person's earlier interactive
  sign-in, so :func:`settle_sign_in` removes the stored sign-in on every start
  on a service account, and on any start whose run-as differs from the last
  one (a team Crew moved from one owner's key to a service account, or back).
  A start on the same owner keeps the sign-in the owner made inside the Crew.

The last run-as is kept in :data:`RUN_AS_FILE` in the data home; it is not a
secret. kiro-cli's own login, which only a Crew whose ``agent.acp_backend``
selects kiro-cli uses, is kiro-cli's and outside this: such a Crew reads
``KIRO_API_KEY`` directly.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Callable, Mapping

from kiro_crew.private_crews.config import RUN_AS_SERVICE_PREFIX
from kiro_crew.private_crews.sandboxes.base import ENV_RUN_AS

ENV_KIRO_API_KEY = "KIRO_API_KEY"
RUN_AS_FILE = "private-crews-run-as"
_MAX_MARKER_CHARS = 200


def apply_api_key_flag(current: dict[str, Any], environ: Mapping[str, str]) -> None:
    """Turn on ``agent.kas_api_key_sign_in`` in ``current`` when the launch carries a key."""
    if not environ.get(ENV_KIRO_API_KEY, "").strip():
        return
    agent = current.get("agent")
    if not isinstance(agent, dict):
        agent = current["agent"] = {}
    agent["kas_api_key_sign_in"] = True


def last_run_as(home: Path) -> str:
    try:
        text = (home / RUN_AS_FILE).read_text(encoding="utf-8")
    except OSError:
        return ""
    return text.strip()[:_MAX_MARKER_CHARS]


def sign_out_stored() -> bool:
    """Remove the Kiro Crew sign-in stored in the data home's vault; whether one was there."""
    from kiro_crew.auth.bridge import default_token_store
    from kiro_crew.auth.service import KasLoginService

    store = default_token_store()
    token = store.resolve()
    if token is None:
        return False
    asyncio.run(KasLoginService(store).logout(token.identity))
    return True


def settle_sign_in(
    home: Path, environ: Mapping[str, str], *, sign_out: Callable[[], bool] = sign_out_stored
) -> bool:
    """Drop a stored sign-in the launch's run-as must not inherit; whether one was dropped.

    ``join`` refuses a launch whose :data:`~.base.ENV_RUN_AS` names neither the
    owner nor a service account before this runs. A sign-out that fails raises, so
    the Crew does not start on the wrong account.
    """
    run_as = environ.get(ENV_RUN_AS, "").strip()[:_MAX_MARKER_CHARS]
    previous = last_run_as(home)
    dropped = False
    if run_as.startswith(RUN_AS_SERVICE_PREFIX) or (previous and previous != run_as):
        dropped = sign_out()
    (home / RUN_AS_FILE).write_text(run_as + "\n", encoding="utf-8")
    return dropped
