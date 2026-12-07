"""Records for who a team Crew is shared with: a member, or a provider's group.

* ``shares``: one row per Crew and grantee. A member share names the member id;
  a group share names ``<provider>:<group>`` (``config.group_key``), the group as
  one identity provider sends it. A pending share names an email nobody signs in
  with yet and grants nothing until a verified sign-in claims it.

Mixed into :class:`~kiro_crew.private_crews.store.Store`; every method runs under
the store's lock like the rest of it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Optional

from kiro_crew.private_crews import ids

if TYPE_CHECKING:
    import sqlite3

    from kiro_crew.private_crews.store import Share, _Transaction


class ShareRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _tx(self) -> _Transaction: ...

        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]: ...

    def add_share(self, crew_id: str, grantee_type: str, grantee: str, granted_by: str) -> Share:
        from kiro_crew.private_crews.store import (
            GRANTEE_EMAIL,
            GRANTEE_GROUP,
            GRANTEE_MEMBER,
            KIND_TEAM,
            StoreError,
            _share,
        )

        if grantee_type not in (GRANTEE_MEMBER, GRANTEE_GROUP, GRANTEE_EMAIL):
            raise StoreError("invalid_grantee", "a share names a member, a group or an email")
        if grantee_type == GRANTEE_EMAIL:
            grantee = grantee.strip().lower()
        with self._tx() as db:
            crew = db.execute("SELECT kind FROM crews WHERE id = ?", (crew_id,)).fetchone()
            if crew is None:
                raise StoreError("not_found", "no such Crew")
            if crew["kind"] != KIND_TEAM:
                raise StoreError("personal_crew", "a personal Crew is never shared")
            existing = db.execute(
                "SELECT * FROM shares WHERE crew_id = ? AND grantee_type = ? AND grantee = ?",
                (crew_id, grantee_type, grantee),
            ).fetchone()
            if existing is not None:
                return _share(existing)
            share_id = ids.new_share_id()
            db.execute(
                "INSERT INTO shares (id, crew_id, grantee_type, grantee, granted_by, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (share_id, crew_id, grantee_type, grantee, granted_by, self.clock()),
            )
            row = db.execute("SELECT * FROM shares WHERE id = ?", (share_id,)).fetchone()
        return _share(row)

    def claim_email_shares(self, member_id: str, email: str) -> list[str]:
        """Turn the pending shares to ``email`` into shares to ``member_id``.

        The caller passes an email the identity provider verified for this
        sign-in, never one a person typed. Answers the ids of the Crews claimed;
        a pending share to the Crew's own owner is dropped.
        """
        from kiro_crew.private_crews.store import GRANTEE_EMAIL, GRANTEE_MEMBER

        address = email.strip().lower()
        if not address:
            return []
        claimed: list[str] = []
        with self._tx() as db:
            rows = db.execute(
                "SELECT s.*, c.owner_id FROM shares s JOIN crews c ON c.id = s.crew_id"
                " WHERE s.grantee_type = ? AND s.grantee = ?",
                (GRANTEE_EMAIL, address),
            ).fetchall()
            for row in rows:
                if row["owner_id"] != member_id:
                    db.execute(
                        "INSERT OR IGNORE INTO shares"
                        " (id, crew_id, grantee_type, grantee, granted_by, created_at)"
                        " VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            ids.new_share_id(),
                            row["crew_id"],
                            GRANTEE_MEMBER,
                            member_id,
                            row["granted_by"],
                            row["created_at"],
                        ),
                    )
                    claimed.append(row["crew_id"])
                db.execute("DELETE FROM shares WHERE id = ?", (row["id"],))
        return claimed

    def shares(self, crew_id: str) -> list[Share]:
        from kiro_crew.private_crews.store import _share

        rows = self._all("SELECT * FROM shares WHERE crew_id = ? ORDER BY created_at", (crew_id,))
        return [_share(r) for r in rows]

    def remove_share(self, crew_id: str, share_id: str) -> Optional[Share]:
        from kiro_crew.private_crews.store import _share

        with self._tx() as db:
            row = db.execute(
                "SELECT * FROM shares WHERE id = ? AND crew_id = ?", (share_id, crew_id)
            ).fetchone()
            if row is None:
                return None
            db.execute("DELETE FROM shares WHERE id = ?", (share_id,))
        return _share(row)
