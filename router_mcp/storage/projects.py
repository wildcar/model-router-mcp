"""Projects, their tokens and the models granted to them (ADR-0011).

A mixin of `Database` rather than a store of its own: the tables live in the
same file behind the same connection and the same write lock, and the router
reads a grant on every request through the handle it already holds.

Nothing here knows what a token looks like or what an error is called — the
rules are in `router_mcp/projects/service.py`; this is rows in, rows out.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from router_mcp.domain.perimeter import FOREIGN, INTERNAL, project_perimeter
from router_mcp.storage.requests import insert_history, pairs_json

PROJECT_STATUSES = ("active", "suspended", "closed")

# Where an old log row may name the application that wrote it. Before projects
# existed the only identity was what the caller said about itself: the
# `app_url` / `app_name` it sent, or the `X-Router-Client` header.
LOG_SOURCE_FIELDS = {"app": "app", "client_id": "client_id"}

PROJECTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    contact_email TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    -- The grant is the whole registry. The console project only.
    all_models BOOLEAN NOT NULL DEFAULT 0,
    -- The project is confined: a provider beyond its perimeter is refused with
    -- `outside_perimeter`, granted or not. `perimeter` is `national` when it
    -- may leave the network but not the country (`domain/perimeter.py`).
    perimeter_only BOOLEAN NOT NULL DEFAULT 0,
    perimeter TEXT,
    -- Roubles the project may spend in a calendar month (UTC); NULL = no limit.
    limit_rub REAL,
    -- Per cent of the limit at which a letter goes out, comma-joined.
    alert_thresholds TEXT NOT NULL DEFAULT '80,100',
    -- How often the contact address gets a summary: 'day', 'week', '' = never.
    report_every TEXT NOT NULL DEFAULT '',
    -- A trial ends on a date; NULL means never.
    expires_at DATETIME,
    -- What a provider is told when it asks who the application is.
    app_url TEXT,
    app_name TEXT,
    created_at DATETIME NOT NULL
);

CREATE TABLE IF NOT EXISTS project_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    -- sha256 of the token. The token itself is shown once and never stored.
    token_hash TEXT NOT NULL UNIQUE,
    -- The first characters, so an operator can tell two tokens apart.
    prefix TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    created_at DATETIME NOT NULL,
    last_used_at DATETIME,
    revoked_at DATETIME,
    -- The token this one was issued to replace. Cleared by the first request
    -- made with the new one, which is also what revokes the old.
    replaces_id INTEGER,
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
);

-- A grant is a pair, never a provider or a tier. Deliberately no foreign key
-- to registry_models: a row a sync retired and later restored must come back
-- granted, and a pair with no row simply matches nothing.
CREATE TABLE IF NOT EXISTS project_models (
    project_id TEXT NOT NULL,
    service_provider_id TEXT NOT NULL,
    model_id TEXT NOT NULL,
    granted_at DATETIME NOT NULL,
    granted_by TEXT,
    PRIMARY KEY (project_id, service_provider_id, model_id),
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_project_tokens_project ON project_tokens(project_id);

-- A threshold of a project's limit that was crossed and told about. The limit
-- is part of the key: a limit raised mid-month can be crossed again.
CREATE TABLE IF NOT EXISTS project_alerts (
    project_id TEXT NOT NULL,
    period TEXT NOT NULL,            -- YYYY-MM
    threshold INTEGER NOT NULL,      -- per cent
    limit_rub REAL NOT NULL,
    spent_rub REAL NOT NULL,
    sent_at DATETIME NOT NULL,
    PRIMARY KEY (project_id, period, threshold, limit_rub)
);

-- Summary letters (projects/reports). `sent_at` NULL: tried and not delivered.
CREATE TABLE IF NOT EXISTS project_reports (
    project_id TEXT NOT NULL,
    every TEXT NOT NULL,             -- day | week
    period_start TEXT NOT NULL,      -- YYYY-MM-DD
    attempts INTEGER NOT NULL,
    attempted_at DATETIME NOT NULL,
    sent_at DATETIME,
    error TEXT,
    PRIMARY KEY (project_id, every, period_start)
);
"""


DEFAULT_ALERT_THRESHOLDS = "80,100"
REPORT_PACES = ("day", "week")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_thresholds(raw: Any) -> list[int]:
    """The stored `"80,100"` as sorted whole per cents; junk reads as none."""
    out: set[int] = set()
    for part in str(raw or "").split(","):
        part = part.strip()
        if part.isdigit() and 1 <= int(part) <= 100:
            out.add(int(part))
    return sorted(out)


