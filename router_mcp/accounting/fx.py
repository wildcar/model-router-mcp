"""The dollar in roubles: where the rate comes from and which one a day gets.

Limits are counted in roubles (ADR-0011, wave D) and most providers price in
dollars, so every priced request is booked in both, at the rate of its day.
The rate is the Central Bank's official one, read from its public daily feed;
an operator can type a value when the feed cannot be reached, and an
installation that must not call out at all runs with `FX_SOURCE=off` and types
every one.

Nothing here raises into a request. A run that finds no rate is booked without
its second figure, and «Обзор» says a rate is missing.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any
from xml.etree import ElementTree

import httpx

from router_mcp.domain.errors import BadRequest, ProviderUnavailable
from router_mcp.storage.database import Database

logger = logging.getLogger(__name__)

SOURCES = ("cbr", "off")
# A rate older than this is still used and is said to be old: the feed skips
# weekends and holidays, so two or three days are normal and a week is not.
STALE_AFTER_DAYS = 5


@dataclass(frozen=True, slots=True)
class FxRate:
    date: str          # the day the rate is set for, YYYY-MM-DD
    usd_rub: float
    source: str        # "cbr" | "manual"
    fetched_at: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "date": self.date,
            "usd_rub": self.usd_rub,
            "source": self.source,
            "fetched_at": self.fetched_at,
        }


def _rate(row: dict[str, Any]) -> FxRate:
    return FxRate(
        date=row["date"], usd_rub=float(row["usd_rub"]), source=row["source"],
        fetched_at=row.get("fetched_at"),
    )


def parse_cbr(payload: bytes) -> tuple[str, float]:
    """`(date, roubles per dollar)` out of the Central Bank's daily XML.

    The document is windows-1251 and says so in its declaration, which the
    parser honours. The date is the one the rates are set for, `DD.MM.YYYY`;
    a value is written with a decimal comma and is per `Nominal` units.
    """
    try:
        root = ElementTree.fromstring(payload)
    except ElementTree.ParseError as exc:
        raise ValueError(f"not XML: {exc}") from exc
    try:
        day = datetime.strptime(root.attrib["Date"], "%d.%m.%Y").date().isoformat()
    except (KeyError, ValueError) as exc:
        raise ValueError("no date on the document") from exc
    for item in root.iter("Valute"):
        if (item.findtext("CharCode") or "").strip() != "USD":
            continue
        try:
            value = float((item.findtext("Value") or "").replace(",", "."))
            nominal = float((item.findtext("Nominal") or "1").replace(",", "."))
        except ValueError as exc:
            raise ValueError("the dollar's value is not a number") from exc
        rate = value / nominal if nominal else 0.0
        if not math.isfinite(rate) or rate <= 0:
            raise ValueError(f"the dollar's value is {rate!r}")
        return day, rate
    raise ValueError("no USD in the document")


class FxRates:
    def __init__(
        self,
        db: Database,
        *,
        source: str = "cbr",
        url: str = "https://www.cbr.ru/scripts/XML_daily.asp",
        timeout_seconds: float = 15.0,
        # Tests answer for the bank; production leaves it alone.
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._db = db
        # Anything that is not plainly `cbr` stays silent: the settings refuse
        # an unknown word, and this is the same answer for a caller that
        # bypassed them.
        self.source = "cbr" if source == "cbr" else "off"
        self._url = url
        self._timeout = timeout_seconds
        self._transport = transport
        # Why the last read failed, for the console; cleared by a good one.
        self._last_error: str | None = None
        self._last_error_at: str | None = None

    @property
    def fetches(self) -> bool:
        return self.source == "cbr"

    async def rate_on(self, day: date | None = None) -> FxRate | None:
        """The rate a request made on `day` (today by default) is booked at."""
        day = day or datetime.now(timezone.utc).date()
        row = await self._db.get_fx_rate(day.isoformat())
        return _rate(row) if row is not None else None

    async def refresh(self) -> FxRate:
        """Read the feed now and store what it says. Raises when it cannot."""
        if not self.fetches:
            raise BadRequest(
                "Курс не запрашивается: FX_SOURCE=off. Задайте значение вручную "
                "или включите FX_SOURCE=cbr"
            )
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport,
                # The bank's server refuses a request with no User-Agent.
                headers={"User-Agent": "model-router-mcp"},
                follow_redirects=True,
            ) as client:
                response = await client.get(self._url)
                response.raise_for_status()
                day, usd_rub = parse_cbr(response.content)
        except (httpx.HTTPError, ValueError) as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"[:300]
            self._last_error_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            raise ProviderUnavailable(
                f"Курс Банка России получить не удалось: {self._last_error}"
            ) from exc
        self._last_error = self._last_error_at = None
        return _rate(await self._db.put_fx_rate(day, usd_rub, "cbr"))

    async def refresh_quietly(self) -> FxRate | None:
        """The timer's call: a failed read is a line in the log, nothing more."""
        if not self.fetches:
            return None
        try:
            rate = await self.refresh()
        except Exception as exc:
            logger.warning("FX refresh failed: %s", exc)
            return None
        logger.info("FX rate: %.4f RUB per USD for %s", rate.usd_rub, rate.date)
        return rate

    async def set_manual(self, usd_rub: Any, day: str | None = None) -> FxRate:
        try:
            value = float(usd_rub)
        except (TypeError, ValueError) as exc:
            raise BadRequest("Курс задаётся числом: рублей за доллар") from exc
        # Wide on purpose: the bounds catch a slipped decimal point or a rate
        # typed the other way round, they are not a forecast.
        if not math.isfinite(value) or not 1 <= value <= 10000:
            raise BadRequest("Курс: от 1 до 10000 рублей за доллар")
        if day is None:
            day = datetime.now(timezone.utc).date().isoformat()
        else:
            try:
                day = date.fromisoformat(str(day).strip()).isoformat()
            except ValueError as exc:
                raise BadRequest("Дата курса: ГГГГ-ММ-ДД") from exc
        return _rate(await self._db.put_fx_rate(day, value, "manual"))

    async def describe(self) -> dict[str, Any]:
        """What the console shows: the rate in force, how old, what went wrong."""
        today = datetime.now(timezone.utc).date()
        current = await self.rate_on(today)
        # Never negative: late in the UTC day the bank has already published
        # the rate for a date that, in UTC, is still tomorrow.
        age = (
            max((today - date.fromisoformat(current.date)).days, 0)
            if current is not None
            else None
        )
        return {
            "source": self.source,
            "current": current.as_dict() if current is not None else None,
            "age_days": age,
            "stale": age is not None and age > STALE_AFTER_DAYS,
            "last_error": self._last_error,
            "last_error_at": self._last_error_at,
            "rates": await self._db.list_fx_rates(30),
        }
