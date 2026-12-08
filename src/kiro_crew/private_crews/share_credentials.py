"""Sharing a Crew that holds its owner's own credentials: what teammates could reach, and the yes.

Every Crew on this server can be shared. Once it is, every teammate's chat starts
agent processes in that Crew, under its home and environment, so whatever the
owner signed it in with is within their agents' reach: read outright (a harness's
login file, an SSH key, the owner's Kiro API key in the environment), or spent (a
Kiro sign-in, a connector's token). This module is the server's half of the
**share-time confirmation**:

* :func:`credentials_of` lists what the Crew holds, as labels and never values:
  ``owner_kiro_key`` when the Crew runs on its owner and the owner stored a Kiro
  API key (the server delivers it, so it knows), plus what the Crew last reported
  through the lease service (``ReportCrewCredentials``, the labels of
  ``kiro_crew.hosted_credentials``). A Crew that never reported (never started)
  lists only what the server knows.
* :func:`share_refusal` refuses a share to a Crew holding any of them unless the
  request carries ``confirm_personal_credentials: true``, answering 409
  :data:`CODE_UNCONFIRMED` with the list, so the portal can show it and ask.

It is one rule in one module so the decision can change without touching the
share routes: the routes call :func:`share_refusal` and nothing else.
"""

from __future__ import annotations

from typing import Any, Optional

from kiro_crew.hosted_credentials import HARNESS_LOGIN_PREFIX, MAX_LABELS, is_label
from kiro_crew.private_crews.config import RUN_AS_OWNER
from kiro_crew.private_crews.store import Crew, Store
from kiro_crew.private_crews.store_credentials import KIRO_API_KEY_KIND

#: The owner's stored Kiro API key, delivered to a Crew that runs on its owner.
LABEL_OWNER_KIRO_KEY = "owner_kiro_key"
#: The body field that says the person sharing read the list and agrees.
CONFIRM_FIELD = "confirm_personal_credentials"
CODE_UNCONFIRMED = "personal_credentials_unconfirmed"


def clean_report(raw: object) -> Optional[tuple[str, ...]]:
    """The labels a Crew reported, sorted and deduplicated; ``None`` when malformed."""
    if not isinstance(raw, list) or len(raw) > MAX_LABELS:
        return None
    if not all(is_label(label) for label in raw):
        return None
    return tuple(sorted(set(raw)))


def _entry(label: str) -> dict[str, str]:
    if label.startswith(HARNESS_LOGIN_PREFIX):
        return {
            "id": HARNESS_LOGIN_PREFIX.rstrip(":"),
            "harness": label[len(HARNESS_LOGIN_PREFIX) :],
        }
    return {"id": label}


def credentials_of(store: Store, crew: Crew) -> list[dict[str, str]]:
    """What a teammate's agent could reach in ``crew`` once it is shared. Blocking."""
    labels: list[str] = []
    if (
        crew.run_as == RUN_AS_OWNER
        and store.member_credential(crew.owner_id, KIRO_API_KEY_KIND) is not None
    ):
        labels.append(LABEL_OWNER_KIRO_KEY)
    labels.extend(label for label in crew.credentials if is_label(label))
    return [_entry(label) for label in labels]


def credentials_view(store: Store, crew: Crew) -> dict[str, Any]:
    """The answer of ``GET /api/v1/crews/{id}/credentials``. Blocking."""
    return {
        "credentials": credentials_of(store, crew),
        "reported_at": crew.credentials_at or None,
    }


def share_refusal(store: Store, crew: Crew, confirmed: bool) -> Optional[dict[str, Any]]:
    """Why a share to ``crew`` needs confirming first (its credentials), or ``None``. Blocking."""
    if confirmed:
        return None
    held = credentials_of(store, crew)
    return {"credentials": held} if held else None


__all__ = [
    "CODE_UNCONFIRMED",
    "CONFIRM_FIELD",
    "LABEL_OWNER_KIRO_KEY",
    "clean_report",
    "credentials_of",
    "credentials_view",
    "share_refusal",
]