@dataclass(slots=True)
class ProjectRecord:
    id: str
    name: str
    status: str
    created_at: str
    contact_email: str | None = None
    all_models: bool = False
    perimeter: str = FOREIGN
    expires_at: str | None = None
    app_url: str | None = None
    app_name: str | None = None
    limit_rub: float | None = None
    alert_thresholds: str = DEFAULT_ALERT_THRESHOLDS
    report_every: str | None = None  # "day" | "week" | None

    def problem(self, now: datetime | None = None) -> str | None:
        """Why this project may not call right now, or None when it may."""
        if self.status != "active":
            return f"Project {self.id!r} is {self.status}"
        if self.expires_at:
            now = now or datetime.now(timezone.utc)
            # A bare date means "through the end of that day": compared as
            # text, `2026-12-01` sorts before any moment of that day.
            deadline = self.expires_at if "T" in self.expires_at else f"{self.expires_at}T23:59:59"
            if deadline < now.strftime("%Y-%m-%dT%H:%M:%S"):
                return f"Project {self.id!r} expired on {self.expires_at}"
        return None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "status": self.status,
            "contact_email": self.contact_email,
            "all_models": self.all_models,
            "perimeter": self.perimeter,
            # The name it had while there were two perimeters.
            "perimeter_only": self.perimeter == INTERNAL,
            "limit_rub": self.limit_rub,
            "alert_thresholds": parse_thresholds(self.alert_thresholds),
            "report_every": self.report_every,
            "expires_at": self.expires_at,
            "app_url": self.app_url,
            "app_name": self.app_name,
            "created_at": self.created_at,
            # Stated, not left for the screen to derive: «активен» next to a
            # date that has passed is the wrong word.
            "problem": self.problem(),
        }


def _project(row) -> ProjectRecord:
    return ProjectRecord(
        id=row["id"],
        name=row["name"],
        status=row["status"],
        created_at=row["created_at"],
        contact_email=row["contact_email"],
        all_models=bool(row["all_models"]),
        perimeter=project_perimeter(row["perimeter_only"], row["perimeter"]),
        expires_at=row["expires_at"],
        app_url=row["app_url"],
        app_name=row["app_name"],
        limit_rub=row["limit_rub"],
        alert_thresholds=(
            row["alert_thresholds"]
            if row["alert_thresholds"] is not None
            else DEFAULT_ALERT_THRESHOLDS
        ),
        report_every=row["report_every"] or None,
    )


_TOKEN_COLUMNS = "id, project_id, prefix, label, created_at, last_used_at, revoked_at"

_PATCHABLE_PROJECT_COLUMNS = frozenset(
    {
        "name", "contact_email", "status", "expires_at", "app_url", "app_name",
        "perimeter", "limit_rub", "alert_thresholds", "report_every",
    }
)


