"""Requests of a project that already has a token (ADR-0011, wave E).

A mixin of `Database`, like `storage/projects.py`. Rows in, rows out: who may
ask for what, and what an approval means, is in `router_mcp/projects/requests.py`.

The one thing decided here is atomicity. A decision and the grant or the limit
it changes are written in one transaction, and so is a change the operator
makes on the project card with the history row that records it: a history that
could disagree with the grant would be worse than none.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

REQUEST_KINDS = ("models", "limit", "message")
# open       waits for a decision
# approved   applied as asked (or, for a message, settled)
# changed    applied with the operator's edits
# rejected   refused, with the reason in the thread
# withdrawn  taken back by the project
REQUEST_STATUSES = ("open", "approved", "changed", "rejected", "withdrawn")

REQUESTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS project_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    kind TEXT NOT NULL,                 -- models | limit | message
    -- project: asked through its token. admin: a change made on the project
    -- card, recorded as a request opened and resolved in one step.
    opened_by TEXT NOT NULL DEFAULT 'project',
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'open',
    -- What was actually changed, which may differ from what was asked.
    resolution_json TEXT,
    resolved_by TEXT,
    created_at DATETIME NOT NULL,
    resolved_at DATETIME,
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS project_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id INTEGER NOT NULL,
    author TEXT NOT NULL,               -- project | admin
    author_name TEXT,                   -- the console login behind an admin message
    text TEXT NOT NULL,
    created_at DATETIME NOT NULL,
    FOREIGN KEY(request_id) REFERENCES project_requests(id) ON DELETE CASCADE
);

-- Letters that go out once: a project about to expire. `key` is what makes
-- the next one a different letter (the date itself).
CREATE TABLE IF NOT EXISTS project_notices (
    project_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    sent_at DATETIME NOT NULL,
    PRIMARY KEY (project_id, kind, key)
);

CREATE INDEX IF NOT EXISTS idx_project_requests_project ON project_requests(project_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_project_requests_status ON project_requests(status, id DESC);
CREATE INDEX IF NOT EXISTS idx_project_messages_request ON project_messages(request_id);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _load(text: str | None) -> dict[str, Any]:
    try:
        value = json.loads(text) if text else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def pairs_json(pairs) -> list[dict[str, str]]:
    return [{"provider": p, "model_id": m} for p, m in pairs]


@dataclass(slots=True)
class RequestRecord:
    id: int
    project_id: str
    kind: str
    status: str
    created_at: str
    opened_by: str = "project"
    payload: dict[str, Any] = field(default_factory=dict)
    resolution: dict[str, Any] | None = None
    resolved_by: str | None = None
    resolved_at: str | None = None
    # Of the thread, for the lists.
    messages: int = 0
    last_author: str | None = None
    last_message_at: str | None = None

    @property
    def waiting_for(self) -> str | None:
        """Whose turn it is. An open request waits for the operator until the
        operator writes last, and then for the project."""
        if self.status != "open":
            return None
        return "project" if self.last_author == "admin" else "operator"


def _request(row) -> RequestRecord:
    return RequestRecord(
        id=int(row["id"]),
        project_id=row["project_id"],
        kind=row["kind"],
        status=row["status"],
        created_at=row["created_at"],
        opened_by=row["opened_by"],
        payload=_load(row["payload_json"]),
        resolution=_load(row["resolution_json"]) or None,
        resolved_by=row["resolved_by"],
        resolved_at=row["resolved_at"],
        messages=row["messages"],
        last_author=row["last_author"],
        last_message_at=row["last_message_at"],
    )


_SELECT = """
SELECT r.*,
       (SELECT COUNT(*) FROM project_messages m WHERE m.request_id = r.id) AS messages,
       (SELECT m.author FROM project_messages m
         WHERE m.request_id = r.id ORDER BY m.id DESC LIMIT 1) AS last_author,
       (SELECT m.created_at FROM project_messages m
         WHERE m.request_id = r.id ORDER BY m.id DESC LIMIT 1) AS last_message_at
FROM project_requests r
"""


async def insert_history(
    conn, project_id: str, kind: str, change: dict[str, Any], by: str
) -> None:
    """A change made on the project card, inside the caller's transaction."""
    now = _now()
    await conn.execute(
        "INSERT INTO project_requests (project_id, kind, opened_by, payload_json, status, "
        " resolution_json, resolved_by, created_at, resolved_at) "
        "VALUES (?, ?, 'admin', ?, 'approved', ?, ?, ?, ?)",
        (project_id, kind, _dump(change), _dump(change), by, now, now),
    )


