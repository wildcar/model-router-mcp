"""A project's monthly limit in roubles (ADR-0011, wave D).

Two questions are answered here. Before a request: how much of the month's
limit is spent (`budget`), which the router turns into a refusal of the models
that can cost money. After a priced request: did the spend cross a threshold
nobody was told about yet (`after_spend`), which sends one letter to the
project and one notice to the operator.

The period is the calendar month in UTC. `request_logs.created_at` is written
in UTC, and a month that begins three hours late for a Moscow reader is a
smaller surprise than a boundary that moves with a setting.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from router_mcp.storage.database import Database
from router_mcp.storage.projects import ProjectRecord, parse_thresholds

if TYPE_CHECKING:
    from router_mcp.notify.service import Notifier

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Period:
    key: str          # YYYY-MM
    start: str        # the first moment, as `created_at` is written
    first_day: str    # YYYY-MM-DD
    last_day: str     # YYYY-MM-DD
    next_start: str   # the first moment of the next month


def current_period(now: datetime | None = None) -> Period:
    now = now or datetime.now(timezone.utc)
    first = date(now.year, now.month, 1)
    following = date(now.year + (now.month == 12), now.month % 12 + 1, 1)

    def moment(day: date) -> str:
        return datetime(day.year, day.month, day.day, tzinfo=timezone.utc).isoformat(
            timespec="seconds"
        )

    return Period(
        key=f"{now.year:04d}-{now.month:02d}",
        start=moment(first),
        first_day=first.isoformat(),
        last_day=(following - timedelta(days=1)).isoformat(),
        next_start=moment(following),
    )


@dataclass(frozen=True, slots=True)
class Budget:
    """Where a project stands in its month. `limit_rub` None means no limit."""

    project_id: str
    limit_rub: float | None
    spent_rub: float
    period: Period

    @property
    def exhausted(self) -> bool:
        # At the limit counts as spent: `spent >= limit` is also what makes a
        # limit of zero mean «только бесплатные модели».
        return self.limit_rub is not None and self.spent_rub >= self.limit_rub

    @property
    def left_rub(self) -> float | None:
        if self.limit_rub is None:
            return None
        return max(self.limit_rub - self.spent_rub, 0.0)

    def as_dict(self) -> dict[str, Any]:
        return {
            "limit_rub": self.limit_rub,
            "spent_rub": round(self.spent_rub, 4),
            "limit_left_rub": None if self.left_rub is None else round(self.left_rub, 4),
            "period_start": self.period.first_day,
            "period_end": self.period.last_day,
        }


class LimitWatch:
    def __init__(self, db: Database, notifier: "Notifier | None" = None) -> None:
        self._db = db
        self._notifier = notifier

    async def budget(
        self, project_id: str, limit_rub: float | None, now: datetime | None = None
    ) -> Budget:
        period = current_period(now)
        spent = await self._db.project_spend_rub(project_id, period.start)
        return Budget(project_id, limit_rub, spent, period)

    async def budget_of(self, project: ProjectRecord) -> Budget:
        return await self.budget(project.id, project.limit_rub)

    async def after_spend(self, project_id: str) -> list[int]:
        """Tell about every threshold the month's spend has newly crossed.

        Called after a priced row is written. Returns the thresholds told
        about, for the tests. Never raises: the run it follows has already
        succeeded and been paid for.
        """
        try:
            return await self._after_spend(project_id)
        except Exception:  # pragma: no cover - a letter must never fail a run
            logger.warning("Limit thresholds of %s were not checked", project_id, exc_info=True)
            return []

    async def _after_spend(self, project_id: str) -> list[int]:
        project = await self._db.get_project(project_id)
        # No limit, nothing to cross. A limit of zero has no share to take of:
        # every paid model is refused before it can spend anything.
        if project is None or not project.limit_rub:
            return []
        thresholds = parse_thresholds(project.alert_thresholds)
        if not thresholds:
            return []
        budget = await self.budget_of(project)
        told: list[int] = []
        for threshold in thresholds:
            if budget.spent_rub < project.limit_rub * threshold / 100:
                continue
            first_time = await self._db.record_project_alert(
                project.id, budget.period.key, threshold, project.limit_rub, budget.spent_rub
            )
            if first_time:
                told.append(threshold)
        if told and self._notifier is not None:
            # One message for the highest: a single request that jumps from 70
            # to 105 per cent crossed both, and two letters a second apart
            # saying 80 and 100 would only make the reader sort them.
            self._notifier.limit_threshold(project, max(told), budget)
        return told
