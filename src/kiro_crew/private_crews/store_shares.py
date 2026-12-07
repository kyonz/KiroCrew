"""Records for who a team Crew is shared with: a member, or a provider's group.

* ``shares``: one row per Crew and grantee. A member share names the member id;
  a group share names ``<provider>:<group>`` (``config.group_key``), the group as
  one identity provider sends it.

Mixed into :class:`~kiro_crew.private_crews.store.Store`; every method runs under
the store's lock like the rest of it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Optional

from kiro_crew.private_crews import ids

if TYPE_CHECKING:
    import sqlite3

    from kiro_crew.private_crews.store import Share, _Transaction

#: A group share names its group as ``<provider>:<group>``, because two identity
#: providers can each send a group with the same name and only one of them is the
#: group the sharer meant. A share made before groups carried their provider is
#: copied once for each provider whose members hold that group, which keeps every
#: grant it made visible as its own share an admin can remove; a share whose group
#: no member holds matches no one until it is shared again with its provider.
#: A copy takes a fresh ``s-`` id: 16 hex digits with 0, 1, 8 and 9 mapped into
#: the base32 letters so it matches ``ids.SHARE_ID_RE``.
GROUP_SHARE_SCHEMA = """
INSERT OR IGNORE INTO shares (id, crew_id, grantee_type, grantee, granted_by, created_at)
SELECT 's-' || replace(replace(replace(replace(lower(hex(randomblob(8))),
           '0', 'q'), '1', 'r'), '8', 's'), '9', 't'),
       s.crew_id, 'group', h.provider || ':' || s.grantee, s.granted_by, s.created_at
FROM shares s
JOIN (SELECT DISTINCT m.provider AS provider, g.value AS grp
      FROM members m, json_each(m.groups_json) g) h ON h.grp = s.grantee
WHERE s.grantee_type = 'group';
DELETE FROM shares WHERE grantee_type = 'group' AND grantee IN (
    SELECT DISTINCT g.value FROM members m, json_each(m.groups_json) g
) AND grantee NOT IN (
    SELECT DISTINCT m.provider || ':' || g.value FROM members m, json_each(m.groups_json) g
);
"""


class ShareRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _tx(self) -> _Transaction: ...

        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]: ...

    def add_share(self, crew_id: str, grantee_type: str, grantee: str, granted_by: str) -> Share:
        from kiro_crew.private_crews.store import (
            GRANTEE_GROUP,
            GRANTEE_MEMBER,
            KIND_TEAM,
            StoreError,
            _share,
        )

        if grantee_type not in (GRANTEE_MEMBER, GRANTEE_GROUP):
            raise StoreError("invalid_grantee", "a share names a member or a group")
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
