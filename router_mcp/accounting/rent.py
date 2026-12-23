"""Rent: a provider paid by the month, divided over the projects that used it
(ADR-0011, wave G).

A rented server and a ChatGPT subscription cost the same whether they answered
once or a million times, so a request to one has no price. The month has. Its
router part is divided between projects in proportion to what they took, and
the division is final once the month is closed.

None of it counts against a project's limit: the figure moves when a neighbour
works more, which is not something a project can budget.
"""

from __future__ import annotations

import logging
import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

from router_mcp.accounting.fx import FxRates
from router_mcp.domain.errors import BadRequest, NotFound
from router_mcp.projects.limits import Period, current_period
from router_mcp.storage.database import Database
from router_mcp.storage.rent import UNIT_SQL

logger = logging.getLogger(__name__)

BASES = tuple(UNIT_SQL)
CURRENCIES = ("USD", "RUB")
# A run that began before midnight is still being written after it.
CLOSE_AFTER = timedelta(hours=3)

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _bad(message: str, param: str) -> BadRequest:
    return BadRequest(message, hint={"kind": "bad_param", "param": param})


def parse_month(value: Any, param: str = "month") -> str:
    if not isinstance(value, str) or not _MONTH_RE.match(value):
        raise _bad("Месяц записывается как ГГГГ-ММ, например 2026-12", param)
    return value


def period_of(month: str) -> Period:
    return current_period(datetime(int(month[:4]), int(month[5:]), 1, tzinfo=timezone.utc))


def _next(month: str) -> str:
    return period_of(month).next_start[:7]


def _starts(rent: dict[str, Any]) -> str:
    return rent["period_start"] or rent["created_at"][:7]


def _covers(rent: dict[str, Any], month: str) -> bool:
    return _starts(rent) <= month and (not rent["period_end"] or month <= rent["period_end"])