class RequestTables:
    """Mixed into `Database`; relies on its connection, lock and fetch helpers."""

    async def create_request(
        self,
        project_id: str,
        kind: str,
        payload: dict[str, Any],
        *,
        message: str | None,
        max_open: int,
    ) -> RequestRecord | None:
        """A new open request with its first message. None when the project
        already has `max_open` of them; counted under the lock, so a burst
        cannot slip past the number."""
        conn = await self._get_conn()
        async with self._write_lock:
            cur = await conn.execute(
                "INSERT INTO project_requests (project_id, kind, payload_json, created_at) "
                "SELECT ?, ?, ?, ? WHERE (SELECT COUNT(*) FROM project_requests "
                " WHERE project_id = ? AND status = 'open') < ?",
                (project_id, kind, _dump(payload), _now(), project_id, max_open),
            )
            if not cur.rowcount:
                await conn.commit()
                return None
            request_id = int(cur.lastrowid)
            if message:
                await self._insert_message(conn, request_id, "project", message, None)
            await conn.commit()
        return await self.get_request(request_id)

    async def get_request(self, request_id: int) -> RequestRecord | None:
        row = await self._fetchone(f"{_SELECT} WHERE r.id = ?", (request_id,))
        return _request(row) if row is not None else None

    async def list_requests(
        self,
        *,
        project_id: str | None = None,
        status: str | None = None,
        limit: int = 200,
    ) -> list[RequestRecord]:
        """Newest first, the open ones ahead of everything settled."""
        where, params = [], []
        if project_id is not None:
            where.append("r.project_id = ?")
            params.append(project_id)
        if status is not None:
            where.append("r.status = ?")
            params.append(status)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        rows = await self._fetchall(
            f"{_SELECT} {clause} ORDER BY r.status != 'open', r.id DESC LIMIT ?",
            (*params, limit),
        )
        return [_request(r) for r in rows]

    async def count_waiting_requests(self) -> int:
        """Open requests in which the last word is not the operator's."""
        row = await self._fetchone(
            "SELECT COUNT(*) AS n FROM project_requests r WHERE r.status = 'open' "
            "AND COALESCE((SELECT m.author FROM project_messages m "
            " WHERE m.request_id = r.id ORDER BY m.id DESC LIMIT 1), 'project') != 'admin'"
        )
        return int(row["n"]) if row is not None else 0

    async def resolve_request(
        self,
        request_id: int,
        status: str,
        *,
        by: str | None,
        add: list[tuple[str, str]] = (),
        remove: list[tuple[str, str]] = (),
        # A 1-tuple, because None is a limit too: "no limit".
        limit: tuple[float | None] | None = None,
        resolution: dict[str, Any] | None = None,
        message: str | None = None,
        author: str = "admin",
    ) -> bool:
        """Close an open request and apply what was decided, all or nothing.

        False when it is not open any more: two operators, or an operator and
        a withdrawal, decide one request once. The grant is changed by the
        difference and not replaced, so a model added on the card while the
        request was open stays.
        """
        conn = await self._get_conn()
        async with self._write_lock:
            try:
                now = _now()
                cur = await conn.execute(
                    "UPDATE project_requests SET status = ?, resolution_json = ?, "
                    "resolved_by = ?, resolved_at = ? WHERE id = ? AND status = 'open'",
                    (
                        status, _dump(resolution) if resolution is not None else None,
                        by, now, request_id,
                    ),
                )
                if not cur.rowcount:
                    await conn.rollback()
                    return False
                async with conn.execute(
                    "SELECT project_id FROM project_requests WHERE id = ?", (request_id,)
                ) as found:
                    project_id = (await found.fetchone())["project_id"]
                for provider, model_id in remove:
                    await conn.execute(
                        "DELETE FROM project_models WHERE project_id = ? "
                        "AND service_provider_id = ? AND model_id = ?",
                        (project_id, provider, model_id),
                    )
                for provider, model_id in add:
                    await conn.execute(
                        "INSERT OR IGNORE INTO project_models "
                        "(project_id, service_provider_id, model_id, granted_at, granted_by) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (project_id, provider, model_id, now, by),
                    )
                if limit is not None:
                    await conn.execute(
                        "UPDATE projects SET limit_rub = ? WHERE id = ?", (limit[0], project_id)
                    )
                if message:
                    await self._insert_message(
                        conn, request_id, author, message, by if author == "admin" else None
                    )
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return True

    # --- the thread -------------------------------------------------------
    @staticmethod
    async def _insert_message(
        conn, request_id: int, author: str, text: str, author_name: str | None
    ) -> None:
        await conn.execute(
            "INSERT INTO project_messages (request_id, author, author_name, text, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (request_id, author, author_name, text, _now()),
        )

    async def add_request_message(
        self,
        request_id: int,
        author: str,
        text: str,
        *,
        author_name: str | None = None,
        max_messages: int | None = None,
    ) -> bool:
        """Add to the thread of an open request. False when it is closed, or
        when this side already wrote `max_messages` in it."""
        conn = await self._get_conn()
        async with self._write_lock:
            cur = await conn.execute(
                "INSERT INTO project_messages (request_id, author, author_name, text, created_at) "
                "SELECT ?, ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM project_requests "
                " WHERE id = ? AND status = 'open') AND (SELECT COUNT(*) FROM project_messages "
                " WHERE request_id = ? AND author = ?) < ?",
                (
                    request_id, author, author_name, text, _now(),
                    request_id, request_id, author,
                    max_messages if max_messages is not None else 1 << 31,
                ),
            )
            await conn.commit()
            return bool(cur.rowcount)

    async def list_request_messages(self, request_id: int) -> list[dict[str, Any]]:
        rows = await self._fetchall(
            "SELECT id, author, author_name, text, created_at FROM project_messages "
            "WHERE request_id = ? ORDER BY id",
            (request_id,),
        )
        return [dict(r) for r in rows]

    # --- letters that go out once -----------------------------------------
    async def claim_project_notice(self, project_id: str, kind: str, key: str) -> bool:
        """True the first time only: whoever gets it sends the letter."""
        conn = await self._get_conn()
        async with self._write_lock:
            cur = await conn.execute(
                "INSERT OR IGNORE INTO project_notices (project_id, kind, key, sent_at) "
                "VALUES (?, ?, ?, ?)",
                (project_id, kind, key, _now()),
            )
            await conn.commit()
            return bool(cur.rowcount)

    async def release_project_notice(self, project_id: str, kind: str, key: str) -> None:
        """The letter did not go: let the next round try again."""
        conn = await self._get_conn()
        async with self._write_lock:
            await conn.execute(
                "DELETE FROM project_notices WHERE project_id = ? AND kind = ? AND key = ?",
                (project_id, kind, key),
            )
            await conn.commit()
