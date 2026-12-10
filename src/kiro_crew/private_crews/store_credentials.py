"""Records for whose identity a Crew runs on: the Crew's choice and members' own keys.

* ``crews.run_as`` (a column of the core ``crews`` table): ``owner`` or
  ``service:<id>`` (:mod:`~kiro_crew.private_crews.run_as`).
* ``member_credentials``: a credential a member stored for their own Crews, one
  per ``kind`` (``kiro_api_key``), sealed by
  :class:`~kiro_crew.private_crews.secret_box.SecretBox` under a context that
  names the member, with a hint of its last characters. The plain value never
  reaches this table, a log or an answer.

Mixed into :class:`~kiro_crew.private_crews.store.Store`; every method runs under
the store's lock like the rest of it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Optional

if TYPE_CHECKING:
    import sqlite3

    from kiro_crew.private_crews.store import _Transaction

CREDENTIALS_SCHEMA = """
CREATE TABLE IF NOT EXISTS member_credentials (
    member_id TEXT NOT NULL REFERENCES members (id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    sealed TEXT NOT NULL,
    hint TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    PRIMARY KEY (member_id, kind)
);
"""
KIRO_API_KEY_KIND = "kiro_api_key"


@dataclass(frozen=True)
class MemberCredential:
    """A stored credential's public facts and its sealed text; never its value."""

    member_id: str
    kind: str
    sealed: str
    hint: str
    updated_at: float

    def __repr__(self) -> str:
        return f"<MemberCredential {self.kind} of {self.member_id}>"

    def to_public(self) -> dict[str, Any]:
        return {"set": True, "hint": self.hint or None, "updated_at": self.updated_at}


class CredentialRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _tx(self) -> _Transaction: ...

        def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Optional[sqlite3.Row]: ...

        def _run(self, sql: str, args: tuple[Any, ...] = ()) -> int: ...

    def member_credential(self, member_id: str, kind: str) -> Optional[MemberCredential]:
        row = self._one(
            "SELECT * FROM member_credentials WHERE member_id = ? AND kind = ?", (member_id, kind)
        )
        if row is None:
            return None
        return MemberCredential(
            row["member_id"], row["kind"], row["sealed"], row["hint"], row["updated_at"]
        )

    def set_member_credential(
        self, member_id: str, kind: str, sealed: str, hint: str
    ) -> MemberCredential:
        now = self.clock()
        self._run(
            "INSERT INTO member_credentials (member_id, kind, sealed, hint, updated_at)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT (member_id, kind) DO UPDATE SET"
            " sealed = excluded.sealed, hint = excluded.hint, updated_at = excluded.updated_at",
            (member_id, kind, sealed, hint, now),
        )
        return MemberCredential(member_id, kind, sealed, hint, now)

    def delete_member_credential(self, member_id: str, kind: str) -> bool:
        return (
            self._run(
                "DELETE FROM member_credentials WHERE member_id = ? AND kind = ?",
                (member_id, kind),
            )
            > 0
        )
