"""Monthly payments and the closed months (ADR-0011, wave G).

A mixin of `Database`, like `storage/projects.py`: rows in, rows out. What a
payment is worth in a month and how it is divided is in `accounting/rent.py`.

A payment is a row of `subscriptions`, the table that waited for this since the
first version. A closed month is copied out of it: the price, the basis and the
router's part may change later, and a month already told to somebody may not.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

RENT_SCHEMA = """
-- No foreign key to the payment or the provider: a closed month outlives both.
CREATE TABLE IF NOT EXISTS rent_closings (
    subscription_id INTEGER NOT NULL,
    month TEXT NOT NULL,                -- YYYY-MM
    service_provider_id TEXT NOT NULL,
    name TEXT NOT NULL,
    monthly_cost REAL NOT NULL,
    currency TEXT NOT NULL,
    router_share REAL NOT NULL,
    allocation_basis TEXT NOT NULL,
    fx_rate REAL,
    fx_date TEXT,
    amount_rub REAL NOT NULL,           -- the router's part, the sum that is divided
    closed_at DATETIME NOT NULL,
    closed_by TEXT,                     -- NULL: the timer
    PRIMARY KEY (subscription_id, month)
);

CREATE TABLE IF NOT EXISTS rent_allocations (
    subscription_id INTEGER NOT NULL,
    month TEXT NOT NULL,
    project_id TEXT NOT NULL,           -- '' for requests that belong to no project
    requests INTEGER NOT NULL,
    units REAL NOT NULL,
    share REAL NOT NULL,
    amount_rub REAL NOT NULL,
    PRIMARY KEY (subscription_id, month, project_id)
);
"""

# What a month's work is measured in, as SQL over `request_logs`.
UNIT_SQL = {
    "tokens": "COALESCE(total_tokens, COALESCE(prompt_tokens, 0) + COALESCE(completion_tokens, 0))",
    "seconds": "COALESCE(latency_ms, 0) / 1000.0",
    "requests": "1",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class RentTables:
    async def list_rents(self) -> list[dict[str, Any]]:
        return [dict(r) for r in await self._fetchall("SELECT * FROM subscriptions ORDER BY id")]

    async def get_rent(self, rent_id: int) -> dict[str, Any] | None:
        row = await self._fetchone("SELECT * FROM subscriptions WHERE id = ?", (rent_id,))
        return dict(row) if row is not None else None

    async def add_rent(self, fields: dict[str, Any]) -> int:
        fields = fields | {"created_at": _now()}
        conn = await self._get_conn()
        async with self._write_lock:
            cur = await conn.execute(
                f"INSERT INTO subscriptions ({', '.join(fields)}) "
                f"VALUES ({', '.join('?' for _ in fields)})",
                tuple(fields.values()),
            )
            await conn.commit()
            return int(cur.lastrowid)

    async def update_rent(self, rent_id: int, fields: dict[str, Any]) -> None:
        conn = await self._get_conn()
        async with self._write_lock:
            await conn.execute(
                f"UPDATE subscriptions SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                (*fields.values(), rent_id),
            )
            await conn.commit()

    async def delete_rent(self, rent_id: int) -> None:
        conn = await self._get_conn()
        async with self._write_lock:
            await conn.execute("DELETE FROM subscriptions WHERE id = ?", (rent_id,))
            await conn.commit()

    async def provider_is_rented(self, provider_id: str, month: str) -> bool:
        row = await self._fetchone(
            "SELECT 1 FROM subscriptions WHERE service_provider_id = ? "
            "AND COALESCE(period_start, substr(created_at, 1, 7)) <= ? "
            "AND (period_end IS NULL OR period_end >= ?) LIMIT 1",
            (provider_id, month, month),
        )
        return row is not None

    async def rent_units(
        self, provider_id: str, start: str, end: str, basis: str
    ) -> list[dict[str, Any]]:
        """Each project's successful requests to the provider in [start, end).

        `blank` counts those the basis sees nothing in: a picture has no
        tokens, and a project that only draws would ride for free unnoticed.
        """
        unit = UNIT_SQL[basis]
        rows = await self._fetchall(
            f"SELECT COALESCE(project_id, '') AS project_id, COUNT(*) AS requests, "
            f"SUM({unit}) AS units, SUM(CASE WHEN {unit} > 0 THEN 0 ELSE 1 END) AS blank "
            "FROM request_logs WHERE service_provider_id = ? AND created_at >= ? "
            "AND created_at < ? AND status = 'ok' "
            "GROUP BY COALESCE(project_id, '') ORDER BY units DESC, project_id",
            (provider_id, start, end),
        )
        return [dict(r) for r in rows]

    async def put_rent_closing(
        self, closing: dict[str, Any], allocations: list[dict[str, Any]]
    ) -> None:
        """Write a closed month, replacing an earlier close of the same one."""
        key = (closing["subscription_id"], closing["month"])
        closing = closing | {"closed_at": _now()}
        conn = await self._get_conn()
        async with self._write_lock:
            try:
                await conn.execute(
                    f"INSERT OR REPLACE INTO rent_closings ({', '.join(closing)}) "
                    f"VALUES ({', '.join('?' for _ in closing)})",
                    tuple(closing.values()),
                )
                await conn.execute(
                    "DELETE FROM rent_allocations WHERE subscription_id = ? AND month = ?", key
                )
                await conn.executemany(
                    "INSERT INTO rent_allocations (subscription_id, month, project_id, "
                    "requests, units, share, amount_rub) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [
                        (*key, a["project_id"], a["requests"], a["units"], a["share"],
                         a["amount_rub"])
                        for a in allocations
                    ],
                )
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise

    async def rent_closings(
        self, *, month: str | None = None, rent_id: int | None = None
    ) -> list[dict[str, Any]]:
        clauses, params = ["1 = 1"], []
        if month is not None:
            clauses.append("month = ?")
            params.append(month)
        if rent_id is not None:
            clauses.append("subscription_id = ?")
            params.append(rent_id)
        rows = await self._fetchall(
            f"SELECT * FROM rent_closings WHERE {' AND '.join(clauses)} "
            "ORDER BY month DESC, subscription_id",
            tuple(params),
        )
        return [dict(r) for r in rows]

    async def rent_allocations(self, rent_id: int, month: str) -> list[dict[str, Any]]:
        rows = await self._fetchall(
            "SELECT project_id, requests, units, share, amount_rub FROM rent_allocations "
            "WHERE subscription_id = ? AND month = ? ORDER BY amount_rub DESC, project_id",
            (rent_id, month),
        )
        return [dict(r) for r in rows]
