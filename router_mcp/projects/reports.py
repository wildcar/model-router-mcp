"""A project's summary by mail: what it asked for and what it cost, once a day
or once a week (requirement 55).

The operator chooses the pace on the project's card and the letter goes to the
project's contact address. The period is the last finished one, a calendar day
or a Monday-to-Sunday week, in UTC like the month a limit is counted in.
Letters go out from `SEND_FROM_HOUR_UTC`, so that they arrive in the morning
and not in the middle of the night.

What was sent is a row in `project_reports`, so a restart neither repeats a
letter nor loses one: whatever is due and not marked as sent is sent by the
next turn of the timer in `app.py`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from router_mcp.projects.limits import Budget, LimitWatch
from router_mcp.storage.database import Database
from router_mcp.storage.projects import ProjectRecord

if TYPE_CHECKING:
    from router_mcp.notify.service import Notifier

logger = logging.getLogger(__name__)

SEND_FROM_HOUR_UTC = 6
# A mail server that is down for the morning is retried; an address that does
# not exist is not written to all day.
MAX_ATTEMPTS = 5
RETRY_AFTER = timedelta(hours=1)
# A letter is read, not searched: the busiest models by name, the rest as one line.
MODELS_SHOWN = 15
ERRORS_SHOWN = 5


@dataclass(frozen=True, slots=True)
class ReportPeriod:
    every: str       # "day" | "week"
    first_day: date
    last_day: date   # inclusive

    @property
    def start(self) -> str:
        return _moment(self.first_day)

    @property
    def end(self) -> str:
        """The first moment after the period."""
        return _moment(self.last_day + timedelta(days=1))

    @property
    def words(self) -> str:
        if self.every == "day":
            return f"за {self.first_day:%d.%m.%Y}"
        return f"за неделю {self.first_day:%d.%m.%Y}–{self.last_day:%d.%m.%Y}"


def _moment(day: date) -> str:
    # As `request_logs.created_at` is written: the two are compared as text.
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc).isoformat(
        timespec="seconds"
    )


def last_period(every: str, now: datetime) -> ReportPeriod:
    """The latest period whose letter may already go out at `now`."""
    today = (now.astimezone(timezone.utc) - timedelta(hours=SEND_FROM_HOUR_UTC)).date()
    if every == "week":
        monday = today - timedelta(days=today.weekday())
        return ReportPeriod(every, monday - timedelta(days=7), monday - timedelta(days=1))
    yesterday = today - timedelta(days=1)
    return ReportPeriod(every, yesterday, yesterday)


def _count(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def _money(value: float) -> str:
    from router_mcp.notify.service import _rub

    return "меньше 0,01 ₽" if 0 < value < 0.005 else _rub(value)


def render_report(
    project: ProjectRecord,
    period: ReportPeriod,
    summary: dict[str, Any],
    budget: Budget,
    service_name: str,
) -> tuple[str, list[str]]:
    """The letter. Like the one about a limit, it names no address of the
    console and nothing about the installation beyond its name."""
    subject = f"[{service_name}] проект {project.id}: сводка {period.words}"
    lines = [f"Проект «{project.name}» ({project.id}), сводка {period.words}.", ""]
    if not summary["requests"]:
        lines.append("Запросов не было.")
    else:
        lines += [
            f"Запросов: {_count(summary['requests'])}, из них с ошибкой: "
            f"{_count(summary['failed'])}.",
            f"Токенов: {_count(summary['tokens'])}.",
            f"Расход: {_money(summary['cost_rub'])}",
        ]
        if summary["uncounted"]:
            lines.append(
                f"Без стоимости: {_count(summary['uncounted'])}. Это запросы к моделям "
                "по подписке или к моделям, цена которых роутеру неизвестна."
            )
        lines += ["", "По моделям:"]
        shown = summary["models"][:MODELS_SHOWN]
        for row in shown:
            failed = f", ошибок: {_count(row['failed'])}" if row["failed"] else ""
            lines.append(
                f"- {row['model_id'] or 'модель не выбрана'}: запросов: "
                f"{_count(row['requests'])}{failed}, токенов: {_count(row['tokens'])}, "
                f"{_money(row['cost_rub'])}"
            )
        rest = summary["models"][MODELS_SHOWN:]
        if rest:
            lines.append(
                f"- остальные ({len(rest)}): запросов: "
                f"{_count(sum(r['requests'] for r in rest))}, "
                f"{_money(sum(r['cost_rub'] for r in rest))}"
            )
        if summary["errors"]:
            lines += ["", "Частые ошибки:"]
            lines += [
                f"- {row['code']}: {_count(row['requests'])}"
                for row in summary["errors"][:ERRORS_SHOWN]
            ]
    lines.append("")
    if budget.limit_rub is None:
        lines.append(f"С начала месяца потрачено {_money(budget.spent_rub)}")
    else:
        lines.append(
            f"С начала месяца потрачено {_money(budget.spent_rub)} "
            f"из {_money(budget.limit_rub)}"
        )
    lines.append(
        "Дни считаются по UTC. Изменить частоту сводки или отключить её может "
        "администратор сервиса."
    )
    return subject, lines


class ReportService:
    def __init__(self, db: Database, limits: LimitWatch, notifier: "Notifier") -> None:
        self._db = db
        self._limits = limits
        self._notifier = notifier

    async def send_due(self, now: datetime | None = None) -> list[str]:
        """Send every letter whose time has come. Returns the projects written
        to. One project's failure does not stop the next."""
        if not self._notifier.writes_letters:
            return []
        now = now or datetime.now(timezone.utc)
        sent: list[str] = []
        for project in await self._db.list_report_projects():
            try:
                if await self._send(project, now):
                    sent.append(project.id)
            except Exception:  # the next project still gets its letter
                logger.warning("Summary of project %s failed", project.id, exc_info=True)
        return sent

    async def _send(self, project: ProjectRecord, now: datetime) -> bool:
        assert project.report_every and project.contact_email
        period = last_period(project.report_every, now)
        if project.created_at >= period.end:
            return False
        done = await self._db.get_project_report(
            project.id, period.every, period.first_day.isoformat()
        )
        if done is not None and (
            done["sent_at"]
            or done["attempts"] >= MAX_ATTEMPTS
            or now - datetime.fromisoformat(done["attempted_at"]) < RETRY_AFTER
        ):
            return False
        summary = await self._db.project_report_summary(project.id, period.start, period.end)
        if not summary["requests"] and project.problem(now) is not None:
            # Suspended, closed or expired, and silent: nothing to tell.
            return False
        subject, lines = render_report(
            project, period, summary, await self._limits.budget_of(project),
            self._notifier.service_name,
        )
        error = None
        try:
            await self._notifier.send_letter(project.contact_email, subject, lines)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"[:300]
            logger.warning("Summary letter to project %s failed: %s", project.id, exc)
        await self._db.record_project_report(
            project.id, period.every, period.first_day.isoformat(),
            at=now.astimezone(timezone.utc).isoformat(timespec="seconds"), error=error,
        )
        return error is None