def divide(amount_rub: float | None, units: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Split `amount_rub` in proportion to `units`, to the kopeck.

    The parts are rounded down and the kopecks left over go to the largest
    remainders, so the parts always add up to the whole.
    """
    total = sum(u["units"] or 0 for u in units)
    out = [
        {
            "project_id": u["project_id"], "requests": u["requests"],
            "units": float(u["units"] or 0),
            "share": (u["units"] or 0) / total if total else 0.0,
            "amount_rub": None if amount_rub is None else 0.0,
        }
        for u in units
    ]
    if amount_rub is None or not total:
        return out
    kopecks = round(amount_rub * 100)
    exact = [kopecks * item["share"] for item in out]
    parts = [math.floor(value) for value in exact]
    order = sorted(range(len(out)), key=lambda i: parts[i] - exact[i])
    for i in order[: kopecks - sum(parts)]:
        parts[i] += 1
    for item, part in zip(out, parts):
        item["amount_rub"] = part / 100
    return out


class RentService:
    def __init__(self, db: Database, fx: FxRates) -> None:
        self._db = db
        self._fx = fx

    # --- the payments -------------------------------------------------------
    async def _fields(self, sent: dict[str, Any], old: dict[str, Any] | None) -> dict[str, Any]:
        """The columns to write out of what the operator sent."""
        out: dict[str, Any] = {}
        if "provider_id" in sent:
            provider = str(sent["provider_id"] or "").strip()
            if await self._db.get_service_provider(provider) is None:
                raise _bad(f"Нет подключения {provider!r}", "provider_id")
            out["service_provider_id"] = provider
        if "name" in sent:
            name = str(sent["name"] or "").strip()[:200]
            if not name:
                raise _bad("Назовите платёж: по этому имени его узнают в отчёте", "name")
            out["name"] = name
        if "monthly_cost" in sent:
            cost = sent["monthly_cost"]
            if cost is None or not math.isfinite(cost) or cost <= 0:
                raise _bad("Сумма в месяц должна быть больше нуля", "monthly_cost")
            out["monthly_cost"] = float(cost)
        if "currency" in sent:
            if sent["currency"] not in CURRENCIES:
                raise _bad("Валюта: USD или RUB", "currency")
            out["currency"] = sent["currency"]
        if "basis" in sent:
            if sent["basis"] not in BASES:
                raise _bad(f"Делить можно по: {', '.join(BASES)}", "basis")
            out["allocation_basis"] = sent["basis"]
        if "router_share" in sent:
            share = sent["router_share"]
            if share is None or not 0 < share <= 1:
                raise _bad("Доля роутера больше 0 и не больше 1", "router_share")
            out["router_share"] = float(share)
        if "first_month" in sent:
            out["period_start"] = parse_month(sent["first_month"], "first_month")
        if "last_month" in sent:
            last = sent["last_month"]
            out["period_end"] = None if last in (None, "") else parse_month(last, "last_month")
        merged = (old or {}) | out
        if merged.get("period_end") and merged["period_end"] < _starts(merged):
            raise _bad("Последний месяц раньше первого", "last_month")
        return out

    async def add(self, sent: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
        for name, words in (
            ("provider_id", "подключение"), ("name", "название"), ("monthly_cost", "сумму"),
        ):
            if sent.get(name) in (None, ""):
                raise _bad(f"Укажите {words}", name)
        sent = {"first_month": current_period(now).key} | sent
        return self._card(await self._require(await self._db.add_rent(
            await self._fields(sent, None)
        )))

    async def change(self, rent_id: int, sent: dict[str, Any]) -> dict[str, Any]:
        old = await self._require(rent_id)
        fields = await self._fields(sent, old)
        if not fields:
            raise BadRequest("Nothing to update")
        await self._db.update_rent(rent_id, fields)
        return self._card(await self._require(rent_id))

    async def delete(self, rent_id: int) -> None:
        await self._require(rent_id)
        if await self._db.rent_closings(rent_id=rent_id):
            raise BadRequest(
                "У платежа есть закрытые месяцы. Не удаляйте его, а укажите последний месяц",
                hint={"kind": "bad_param", "param": "last_month"},
            )
        await self._db.delete_rent(rent_id)

    async def _require(self, rent_id: int) -> dict[str, Any]:
        rent = await self._db.get_rent(rent_id)
        if rent is None:
            raise NotFound(f"Нет платежа {rent_id}")
        return rent

    @staticmethod
    def _card(rent: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": rent["id"], "provider_id": rent["service_provider_id"], "name": rent["name"],
            "monthly_cost": rent["monthly_cost"], "currency": rent["currency"],
            "basis": rent["allocation_basis"], "router_share": rent["router_share"],
            "first_month": _starts(rent), "last_month": rent["period_end"],
        }

    # --- a month --------------------------------------------------------------
    async def _count(
        self, rent: dict[str, Any], month: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
        """The month as it stands in the journal: the sum, the parts, and how
        many requests the basis could not weigh."""
        period = period_of(month)
        rate = None
        if rent["currency"] == "USD":
            today = datetime.now(timezone.utc).date()
            rate = await self._fx.rate_on(min(today, date.fromisoformat(period.last_day)))
        factor = 1.0 if rent["currency"] == "RUB" else (rate.usd_rub if rate else None)
        amount = (
            None if factor is None
            else round(rent["monthly_cost"] * rent["router_share"] * factor, 2)
        )
        units = await self._db.rent_units(
            rent["service_provider_id"], period.start, period.next_start,
            rent["allocation_basis"],
        )
        sums = {
            "fx_rate": rate.usd_rub if rate else None, "fx_date": rate.date if rate else None,
            "amount_rub": amount,
        }
        return sums, divide(amount, units), sum(u["blank"] for u in units)

    async def describe(self, month: str | None = None, now: datetime | None = None) -> dict[str, Any]:
        """One month: every payment that covers it and who took what."""
        this_month = current_period(now).key
        month = parse_month(month) if month else this_month
        names = {p["id"]: p["name"] for p in await self._db.list_projects()}
        rents = await self._db.list_rents()
        closed = {c["subscription_id"]: c for c in await self._db.rent_closings(month=month)}
        items: list[dict[str, Any]] = []
        for rent_id, closing in closed.items():
            items.append(self._month_item(
                closing | {"id": rent_id, "period_start": None, "period_end": None,
                           "created_at": month},
                closing, await self._db.rent_allocations(rent_id, month), names,
                closed_at=closing["closed_at"], blank=0,
            ))
        for rent in rents:
            if rent["id"] in closed or not _covers(rent, month) or month > this_month:
                continue
            sums, parts, blank = await self._count(rent, month)
            items.append(self._month_item(rent, sums, parts, names, closed_at=None, blank=blank))
        items.sort(key=lambda item: item["id"])
        first = min([_starts(r) for r in rents if _starts(r) <= this_month]
                    + [c["month"] for c in await self._db.rent_closings()], default=this_month)
        months = [first]
        while months[-1] < this_month:
            months.append(_next(months[-1]))
        projects: dict[str, float] = {}
        for item in items:
            for part in item["projects"]:
                projects[part["project_id"]] = (
                    projects.get(part["project_id"], 0.0) + (part["amount_rub"] or 0.0)
                )
        return {
            "month": month,
            "current": month == this_month,
            "months": months[::-1],
            "payments": [self._card(r) for r in rents],
            "items": items,
            "by_project": [
                {"project_id": key, "name": names.get(key, key), "amount_rub": round(value, 2)}
                for key, value in sorted(projects.items(), key=lambda kv: (-kv[1], kv[0]))
            ],
            "bases": list(BASES),
        }

    def _month_item(
        self, rent: dict[str, Any], sums: dict[str, Any], parts: list[dict[str, Any]],
        names: dict[str, str], *, closed_at: str | None, blank: int,
    ) -> dict[str, Any]:
        given = sum(p["amount_rub"] or 0 for p in parts)
        amount = sums["amount_rub"]
        card = self._card(rent)
        # The payment's own span is on its card; a closed month is one month.
        card.pop("first_month"), card.pop("last_month")
        return card | {
            "fx_rate": sums["fx_rate"], "fx_date": sums["fx_date"], "amount_rub": amount,
            # Nobody used it, so nobody pays: the sum stays with the owner.
            "unallocated_rub": None if amount is None else round(amount - given, 2),
            "closed_at": closed_at,
            "requests_without_units": blank,
            "projects": [p | {"name": names.get(p["project_id"], p["project_id"])} for p in parts],
        }

    # --- the close --------------------------------------------------------------
    async def _close(self, rent: dict[str, Any], month: str, by: str | None) -> bool:
        sums, parts, _ = await self._count(rent, month)
        if sums["amount_rub"] is None:
            return False
        await self._db.put_rent_closing(
            {
                "subscription_id": rent["id"], "month": month,
                "service_provider_id": rent["service_provider_id"], "name": rent["name"],
                "monthly_cost": rent["monthly_cost"], "currency": rent["currency"],
                "router_share": rent["router_share"],
                "allocation_basis": rent["allocation_basis"], **sums, "closed_by": by,
            },
            parts,
        )
        logger.info("Rent %s closed for %s: %.2f RUB", rent["id"], month, sums["amount_rub"])
        return True

    async def close_due(self, now: datetime | None = None) -> list[tuple[int, str]]:
        """Close every finished month that is not closed yet. The timer's call:
        what is closed stays as it was, whatever the payment says today."""
        now = now or datetime.now(timezone.utc)
        open_month = current_period(now - CLOSE_AFTER).key
        done: list[tuple[int, str]] = []
        for rent in await self._db.list_rents():
            closed = {c["month"] for c in await self._db.rent_closings(rent_id=rent["id"])}
            month = _starts(rent)
            while month < open_month and _covers(rent, month):
                if month not in closed:
                    if not await self._close(rent, month, None):
                        logger.warning(
                            "Rent %s: %s is not closed, no rate for USD", rent["id"], month
                        )
                        break
                    done.append((rent["id"], month))
                month = _next(month)
        return done

    async def close_again(
        self, rent_id: int, month: str, by: str | None, now: datetime | None = None
    ) -> dict[str, Any]:
        """Count a finished month anew, by the payment as it is written today."""
        rent = await self._require(rent_id)
        month = parse_month(month)
        if month >= current_period(now).key:
            raise _bad("Месяц ещё не закончился, закрывать нечего", "month")
        if not _covers(rent, month):
            raise _bad("Платёж не действовал в этом месяце", "month")
        if not await self._close(rent, month, by):
            raise BadRequest("Нет курса доллара: задайте его на странице «Подключения»")
        return await self.describe(month, now)