class ProjectTables:
    """Mixed into `Database`; relies on its connection, lock and fetch helpers."""

    # --- projects ---------------------------------------------------------
    async def ensure_project(
        self, project_id: str, name: str, *, all_models: bool = False
    ) -> None:
        """Create a built-in project once; leave an existing row alone."""
        conn = await self._get_conn()
        async with self._write_lock:
            await conn.execute(
                "INSERT OR IGNORE INTO projects (id, name, status, all_models, created_at) "
                "VALUES (?, ?, 'active', ?, ?)",
                (project_id, name, 1 if all_models else 0, _now()),
            )
            await conn.commit()

    async def create_project(
        self,
        project_id: str,
        name: str,
        *,
        contact_email: str | None = None,
        expires_at: str | None = None,
        app_url: str | None = None,
        app_name: str | None = None,
        perimeter: str = FOREIGN,
        limit_rub: float | None = None,
        alert_thresholds: str = DEFAULT_ALERT_THRESHOLDS,
        report_every: str = "",
    ) -> ProjectRecord | None:
        """Insert a project. None when the id is taken."""
        conn = await self._get_conn()
        async with self._write_lock:
            cur = await conn.execute(
                "INSERT OR IGNORE INTO projects "
                "(id, name, contact_email, status, all_models, perimeter_only, perimeter, "
                " expires_at, app_url, app_name, limit_rub, alert_thresholds, "
                " report_every, created_at) "
                "VALUES (?, ?, ?, 'active', 0, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    project_id, name, contact_email, int(perimeter != FOREIGN), perimeter,
                    expires_at, app_url, app_name, limit_rub, alert_thresholds,
                    report_every, _now(),
                ),
            )
            await conn.commit()
            if cur.rowcount == 0:
                return None
        return await self.get_project(project_id)

    async def get_project(self, project_id: str) -> ProjectRecord | None:
        row = await self._fetchone("SELECT * FROM projects WHERE id = ?", (project_id,))
        return _project(row) if row is not None else None

    async def list_projects(self) -> list[dict[str, Any]]:
        """Every project with the three numbers the list shows beside it."""
        rows = await self._fetchall(
            """
            SELECT p.*,
                   (SELECT COUNT(*) FROM project_models m WHERE m.project_id = p.id)
                       AS models,
                   (SELECT COUNT(*) FROM project_tokens t
                     WHERE t.project_id = p.id AND t.revoked_at IS NULL) AS tokens,
                   (SELECT MAX(t.last_used_at) FROM project_tokens t
                     WHERE t.project_id = p.id) AS last_used_at
            FROM projects p
            ORDER BY p.all_models DESC, p.id
            """
        )
        return [
            _project(r).as_dict()
            | {"models": r["models"], "tokens": r["tokens"], "last_used_at": r["last_used_at"]}
            for r in rows
        ]

    async def update_project(
        self, project_id: str, fields: dict[str, Any], *, recorded_by: str | None = None
    ) -> ProjectRecord | None:
        """Write the given columns. With `recorded_by`, a limit that changed
        also becomes a row of the project's history (ADR-0011, wave E)."""
        unknown = set(fields) - _PATCHABLE_PROJECT_COLUMNS
        if unknown:
            raise ValueError(f"Not patchable: {sorted(unknown)}")
        if "perimeter" in fields:
            fields = fields | {"perimeter_only": int(fields["perimeter"] != FOREIGN)}
        if fields:
            assignments = ", ".join(f"{name} = ?" for name in fields)
            conn = await self._get_conn()
            async with self._write_lock:
                if recorded_by is not None and "limit_rub" in fields:
                    async with conn.execute(
                        "SELECT limit_rub FROM projects WHERE id = ?", (project_id,)
                    ) as cur:
                        row = await cur.fetchone()
                    if row is not None and row["limit_rub"] != fields["limit_rub"]:
                        await insert_history(
                            conn, project_id, "limit",
                            {"limit_rub": fields["limit_rub"]}, recorded_by,
                        )
                await conn.execute(
                    f"UPDATE projects SET {assignments} WHERE id = ?",
                    (*fields.values(), project_id),
                )
                await conn.commit()
        return await self.get_project(project_id)

    # --- thresholds of the limit ------------------------------------------
    async def record_project_alert(
        self, project_id: str, period: str, threshold: int,
        limit_rub: float, spent_rub: float,
    ) -> bool:
        """Note that a threshold was crossed. True the first time only, which
        is what makes the letter go out once however many requests cross it
        together."""
        conn = await self._get_conn()
        async with self._write_lock:
            cur = await conn.execute(
                "INSERT OR IGNORE INTO project_alerts "
                "(project_id, period, threshold, limit_rub, spent_rub, sent_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (project_id, period, threshold, limit_rub, spent_rub, _now()),
            )
            await conn.commit()
            return bool(cur.rowcount)

    async def list_project_alerts(self, project_id: str, period: str) -> list[dict[str, Any]]:
        rows = await self._fetchall(
            "SELECT threshold, limit_rub, spent_rub, sent_at FROM project_alerts "
            # In the order they were crossed; `sent_at` has one-second
            # resolution and two shares crossed by one request share it.
            "WHERE project_id = ? AND period = ? ORDER BY rowid",
            (project_id, period),
        )
        return [dict(r) for r in rows]

    # --- summary letters ----------------------------------------------------
    async def list_report_projects(self) -> list[ProjectRecord]:
        """Projects that asked for a summary and have an address to send it to."""
        rows = await self._fetchall(
            "SELECT * FROM projects WHERE report_every != '' "
            "AND COALESCE(contact_email, '') != '' ORDER BY id"
        )
        return [_project(r) for r in rows]

    async def get_project_report(
        self, project_id: str, every: str, period_start: str
    ) -> dict[str, Any] | None:
        row = await self._fetchone(
            "SELECT * FROM project_reports "
            "WHERE project_id = ? AND every = ? AND period_start = ?",
            (project_id, every, period_start),
        )
        return dict(row) if row is not None else None

    async def last_project_report(self, project_id: str) -> dict[str, Any] | None:
        row = await self._fetchone(
            "SELECT every, period_start, attempts, attempted_at, sent_at, error "
            "FROM project_reports WHERE project_id = ? ORDER BY attempted_at DESC LIMIT 1",
            (project_id,),
        )
        return dict(row) if row is not None else None

    async def record_project_report(
        self, project_id: str, every: str, period_start: str, *, at: str, error: str | None
    ) -> None:
        """Note one attempt: delivered when there is no `error`."""
        conn = await self._get_conn()
        async with self._write_lock:
            await conn.execute(
                "INSERT INTO project_reports "
                "(project_id, every, period_start, attempts, attempted_at, sent_at, error) "
                "VALUES (?, ?, ?, 1, ?, ?, ?) "
                "ON CONFLICT(project_id, every, period_start) DO UPDATE SET "
                "attempts = attempts + 1, attempted_at = excluded.attempted_at, "
                "sent_at = excluded.sent_at, error = excluded.error",
                (project_id, every, period_start, at, None if error else at, error),
            )
            await conn.commit()

    async def project_report_summary(
        self, project_id: str, start: str, end: str
    ) -> dict[str, Any]:
        """The project's finished rows in [start, end), by model and by error.

        Money by the rule of the limit (`LIMIT_SOURCES`), so the letter and the
        limit cannot disagree. `uncounted` is the successful rows it leaves out.
        """
        money = ", ".join(f"'{s}'" for s in self.LIMIT_SOURCES)
        where = "project_id = ? AND created_at >= ? AND created_at < ? AND status != 'running'"
        params = (project_id, start, end)
        rows = await self._fetchall(
            f"""
            SELECT model_id, COUNT(*) AS requests,
                   SUM(CASE WHEN status = 'ok' THEN 0 ELSE 1 END) AS failed,
                   COALESCE(SUM(total_tokens), 0) AS tokens,
                   COALESCE(SUM(CASE WHEN cost_source IN ({money}) THEN cost_rub END), 0)
                       AS cost_rub,
                   SUM(CASE WHEN status = 'ok' AND (cost_source NOT IN ({money})
                                 OR cost_rub IS NULL) THEN 1 ELSE 0 END) AS uncounted
            FROM request_logs WHERE {where}
            GROUP BY model_id ORDER BY cost_rub DESC, requests DESC, model_id
            """,
            params,
        )
        errors = await self._fetchall(
            f"""
            SELECT COALESCE(error_code, status) AS code, COUNT(*) AS requests
            FROM request_logs WHERE {where} AND status != 'ok'
            GROUP BY code ORDER BY requests DESC, code
            """,
            params,
        )
        models = [dict(r) for r in rows]
        return {
            key: sum(m[key] for m in models)
            for key in ("requests", "failed", "tokens", "cost_rub", "uncounted")
        } | {"models": models, "errors": [dict(r) for r in errors]}

    # --- tokens -----------------------------------------------------------
    async def create_project_token(
        self, project_id: str, token_hash: str, prefix: str, label: str
    ) -> dict[str, Any]:
        conn = await self._get_conn()
        async with self._write_lock:
            cur = await conn.execute(
                "INSERT INTO project_tokens (project_id, token_hash, prefix, label, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (project_id, token_hash, prefix, label, _now()),
            )
            await conn.commit()
            token_id = int(cur.lastrowid)
        row = await self._fetchone(
            f"SELECT {_TOKEN_COLUMNS} FROM project_tokens WHERE id = ?", (token_id,)
        )
        return dict(row)

    async def list_project_tokens(self, project_id: str) -> list[dict[str, Any]]:
        """Tokens without their hashes: live ones first, newest first."""
        rows = await self._fetchall(
            f"SELECT {_TOKEN_COLUMNS} FROM project_tokens WHERE project_id = ? "
            "ORDER BY revoked_at IS NOT NULL, id DESC",
            (project_id,),
        )
        return [dict(r) for r in rows]

    async def revoke_project_token(self, project_id: str, token_id: int) -> bool:
        conn = await self._get_conn()
        async with self._write_lock:
            cur = await conn.execute(
                "UPDATE project_tokens SET revoked_at = ? "
                "WHERE id = ? AND project_id = ? AND revoked_at IS NULL",
                (_now(), token_id, project_id),
            )
            # Whoever held a leaked token may have asked for its replacement:
            # one that was never used goes with it.
            await conn.execute(
                "UPDATE project_tokens SET revoked_at = ? "
                "WHERE replaces_id = ? AND revoked_at IS NULL",
                (_now(), token_id),
            )
            await conn.commit()
            return bool(cur.rowcount)

    async def replace_project_token(
        self, token_id: int, token_hash: str, prefix: str
    ) -> tuple[dict[str, Any], bool] | None:
        """A token to stand in for `token_id`, which stays live until the new
        one is used. An unused replacement asked for earlier is revoked: its
        answer was lost. Returns the new row and whether it is the first
        replacement; None when the old token is not live any more."""
        conn = await self._get_conn()
        async with self._write_lock:
            cur = await conn.execute(
                "INSERT INTO project_tokens "
                "(project_id, token_hash, prefix, label, created_at, replaces_id) "
                "SELECT project_id, ?, ?, label, ?, id FROM project_tokens "
                "WHERE id = ? AND revoked_at IS NULL",
                (token_hash, prefix, _now(), token_id),
            )
            if not cur.rowcount:
                await conn.commit()
                return None
            new_id = int(cur.lastrowid)
            dropped = await conn.execute(
                "UPDATE project_tokens SET revoked_at = ? "
                "WHERE replaces_id = ? AND id != ? AND revoked_at IS NULL",
                (_now(), token_id, new_id),
            )
            await conn.commit()
        row = await self._fetchone(
            f"SELECT {_TOKEN_COLUMNS} FROM project_tokens WHERE id = ?", (new_id,)
        )
        return dict(row), not dropped.rowcount

    async def confirm_replacement(self, token_id: int) -> dict[str, Any] | None:
        """The first use of a replacement: revoke the token it replaces. The
        old token's row, or None when there was nothing left to revoke."""
        conn = await self._get_conn()
        async with self._write_lock:
            async with conn.execute(
                f"SELECT {_TOKEN_COLUMNS} FROM project_tokens WHERE revoked_at IS NULL "
                "AND id = (SELECT replaces_id FROM project_tokens "
                "WHERE id = ? AND revoked_at IS NULL)",
                (token_id,),
            ) as cur:
                old = await cur.fetchone()
            if old is not None:
                await conn.execute(
                    "UPDATE project_tokens SET revoked_at = ? WHERE id = ?",
                    (_now(), old["id"]),
                )
            await conn.execute(
                "UPDATE project_tokens SET replaces_id = NULL WHERE id = ?", (token_id,)
            )
            await conn.commit()
        return None if old is None else dict(old)

    async def find_project_by_token_hash(
        self, token_hash: str
    ) -> tuple[ProjectRecord, int, bool] | None:
        """The project a live token belongs to, the token's row id, and whether
        it is a replacement used for the first time."""
        row = await self._fetchone(
            "SELECT p.*, t.id AS token_id, t.replaces_id FROM project_tokens t "
            "JOIN projects p ON p.id = t.project_id "
            "WHERE t.token_hash = ? AND t.revoked_at IS NULL",
            (token_hash,),
        )
        if row is None:
            return None
        return _project(row), int(row["token_id"]), row["replaces_id"] is not None

    async def live_token_hashes(self) -> set[str]:
        """Fingerprints of every token that is not revoked. Small: tens of rows."""
        rows = await self._fetchall(
            "SELECT token_hash FROM project_tokens WHERE revoked_at IS NULL"
        )
        return {r["token_hash"] for r in rows}

    async def touch_project_token(self, token_id: int) -> None:
        conn = await self._get_conn()
        async with self._write_lock:
            await conn.execute(
                "UPDATE project_tokens SET last_used_at = ? WHERE id = ?",
                (_now(), token_id),
            )
            await conn.commit()

    # --- the grant --------------------------------------------------------
    async def get_granted_pairs(self, project_id: str) -> set[tuple[str, str]]:
        """What the router reads on every restricted request."""
        rows = await self._fetchall(
            "SELECT service_provider_id, model_id FROM project_models WHERE project_id = ?",
            (project_id,),
        )
        return {(r["service_provider_id"], r["model_id"]) for r in rows}

    async def list_project_models(self, project_id: str) -> list[dict[str, Any]]:
        """The grant joined with the registry, so a pair whose row is gone or
        retired says so instead of looking like a working model."""
        rows = await self._fetchall(
            """
            SELECT g.service_provider_id, g.model_id, g.granted_at, g.granted_by,
                   r.display_name, r.tasks, r.is_active, r.deprecated_at,
                   r.context_length
            FROM project_models g
            LEFT JOIN registry_models r
              ON r.service_provider_id = g.service_provider_id AND r.model_id = g.model_id
            WHERE g.project_id = ?
            ORDER BY g.service_provider_id, g.model_id
            """,
            (project_id,),
        )
        return [
            {
                "service_provider_id": r["service_provider_id"],
                "model_id": r["model_id"],
                "granted_at": r["granted_at"],
                "granted_by": r["granted_by"],
                "display_name": r["display_name"],
                "tasks": [t for t in (r["tasks"] or "").split(",") if t],
                # None: the registry has no such row at all.
                "is_active": None if r["is_active"] is None else bool(r["is_active"]),
                "deprecated_at": r["deprecated_at"],
                # None: the provider did not say.
                "context_length": r["context_length"] or None,
            }
            for r in rows
        ]

    async def set_project_models(
        self,
        project_id: str,
        pairs: list[tuple[str, str]],
        *,
        granted_by: str | None = None,
        recorded_by: str | None = None,
    ) -> None:
        """Replace the grant with exactly `pairs`, in one transaction. With
        `recorded_by`, the difference becomes a row of the project's history.

        A pair that stays keeps its `granted_at`: the date says when the
        project got the model, not when the list was last saved.
        """
        wanted = list(dict.fromkeys(pairs))
        conn = await self._get_conn()
        async with self._write_lock:
            async with conn.execute(
                "SELECT service_provider_id, model_id FROM project_models "
                "WHERE project_id = ?",
                (project_id,),
            ) as cur:
                current = {(r["service_provider_id"], r["model_id"]) for r in await cur.fetchall()}
            for provider, model_id in current - set(wanted):
                await conn.execute(
                    "DELETE FROM project_models WHERE project_id = ? "
                    "AND service_provider_id = ? AND model_id = ?",
                    (project_id, provider, model_id),
                )
            now = _now()
            for provider, model_id in wanted:
                if (provider, model_id) not in current:
                    await conn.execute(
                        "INSERT INTO project_models "
                        "(project_id, service_provider_id, model_id, granted_at, granted_by) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (project_id, provider, model_id, now, granted_by),
                    )
            if recorded_by is not None and set(wanted) != current:
                await insert_history(
                    conn, project_id, "models",
                    {
                        "models_add": pairs_json(p for p in wanted if p not in current),
                        "models_remove": pairs_json(sorted(current - set(wanted))),
                    },
                    recorded_by,
                )
            await conn.commit()

    # --- the log, as the record of who called what -------------------------
    async def unassigned_log_sources(self) -> list[dict[str, Any]]:
        """Identities found on log rows that belong to no project yet.

        This is how the applications that called before projects existed are
        attached to the projects they became: the operator sees «agentish, 4 210
        записей» and says which project that was.
        """
        out: list[dict[str, Any]] = []
        for field, column in LOG_SOURCE_FIELDS.items():
            rows = await self._fetchall(
                f"SELECT {column} AS value, COUNT(*) AS rows, MAX(created_at) AS last_at "
                f"FROM request_logs WHERE project_id IS NULL AND {column} IS NOT NULL "
                f"GROUP BY {column} ORDER BY rows DESC",
            )
            out.extend(
                {"field": field, "value": r["value"], "rows": r["rows"], "last_at": r["last_at"]}
                for r in rows
            )
        return out

    async def assign_logs_to_project(self, project_id: str, field: str, value: str) -> int:
        """Attach every unowned row with this identity to a project."""
        column = LOG_SOURCE_FIELDS.get(field)
        if column is None:
            raise ValueError(f"Unknown log source field {field!r}")
        conn = await self._get_conn()
        async with self._write_lock:
            cur = await conn.execute(
                f"UPDATE request_logs SET project_id = ? "
                f"WHERE project_id IS NULL AND {column} = ?",
                (project_id, value),
            )
            await conn.commit()
            return cur.rowcount or 0

    async def project_log_pairs(self, project_id: str) -> list[dict[str, Any]]:
        """The pairs this project's rows actually ran on, busiest first.

        Only rows that reached a model: a failed plan has no pair to offer.
        """
        rows = await self._fetchall(
            """
            SELECT service_provider_id, model_id, COUNT(*) AS requests,
                   SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END) AS ok,
                   MAX(created_at) AS last_at
            FROM request_logs
            WHERE project_id = ? AND service_provider_id IS NOT NULL
              AND model_id IS NOT NULL
            GROUP BY service_provider_id, model_id
            ORDER BY requests DESC
            """,
            (project_id,),
        )
        return [dict(r) for r in rows]
