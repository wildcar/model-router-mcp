"""Invitations: how a project that does not exist yet asks to (ADR-0011, §7a).

A mixin of `Database`, like `storage/projects.py`, and for the same reason.
Rows in, rows out: what an invitation may do in which state is in
`router_mcp/projects/invites.py`.
"""

from __future__ import annotations

from router_mcp.domain.perimeter import FOREIGN, INTERNAL
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

# open       issued, the application is being filled in
# submitted  sent for a decision
# approved   the project exists, the token has not been collected
# claimed    the token was collected; the invitation is spent
# rejected   refused, with a word why in the thread
# revoked    withdrawn by the administrator; the link answers as if it never was
INVITE_STATUSES = ("open", "submitted", "approved", "claimed", "rejected", "revoked")

INVITES_SCHEMA = """
CREATE TABLE IF NOT EXISTS project_invites (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    -- sha256 of the code in the link. The code is shown once, like a token.
    code_hash TEXT NOT NULL UNIQUE,
    prefix TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    -- For the administrator only: who the link went to.
    note TEXT NOT NULL DEFAULT '',
    -- Pairs [provider, model_id] the applicant is shown and may ask for.
    offered_json TEXT NOT NULL DEFAULT '[]',
    application_json TEXT NOT NULL DEFAULT '{}',
    -- What was actually granted at approval, which may differ from what was asked.
    resolution_json TEXT,
    project_id TEXT,
    created_by TEXT,
    created_at DATETIME NOT NULL,
    expires_at DATETIME NOT NULL,
    submitted_at DATETIME,
    resolved_by TEXT,
    resolved_at DATETIME,
    claimed_at DATETIME
);

CREATE TABLE IF NOT EXISTS project_invite_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invite_id INTEGER NOT NULL,
    author TEXT NOT NULL,          -- applicant | admin
    author_name TEXT,              -- the console login behind an admin message
    text TEXT NOT NULL,
    created_at DATETIME NOT NULL,
    FOREIGN KEY(invite_id) REFERENCES project_invites(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_invite_messages_invite ON project_invite_messages(invite_id);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _loads(text: str | None, default: Any) -> Any:
    try:
        value = json.loads(text) if text else default
    except ValueError:
        return default
    return value if isinstance(value, type(default)) else default


@dataclass(slots=True)
class InviteRecord:
    id: int
    prefix: str
    status: str
    created_at: str
    expires_at: str
    note: str = ""
    offered: list[tuple[str, str]] = field(default_factory=list)
    application: dict[str, Any] = field(default_factory=dict)
    resolution: dict[str, Any] | None = None
    project_id: str | None = None
    created_by: str | None = None
    submitted_at: str | None = None
    resolved_by: str | None = None
    resolved_at: str | None = None
    claimed_at: str | None = None

    def expired(self, now: str | None = None) -> bool:
        return self.expires_at < (now or _now())


def _application(stored: dict[str, Any]) -> dict[str, Any]:
    """An application written while there were two perimeters answers a yes or
    a no; it is read as the perimeter that answer meant."""
    if "perimeter_only" not in stored:
        return stored
    out = {k: v for k, v in stored.items() if k != "perimeter_only"}
    out.setdefault("perimeter", INTERNAL if stored["perimeter_only"] else FOREIGN)
    return out


def _invite(row) -> InviteRecord:
    resolution = _loads(row["resolution_json"], {})
    return InviteRecord(
        id=int(row["id"]),
        prefix=row["prefix"],
        status=row["status"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        note=row["note"] or "",
        offered=[
            (str(pair[0]), str(pair[1]))
            for pair in _loads(row["offered_json"], [])
            if isinstance(pair, (list, tuple)) and len(pair) == 2
        ],
        application=_application(_loads(row["application_json"], {})),
        resolution=resolution or None,
        project_id=row["project_id"],
        created_by=row["created_by"],
        submitted_at=row["submitted_at"],
        resolved_by=row["resolved_by"],
        resolved_at=row["resolved_at"],
        claimed_at=row["claimed_at"],
    )


_JSON_COLUMNS = {
    "offered": "offered_json",
    "application": "application_json",
    "resolution": "resolution_json",
}
_PLAIN_COLUMNS = frozenset(
    {
        "code_hash", "prefix", "status", "note", "project_id", "expires_at",
        "submitted_at", "resolved_by", "resolved_at", "claimed_at",
    }
)


class InviteTables:
    """Mixed into `Database`; relies on its connection, lock and fetch helpers."""

    async def create_invite(
        self,
        *,
        code_hash: str,
        prefix: str,
        note: str,
        offered: list[tuple[str, str]],
        application: dict[str, Any],
        expires_at: str,
        created_by: str | None,
    ) -> InviteRecord:
        conn = await self._get_conn()
        async with self._write_lock:
            cur = await conn.execute(
                "INSERT INTO project_invites (code_hash, prefix, status, note, offered_json, "
                " application_json, created_by, created_at, expires_at) "
                "VALUES (?, ?, 'open', ?, ?, ?, ?, ?, ?)",
                (
                    code_hash, prefix, note, json.dumps(offered, ensure_ascii=False),
                    json.dumps(application, ensure_ascii=False), created_by, _now(), expires_at,
                ),
            )
            await conn.commit()
            invite_id = int(cur.lastrowid)
        found = await self.get_invite(invite_id)
        assert found is not None
        return found

    async def get_invite(self, invite_id: int) -> InviteRecord | None:
        row = await self._fetchone("SELECT * FROM project_invites WHERE id = ?", (invite_id,))
        return _invite(row) if row is not None else None

    async def get_project_invite(self, project_id: str) -> InviteRecord | None:
        """The invitation a project came by, when it came by one."""
        row = await self._fetchone(
            "SELECT * FROM project_invites WHERE project_id = ? ORDER BY id LIMIT 1",
            (project_id,),
        )
        return _invite(row) if row is not None else None

    async def find_invite_by_code_hash(self, code_hash: str) -> InviteRecord | None:
        row = await self._fetchone(
            "SELECT * FROM project_invites WHERE code_hash = ?", (code_hash,)
        )
        return _invite(row) if row is not None else None

    async def list_invites(self) -> list[dict[str, Any]]:
        """Every invitation, newest first, with what the list shows beside it:
        how many messages and who spoke last."""
        rows = await self._fetchall(
            """
            SELECT i.*,
                   (SELECT COUNT(*) FROM project_invite_messages m
                     WHERE m.invite_id = i.id) AS messages,
                   (SELECT m.author FROM project_invite_messages m
                     WHERE m.invite_id = i.id ORDER BY m.id DESC LIMIT 1) AS last_author,
                   (SELECT m.created_at FROM project_invite_messages m
                     WHERE m.invite_id = i.id ORDER BY m.id DESC LIMIT 1) AS last_message_at
            FROM project_invites i
            ORDER BY i.id DESC
            """
        )
        return [
            {
                "invite": _invite(r),
                "messages": r["messages"],
                "last_author": r["last_author"],
                "last_message_at": r["last_message_at"],
            }
            for r in rows
        ]

    async def update_invite(
        self,
        invite_id: int,
        fields: dict[str, Any],
        *,
        only_if_status: tuple[str, ...] | None = None,
    ) -> bool:
        """Write the given columns. With `only_if_status` the write happens only
        while the row is in one of those states, and the answer says whether it
        did: that is what makes "collect the token" happen once."""
        assignments: list[str] = []
        values: list[Any] = []
        for name, value in fields.items():
            if name in _JSON_COLUMNS:
                assignments.append(f"{_JSON_COLUMNS[name]} = ?")
                values.append(None if value is None else json.dumps(value, ensure_ascii=False))
            elif name in _PLAIN_COLUMNS:
                assignments.append(f"{name} = ?")
                values.append(value)
            else:
                raise ValueError(f"Not a column of an invitation: {name!r}")
        if not assignments:
            return True
        where = "id = ?"
        values.append(invite_id)
        if only_if_status:
            where += f" AND status IN ({', '.join('?' for _ in only_if_status)})"
            values.extend(only_if_status)
        conn = await self._get_conn()
        async with self._write_lock:
            cur = await conn.execute(
                f"UPDATE project_invites SET {', '.join(assignments)} WHERE {where}",
                tuple(values),
            )
            await conn.commit()
            return bool(cur.rowcount)

    # --- the thread -------------------------------------------------------
    async def add_invite_message(
        self, invite_id: int, author: str, text: str, *, author_name: str | None = None
    ) -> dict[str, Any]:
        conn = await self._get_conn()
        async with self._write_lock:
            cur = await conn.execute(
                "INSERT INTO project_invite_messages "
                "(invite_id, author, author_name, text, created_at) VALUES (?, ?, ?, ?, ?)",
                (invite_id, author, author_name, text, _now()),
            )
            await conn.commit()
            message_id = int(cur.lastrowid)
        row = await self._fetchone(
            "SELECT * FROM project_invite_messages WHERE id = ?", (message_id,)
        )
        return dict(row)

    async def list_invite_messages(self, invite_id: int) -> list[dict[str, Any]]:
        rows = await self._fetchall(
            "SELECT id, author, author_name, text, created_at FROM project_invite_messages "
            "WHERE invite_id = ? ORDER BY id",
            (invite_id,),
        )
        return [dict(r) for r in rows]

    async def count_invite_messages(self, invite_id: int, author: str) -> int:
        row = await self._fetchone(
            "SELECT COUNT(*) AS n FROM project_invite_messages WHERE invite_id = ? AND author = ?",
            (invite_id, author),
        )
        return int(row["n"]) if row is not None else 0
