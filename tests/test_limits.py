"""Roubles and the monthly limit (ADR-0011, wave D).

Four layers, as elsewhere. The arithmetic is pure: a factor, a currency, a
rate. The rate service is driven against a fake of the Central Bank's feed.
The limit is driven through `ModelRouter` with a caller set, because that is
where a request is refused. And the fields an operator types go through the
real app, down to a 402 on a project's token.
"""

from __future__ import annotations

import contextlib
import sqlite3
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from router_mcp.accounting.cost import compute_cost, settle
from router_mcp.accounting.fx import FxRates, parse_cbr
from router_mcp.adapters.base import ProviderAdapter
from router_mcp.blobs.store import BlobStore
from router_mcp.domain.caller import Caller, reset_caller, set_caller
from router_mcp.domain.errors import (
    BadRequest,
    LimitExceeded,
    ModelUnavailable,
    ProviderUnavailable,
)
from router_mcp.domain.messages import FallbackPolicy, RouterRequest, RouterResponse, Usage
from router_mcp.domain.modality import Modality
from router_mcp.domain.task import Task
from router_mcp.notify.email import EmailChannel
from router_mcp.notify.service import LIMIT_THRESHOLD, Notifier
from router_mcp.projects.limits import LimitWatch, current_period
from router_mcp.registry.models import RegistryModel
from router_mcp.registry.service import RegistryService
from router_mcp.config import Settings
from router_mcp.routing.router import ModelRouter, _costless
from router_mcp.runtime import get_core
from router_mcp.storage.database import Database

TODAY = datetime.now(timezone.utc).date().isoformat()
USAGE = Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15)


def _model(model_id: str, price: float, provider: str, **fields) -> RegistryModel:
    fields.setdefault("price_source_kind", "manual")
    return RegistryModel(
        service_provider_id=provider, model_provider=provider, model_id=model_id,
        display_name=model_id, modalities=(Modality.CHAT,), tier="cheap",
        prompt_price=price, completion_price=price, source="manual", **fields,
    )


# --- the arithmetic ---------------------------------------------------------


def test_a_rows_factor_turns_the_reported_sum_into_the_debit():
    """BotHub's first measured line: 0.0000976 upstream dollars, 0.0059 roubles."""
    row = _model("gpt-4.1-mini", 0.0, "bothub", price_source_kind="unknown", cost_factor=60.4)
    cost = compute_cost(
        row, Modality.CHAT, USAGE, override_usd=0.0000976, estimated=True,
        reported=0.0000976, currency="RUB", provider_factor=100.0,
    )
    assert cost.cost_source == "provider" and cost.currency == "RUB"
    assert cost.pricing_mode == "provider_factor"
    assert cost.cost_usd == pytest.approx(0.0000976 * 60.4)
    assert cost.breakdown[0]["rate"] == 60.4 and cost.breakdown[0]["units"] == 0.0000976


def test_the_connections_factor_is_a_fallback_and_an_estimate():
    row = _model("deepseek-chat", 0.0, "bothub", price_source_kind="unknown")
    cost = compute_cost(
        row, Modality.CHAT, USAGE, override_usd=0.00007, estimated=True,
        reported=0.00007, currency="RUB", provider_factor=151.0,
    )
    assert cost.cost_source == "estimated"
    assert cost.cost_usd == pytest.approx(0.00007 * 151.0)


def test_a_confirmed_price_outranks_the_connections_factor_but_not_the_rows_own():
    priced = _model("typed", 0.002, "bothub")  # roubles per token, typed by hand
    by_price = compute_cost(
        priced, Modality.CHAT, USAGE, reported=0.0001, currency="RUB", provider_factor=151.0,
    )
    assert by_price.cost_source == "computed"
    assert by_price.cost_usd == pytest.approx(15 * 0.002)

    priced.cost_factor = 60.0
    by_factor = compute_cost(
        priced, Modality.CHAT, USAGE, reported=0.0001, currency="RUB", provider_factor=151.0,
    )
    assert by_factor.cost_source == "provider"
    assert by_factor.cost_usd == pytest.approx(0.006)


def test_a_rouble_gateway_with_no_factor_is_unpriced_and_a_dollar_one_keeps_its_estimate():
    row = _model("nobody-measured", 0.0, "gw", price_source_kind="unknown")
    rouble = compute_cost(
        row, Modality.CHAT, USAGE, override_usd=0.0001, estimated=True,
        reported=0.0001, currency="RUB",
    )
    assert (rouble.cost_usd, rouble.cost_source) == (0.0, "unpriced")
    # Wave B's rule, untouched: the upstream price as it came, marked a guess.
    dollar = compute_cost(
        row, Modality.CHAT, USAGE, override_usd=0.0001, estimated=True, reported=0.0001,
    )
    assert (dollar.cost_usd, dollar.cost_source) == (0.0001, "estimated")


def test_a_run_is_stated_in_both_currencies_at_the_days_rate():
    dollar = settle(compute_cost(_model("m", 0.001, "or"), Modality.CHAT, USAGE), 80.0, TODAY)
    assert dollar.cost_usd == pytest.approx(0.015) and dollar.cost_rub == pytest.approx(1.2)
    assert (dollar.fx_rate, dollar.fx_date, dollar.currency) == (80.0, TODAY, "USD")

    rouble = settle(
        compute_cost(_model("m", 0.1, "bh"), Modality.CHAT, USAGE, currency="RUB"), 80.0, TODAY
    )
    assert rouble.cost_rub == pytest.approx(1.5) and rouble.native == pytest.approx(1.5)
    assert rouble.cost_usd == pytest.approx(1.5 / 80)


def test_without_a_rate_nothing_is_invented():
    dollar = settle(compute_cost(_model("m", 0.001, "or"), Modality.CHAT, USAGE), None)
    assert dollar.cost_usd == pytest.approx(0.015) and dollar.cost_rub is None
    rouble = settle(
        compute_cost(_model("m", 0.1, "bh"), Modality.CHAT, USAGE, currency="RUB"), None
    )
    assert rouble.cost_rub == pytest.approx(1.5) and rouble.cost_usd == 0.0
    # A gap is not zero roubles.
    unpriced = settle(
        compute_cost(
            _model("m", 0.0, "bh", price_source_kind="unknown"), Modality.CHAT, USAGE,
            currency="RUB",
        ),
        80.0, TODAY,
    )
    assert unpriced.cost_source == "unpriced" and unpriced.cost_rub is None


# --- the rate ---------------------------------------------------------------

CBR = (
    '<?xml version="1.0" encoding="windows-1251"?>'
    '<ValCurs Date="02.12.2026" name="Foreign Currency Market">'
    '<Valute ID="R01060"><CharCode>AMD</CharCode><Nominal>100</Nominal>'
    "<Name>Армянских драмов</Name><Value>20,5000</Value></Valute>"
    '<Valute ID="R01235"><CharCode>USD</CharCode><Nominal>1</Nominal>'
    "<Name>Доллар США</Name><Value>78,2345</Value></Valute>"
    "</ValCurs>"
).encode("windows-1251")


def test_the_banks_document_is_read_with_its_comma_and_its_own_date():
    assert parse_cbr(CBR) == ("2026-12-02", 78.2345)
    with pytest.raises(ValueError):
        parse_cbr(b"<html>maintenance</html>")
    with pytest.raises(ValueError):
        parse_cbr(CBR.replace(b"USD", b"XXX"))


@pytest.mark.asyncio
async def test_a_read_is_stored_and_a_failed_one_keeps_the_last_rate(tmp_path):
    db = Database(str(tmp_path / "fx.db"))
    await db.init()
    answers = [httpx.Response(200, content=CBR), httpx.Response(503, text="down")]
    fx = FxRates(db, transport=httpx.MockTransport(lambda request: answers.pop(0)))

    assert await fx.rate_on() is None
    rate = await fx.refresh()
    assert (rate.date, rate.usd_rub, rate.source) == ("2026-12-02", 78.2345, "cbr")

    with pytest.raises(ProviderUnavailable):
        await fx.refresh()
    state = await fx.describe()
    assert state["current"]["usd_rub"] == 78.2345 and "503" in state["last_error"]
    await db.close()


@pytest.mark.asyncio
async def test_a_day_is_priced_at_the_latest_rate_not_after_it(tmp_path):
    db = Database(str(tmp_path / "fx.db"))
    await db.init()
    fx = FxRates(db, source="off")
    await fx.set_manual(80, "2026-12-01")
    await fx.set_manual(82, "2026-12-04")
    day = datetime(2026, 12, 3).date()
    assert (await fx.rate_on(day)).usd_rub == 80
    assert (await fx.rate_on(datetime(2026, 12, 9).date())).usd_rub == 82
    # Only a later one exists: better than no figure at all.
    assert (await fx.rate_on(datetime(2026, 11, 20).date())).usd_rub == 80

    for bad in (0, -5, "abc", 100000):
        with pytest.raises(BadRequest):
            await fx.set_manual(bad)
    with pytest.raises(BadRequest):
        await fx.set_manual(80, "вчера")
    # Switched off means it never calls out, and says so instead of failing.
    with pytest.raises(BadRequest):
        await fx.refresh()
    assert await fx.refresh_quietly() is None
    await db.close()


# --- the limit, through the router -------------------------------------------


class Scripted(ProviderAdapter):
    """Answers every chat; `reported` is the sum it names, as a gateway does."""

    supported_tasks = {Task.TEXT_TO_TEXT}

    def __init__(self, name: str, reported: float | None = None, broken=None):
        self.name = name
        self.reported = reported
        self.broken = broken or {}
        self.calls: list[str] = []

    def is_configured(self) -> bool:
        return True

    async def generate(self, request: RouterRequest, model: RegistryModel) -> RouterResponse:
        self.calls.append(model.model_id)
        if model.model_id in self.broken:
            raise self.broken[model.model_id]
        unpriced = self.reported is not None and not model.price_is_verified
        return RouterResponse(
            task=Task.TEXT_TO_TEXT, provider=self.name, model_id=model.model_id,
            usage=USAGE, text="ok",
            raw_meta={"provider_cost_usd": self.reported},
            cost_override_usd=self.reported if unpriced else None,
            cost_is_estimate=unpriced,
        )


class Told:
    """Stands where the notifier does and remembers what it was handed."""

    def __init__(self) -> None:
        self.failures: list[str] = []
        self.thresholds: list[tuple[str, int, float]] = []

    def failed(self, exc, rec, log_id) -> None:
        self.failures.append(getattr(exc, "code", "?"))

    def limit_threshold(self, project, threshold, budget) -> None:
        self.thresholds.append((project.id, threshold, round(budget.spent_rub, 4)))


# `paid` costs 0.015 dollars a call, 1.2 roubles at 80; `free` is a server of ours.
PAID = ("gateway", "paid")
FREE = ("inside", "free")


async def _installation(tmp_path, *, rate: float | None = 80.0, **gateway):
    db = Database(str(tmp_path / "limits.db"))
    await db.init()
    adapters = {
        "inside": Scripted("inside"),
        "gateway": Scripted("gateway", reported=gateway.pop("reported", None)),
    }
    await db.upsert_service_provider("inside", "Inside", "x", None, perimeter="internal")
    await db.create_provider_row("gateway", "Gateway", "https://g.test/v1", "external", **gateway)
    await db.upsert_registry_model(_model("paid", 0.001, "gateway"))
    await db.upsert_registry_model(_model("free", 0.0, "inside"))
    if rate:
        await db.put_fx_rate(TODAY, rate, "manual")
    told = Told()
    router = ModelRouter(
        db, RegistryService(db, adapters={}), adapters, BlobStore(str(tmp_path / "b")),
        notifier=told,
    )
    return db, router, adapters, told


async def _project(db: Database, project_id: str, limit: float | None, pairs, **fields) -> Caller:
    await db.create_project(project_id, project_id, limit_rub=limit, **fields)
    await db.set_project_models(project_id, list(pairs))
    return Caller(project_id=project_id, name=project_id, limit_rub=limit)


@contextlib.contextmanager
def calling_as(caller: Caller | None):
    marker = set_caller(caller)
    try:
        yield
    finally:
        reset_caller(marker)


def _chat(model_id: str | None = None, **kwargs) -> RouterRequest:
    return RouterRequest(Task.TEXT_TO_TEXT, "u", text="ping", model_id=model_id, **kwargs)


async def _last_row(db: Database) -> dict:
    rows = await db.list_request_logs(limit=1)
    return await db.get_request_log(rows[0]["id"])


@pytest.mark.asyncio
async def test_a_dollar_run_is_booked_in_roubles_too(tmp_path):
    db, router, _adapters, _told = await _installation(tmp_path)
    result = await router.dispatch(_chat("paid"))
    assert result.cost.cost_usd == pytest.approx(0.015)
    assert result.cost.cost_rub == pytest.approx(1.2)
    row = await _last_row(db)
    assert row["cost_rub"] == pytest.approx(1.2) and row["cost_currency"] == "USD"
    assert (row["fx_rate"], row["fx_date"]) == (80.0, TODAY)
    await db.close()


@pytest.mark.asyncio
async def test_a_rouble_gateway_is_booked_through_the_rows_factor(tmp_path):
    db, router, _adapters, _told = await _installation(
        tmp_path, reported=0.0001, currency="RUB", cost_factor=151.0,
    )
    await db.upsert_registry_model(_model("mini", 0.0, "gateway", price_source_kind="unknown"))
    await db.upsert_registry_model(_model("other", 0.0, "gateway", price_source_kind="unknown"))
    await db.update_registry_model("gateway", "mini", {"cost_factor": 60.0})

    own = await router.dispatch(_chat("mini"))
    assert own.cost.cost_source == "provider" and own.cost.currency == "RUB"
    assert own.cost.cost_rub == pytest.approx(0.006)
    assert own.cost.cost_usd == pytest.approx(0.006 / 80)
    row = await _last_row(db)
    # The provider's own dollar figure stays beside what was booked.
    assert row["provider_cost_usd"] == 0.0001 and row["cost_currency"] == "RUB"

    by_default = await router.dispatch(_chat("other"))
    assert by_default.cost.cost_source == "estimated"
    assert by_default.cost.cost_rub == pytest.approx(0.0151)
    await db.close()


@pytest.mark.asyncio
async def test_a_spent_limit_refuses_a_paid_model_before_any_call(tmp_path):
    db, router, adapters, told = await _installation(tmp_path)
    caller = await _project(db, "tight", 1.4, [PAID, FREE])
    with calling_as(caller):
        # 1.2 of 1.4: served, and the next one too, because nothing is reserved.
        await router.dispatch(_chat("paid"))
        await router.dispatch(_chat("paid"))
        with pytest.raises(LimitExceeded) as refused:
            await router.dispatch(_chat("paid"))
    assert adapters["gateway"].calls == ["paid", "paid"]
    error = refused.value
    assert (error.code, error.http_status, error.retriable) == ("limit_exceeded", 402, False)
    period = current_period()
    assert error.hint == {
        "kind": "limit_exceeded", "project": "tight", "limit_rub": 1.4,
        "spent_rub": pytest.approx(2.4), "period_end": period.last_day,
        "resets_at": period.next_start, "see": "get_project",
        "ask": "request_change",
    }
    row = await _last_row(db)
    assert (row["status"], row["error_code"]) == ("error", "limit_exceeded")
    # The operator heard of the limit from the threshold, once; the refusals
    # that follow are not messages.
    assert told.failures == []
    await db.close()


@pytest.mark.asyncio
async def test_a_free_model_keeps_answering_past_the_limit(tmp_path):
    db, router, adapters, _told = await _installation(tmp_path)
    caller = await _project(db, "spent", 1.0, [PAID, FREE])
    with calling_as(caller):
        await router.dispatch(_chat("paid"))
        pinned = await router.dispatch(_chat("free"))
        # Unpinned, the scan ranges over what cannot cost money.
        scanned = await router.dispatch(_chat())
    assert pinned.response.model_id == scanned.response.model_id == "free"
    assert adapters["gateway"].calls == ["paid"]
    await db.close()


def test_free_past_a_limit_means_inside_per_request_and_without_a_factor():
    """The registry's zeros are not the last word on what a run costs."""
    outside = frozenset({"gateway", "claude-cli"})
    assert _costless(_model("local", 0.0, "inside"), outside)
    # An outside provider may name a sum of its own, booked as charged.
    assert not _costless(_model("gratis", 0.0, "gateway"), outside)
    assert not _costless(_model("cli", 0.0, "claude-cli"), outside)
    # A subscription row is amortized whatever its rates say.
    assert not _costless(
        _model("pooled", 0.0, "inside", pricing_mode="amortized_subscription"), outside
    )
    assert not _costless(_model("factored", 0.0, "inside", cost_factor=2.0), outside)
    # Zeros nobody confirmed are a gap, and a typed price is a price.
    assert not _costless(_model("gap", 0.0, "inside", price_source_kind="unknown"), outside)
    assert not _costless(_model("rented", 0.001, "inside"), outside)


def test_a_subscription_is_not_stopped_unless_a_price_was_written_on_the_row():
    outside = frozenset({"codex"})

    def costless(**fields):
        price = fields.pop("price", 0.0)
        return _costless(_model("m", price, "codex", **fields), outside, subscribed=True)

    # The catalog publishes no prices for a subscription: the usual row.
    assert costless(price_source_kind="unknown")
    assert costless()
    # The operator says a run here costs money, and is believed.
    assert not costless(price=0.001)
    assert not costless(cost_factor=2.0)


@pytest.mark.asyncio
async def test_a_subscription_model_answers_past_the_limit(tmp_path):
    db, router, adapters, _told = await _installation(tmp_path)
    adapters["codex"] = Scripted("codex")
    adapters["codex"].on_subscription = True
    await db.upsert_service_provider("codex", "Codex", "x", None)
    await db.upsert_registry_model(_model("gpt", 0.0, "codex", price_source_kind="unknown"))
    caller = await _project(db, "sub", 0.0, [PAID, ("codex", "gpt")])
    with calling_as(caller):
        with pytest.raises(LimitExceeded):
            await router.dispatch(_chat("paid"))
        assert (await router.dispatch(_chat("gpt"))).response.model_id == "gpt"
        # Named by nobody, it is also what is left to choose from.
        assert (await router.dispatch(_chat())).response.model_id == "gpt"
    assert adapters["gateway"].calls == []
    await db.close()


@pytest.mark.asyncio
async def test_a_zero_priced_row_outside_is_not_a_way_past_the_limit(tmp_path):
    db, router, adapters, _told = await _installation(tmp_path)
    await db.upsert_registry_model(_model("gratis", 0.0, "gateway"))
    caller = await _project(db, "sly", 1.0, [PAID, ("gateway", "gratis")])
    with calling_as(caller):
        await router.dispatch(_chat("paid"))
        with pytest.raises(LimitExceeded):
            await router.dispatch(_chat("gratis"))
        with pytest.raises(LimitExceeded):
            await router.dispatch(_chat())
    assert adapters["gateway"].calls == ["paid"]
    await db.close()


@pytest.mark.asyncio
async def test_a_pinned_id_served_free_from_inside_as_well_resolves_to_that_row(tmp_path):
    db, router, adapters, _told = await _installation(tmp_path)
    await db.upsert_registry_model(_model("qwen", 0.001, "gateway"))
    await db.upsert_registry_model(_model("qwen", 0.0, "inside"))
    caller = await _project(db, "twins", 1.0, [("gateway", "qwen"), ("inside", "qwen")])
    with calling_as(caller):
        first = await router.dispatch(_chat("qwen"))
        assert first.response.provider == "gateway"     # first by provider id, as before
        after = await router.dispatch(_chat("qwen"))
        plan = await router.explain(_chat("qwen"))
    assert after.response.provider == "inside"
    assert plan["problem"] is None and plan["will_call"]["provider"] == "inside"
    assert adapters["gateway"].calls == ["qwen"]
    await db.close()


@pytest.mark.asyncio
async def test_a_free_model_that_is_switched_off_is_not_called_a_spent_limit(tmp_path):
    db, router, _adapters, _told = await _installation(tmp_path)
    caller = await _project(db, "off", 1.0, [PAID, FREE])
    with calling_as(caller):
        await router.dispatch(_chat("paid"))
        await db.set_provider_enabled("inside", False)
        with pytest.raises(Exception) as refused:
            await router.dispatch(_chat())
    assert not isinstance(refused.value, LimitExceeded)
    assert "No configured provider" in str(refused.value)
    await db.close()


@pytest.mark.asyncio
async def test_a_sum_booked_through_a_factor_is_not_a_mismatch_to_chase(tmp_path):
    db, router, _adapters, _told = await _installation(
        tmp_path, reported=0.01, cost_factor=1.2,
    )
    await db.upsert_registry_model(_model("marked-up", 0.0, "gateway", price_source_kind="unknown"))
    result = await router.dispatch(_chat("marked-up"))
    assert result.cost.cost_source == "estimated"
    assert result.cost.cost_usd == pytest.approx(0.012)
    row = await _last_row(db)
    assert row["pricing_mode"] == "provider_factor" and row["provider_cost_usd"] == 0.01
    assert await db.count_request_logs(cost_mismatch=True) == 0
    await db.close()


def test_the_rate_source_is_one_of_two_words():
    assert Settings(_env_file=None, FX_SOURCE=" OFF ").fx_source == "off"
    assert Settings(_env_file=None, FX_SOURCE="cbr").fx_source == "cbr"
    with pytest.raises(ValueError):
        Settings(_env_file=None, FX_SOURCE="none")
    # And whoever builds the service past the settings gets silence, not a call.
    assert FxRates(None, source="none").fetches is False


@pytest.mark.asyncio
async def test_holding_only_paid_models_for_the_task_is_a_refusal_by_name(tmp_path):
    db, router, adapters, _told = await _installation(tmp_path)
    caller = await _project(db, "paid-only", 1.0, [PAID])
    with calling_as(caller):
        await router.dispatch(_chat("paid"))
        with pytest.raises(LimitExceeded, match="no free model"):
            await router.dispatch(_chat())
    assert adapters["gateway"].calls == ["paid"]
    await db.close()


@pytest.mark.asyncio
async def test_a_fallback_policy_does_not_step_onto_a_paid_model_past_the_limit(tmp_path):
    db, router, adapters, _told = await _installation(tmp_path)
    adapters["inside"].broken = {"free": ModelUnavailable("free is down")}
    caller = await _project(db, "ladder", 1.0, [PAID, FREE])
    policy = FallbackPolicy(policy="pricier", scope="any", max_steps=3)
    with calling_as(caller):
        # Under the limit the ladder may step up to the paid row.
        stepped = await router.dispatch(_chat("free", fallback=policy))
        assert stepped.response.model_id == "paid"
        with pytest.raises(ModelUnavailable):
            await router.dispatch(_chat("free", fallback=policy))
    assert adapters["gateway"].calls == ["paid"]
    await db.close()


@pytest.mark.asyncio
async def test_a_limit_of_zero_means_free_models_only(tmp_path):
    db, router, adapters, told = await _installation(tmp_path)
    caller = await _project(db, "zero", 0.0, [PAID, FREE])
    with calling_as(caller):
        with pytest.raises(LimitExceeded):
            await router.dispatch(_chat("paid"))
        assert (await router.dispatch(_chat("free"))).response.model_id == "free"
    assert adapters["gateway"].calls == [] and told.thresholds == []
    await db.close()


@pytest.mark.asyncio
async def test_only_this_months_real_money_counts(tmp_path):
    db, router, adapters, _told = await _installation(tmp_path)
    caller = await _project(db, "history", 100.0, [PAID])
    period = current_period()
    before = (
        datetime.fromisoformat(period.start) - timedelta(days=1)
    ).isoformat(timespec="seconds")
    raw = sqlite3.connect(str(tmp_path / "limits.db"))
    with raw:
        for created, source, rub in (
            (before, "computed", 5000.0),              # last month
            (period.start, "provider_notional", 5000.0),  # no money moved
            (period.start, "computed", 40.0),
            (period.start, "estimated", 9.5),
        ):
            raw.execute(
                "INSERT INTO request_logs (external_user_id, modality, status, cost_usd, "
                "cost_rub, cost_source, project_id, created_at) VALUES "
                "('u', 'chat', 'ok', 0, ?, ?, 'history', ?)",
                (rub, source, created),
            )
    raw.close()
    with calling_as(caller):
        budget = await router.budget()
        assert budget.spent_rub == pytest.approx(49.5) and not budget.exhausted
        await router.dispatch(_chat("paid"))
    assert adapters["gateway"].calls == ["paid"]
    # A caller with no limit costs the router no query at all.
    with calling_as(Caller(project_id="history", name="h")):
        assert await router.budget() is None
    await db.close()


@pytest.mark.asyncio
async def test_a_threshold_is_told_once_and_a_raised_limit_can_be_crossed_again(tmp_path):
    db, router, _adapters, told = await _installation(tmp_path)
    caller = await _project(db, "watched", 1.4, [PAID], contact_email="team@example.org")
    with calling_as(caller):
        await router.dispatch(_chat("paid"))          # 1.2 of 1.4, past 80%
        assert told.thresholds == [("watched", 80, 1.2)]
        await router.dispatch(_chat("paid"))          # 2.4, past 100%
    assert told.thresholds == [("watched", 80, 1.2), ("watched", 100, 2.4)]

    # The operator raises the limit: 2.4 of 3.0 is 80% of a different number.
    await db.update_project("watched", {"limit_rub": 3.0})
    with calling_as(Caller(project_id="watched", name="watched", limit_rub=3.0)):
        await router.dispatch(_chat("paid"))          # 3.6: both shares at once
    # One message for a request that jumped both: the higher share.
    assert told.thresholds[2:] == [("watched", 100, 3.6)]
    alerts = await db.list_project_alerts("watched", current_period().key)
    assert [(a["threshold"], a["limit_rub"]) for a in alerts] == [
        (80, 1.4), (100, 1.4), (80, 3.0), (100, 3.0),
    ]
    await db.close()


@pytest.mark.asyncio
async def test_no_thresholds_no_letters(tmp_path):
    db, router, _adapters, told = await _installation(tmp_path)
    caller = await _project(db, "quiet", 1.0, [PAID], alert_thresholds="")
    with calling_as(caller):
        await router.dispatch(_chat("paid"))
    assert told.thresholds == []
    await db.close()


@pytest.mark.asyncio
async def test_the_dry_run_names_the_limit(tmp_path):
    db, router, adapters, _told = await _installation(tmp_path)
    caller = await _project(db, "planner", 1.0, [PAID, FREE])
    with calling_as(caller):
        await router.dispatch(_chat("paid"))
        plan = await router.explain(_chat("paid"))
        free_plan = await router.explain(_chat())
    assert "лимит" in plan["problem"] and plan["will_call"] is None
    assert "spent its limit" in plan["blocked"]
    assert free_plan["will_call"]["model_id"] == "free"
    assert free_plan["estimate"]["currency"] == "USD"
    assert adapters["gateway"].calls == ["paid"]
    await db.close()


# --- the letter ---------------------------------------------------------------


class Mailbox:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    def factory(self, host, port, timeout=None):
        box = self

        class _Smtp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def send_message(self, msg):
                box.sent.append((msg["To"], msg["Subject"], msg.get_content()))

        return _Smtp()


class Channel:
    name = "fake"

    def __init__(self) -> None:
        self.sent: list[tuple[str, list[str]]] = []

    def describe(self):
        return {"name": self.name, "targets": 1, "detail": "fake"}

    async def send(self, subject, lines):
        self.sent.append((subject, lines))

    async def close(self):
        return None


async def _crossed(tmp_path, notifier: Notifier, **project_fields):
    db = Database(str(tmp_path / "letters.db"))
    await db.init()
    await db.create_project("letters", "Письма", limit_rub=100.0, **project_fields)
    raw = sqlite3.connect(str(tmp_path / "letters.db"))
    with raw:
        raw.execute(
            "INSERT INTO request_logs (external_user_id, modality, status, cost_usd, cost_rub, "
            "cost_source, project_id, created_at) VALUES ('u', 'chat', 'ok', 1, 85.5, "
            "'computed', 'letters', ?)",
            (datetime.now(timezone.utc).isoformat(timespec="seconds"),),
        )
    raw.close()
    told = await LimitWatch(db, notifier).after_spend("letters")
    await notifier.aclose()
    await db.close()
    return told


@pytest.mark.asyncio
async def test_the_project_gets_a_letter_and_the_operator_a_notice(tmp_path):
    box, channel = Mailbox(), Channel()
    mailer = EmailChannel(
        [], host="smtp.example.org", starttls=False, sender="router@example.org",
        smtp_factory=box.factory,
    )
    notifier = Notifier([channel], mailer=mailer, service_name="router", base_url="https://r.test")
    assert await _crossed(tmp_path, notifier, contact_email="team@example.org") == [80]

    ((to, subject, body),) = box.sent
    assert to == "team@example.org"
    assert "проект letters" in subject and "80%" in subject
    assert "85,50 ₽" in body and "100,00 ₽" in body and "limit_exceeded" in body
    # Nothing in it says where the console is.
    assert "r.test" not in body

    ((notice_subject, lines),) = channel.sent
    assert LIMIT_THRESHOLD in notice_subject and "letters" in notice_subject
    assert any("team@example.org" in line and "отправлено" in line for line in lines)
    assert notifier.describe()["project_letters"] is True


@pytest.mark.asyncio
async def test_without_a_mail_server_the_operator_is_told_the_letter_did_not_go(tmp_path):
    channel = Channel()
    notifier = Notifier([channel], service_name="router")
    await _crossed(tmp_path, notifier, contact_email="team@example.org")
    ((_subject, lines),) = channel.sent
    assert any("почтовый сервер не настроен" in line for line in lines)


@pytest.mark.asyncio
async def test_the_notice_can_be_muted_and_the_letter_still_goes(tmp_path):
    box, channel = Mailbox(), Channel()
    mailer = EmailChannel([], host="smtp.example.org", starttls=False, smtp_factory=box.factory)
    notifier = Notifier([channel], mailer=mailer, muted_codes={LIMIT_THRESHOLD})
    await _crossed(tmp_path, notifier, contact_email="team@example.org")
    assert len(box.sent) == 1 and channel.sent == []


# --- a deployed database ------------------------------------------------------


@pytest.mark.asyncio
async def test_a_deployed_database_grows_the_columns_and_changes_no_number(tmp_path):
    path = str(tmp_path / "old.db")
    db = Database(path)
    await db.init()
    await db.upsert_service_provider("openrouter", "OpenRouter", "openrouter", None)
    await db.create_project("old", "Old")
    await db.upsert_registry_model(_model("m", 0.001, "openrouter"))
    await db.close()
    raw = sqlite3.connect(path)
    raw.execute("DROP TABLE fx_rates")
    raw.execute("DROP TABLE project_alerts")
    for table, column in (
        ("service_providers", "currency"), ("service_providers", "cost_factor"),
        ("projects", "limit_rub"), ("projects", "alert_thresholds"),
        ("registry_models", "cost_factor"),
        ("request_logs", "cost_rub"), ("request_logs", "cost_currency"),
        ("request_logs", "fx_rate"), ("request_logs", "fx_date"),
    ):
        raw.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    raw.execute(
        "INSERT INTO request_logs (external_user_id, modality, status, cost_usd, cost_source, "
        "project_id, created_at) VALUES ('u', 'chat', 'ok', 2.5, 'computed', 'old', ?)",
        (datetime.now(timezone.utc).isoformat(timespec="seconds"),),
    )
    raw.commit()
    raw.close()

    db = Database(path)
    await db.init()
    provider = await db.get_service_provider("openrouter")
    assert (provider.currency, provider.cost_factor) == ("USD", None)
    project = await db.get_project("old")
    assert project.limit_rub is None and project.alert_thresholds == "80,100"
    assert (await db.get_registry_model("openrouter", "m")).cost_factor is None
    # Old rows keep their dollars and get no roubles guessed onto them.
    row = await _last_row(db)
    assert row["cost_usd"] == 2.5 and row["cost_rub"] is None
    assert await db.project_spend_rub("old", current_period().start) == 0.0
    assert await db.get_fx_rate(TODAY) is None
    await db.close()


# --- through the real app -----------------------------------------------------


def _call(client, fn, *args, **kwargs):
    return client.portal.call(lambda: fn(*args, **kwargs))


class Gateway:
    """An OpenAI-speaking gateway that names an upstream sum, as BotHub does."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"object": "list", "data": [{"id": "wd-free"}]})
        return httpx.Response(200, json={
            "id": "gen-1",
            "choices": [{"message": {"role": "assistant", "content": "pong"},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 176, "completion_tokens": 17, "total_tokens": 193,
                      "cost": 0.0000976},
        })


@pytest.fixture(scope="module")
def money(client):
    """A rouble gateway and a server of ours, both answered by one fake; a rate
    typed by hand, taken away again so no other module books roubles."""
    core = get_core()
    saved = core.provider_rows._transport
    core.provider_rows._transport = httpx.MockTransport(Gateway())
    assert client.put("/api/v1/fx", json={"usd_rub": 80, "date": TODAY}).status_code == 200
    yield core
    core.provider_rows._transport = saved
    for provider_id in ("wd-gateway", "wd-inside"):
        client.delete(f"/api/v1/registry/providers/{provider_id}")

    async def _cleanup():
        conn = await core.db._get_conn()
        async with core.db._write_lock:
            await conn.execute("DELETE FROM fx_rates")
            await conn.execute("UPDATE projects SET status = 'closed' WHERE id LIKE 'wd-%'")
            await conn.commit()

    client.portal.call(_cleanup)


def test_the_rate_is_read_typed_and_refused_when_it_makes_no_sense(client, money):
    state = client.get("/api/v1/fx").json()
    assert state["source"] == "off"
    assert state["current"] == {
        "date": TODAY, "usd_rub": 80.0, "source": "manual",
        "fetched_at": state["current"]["fetched_at"],
    }
    assert state["age_days"] == 0 and state["stale"] is False
    assert client.put("/api/v1/fx", json={"usd_rub": 0}).status_code == 400
    assert client.put("/api/v1/fx", json={"usd_rub": 80, "date": "2026-13-45"}).status_code == 400
    # FX_SOURCE=off in the tests: the button says why instead of calling out.
    assert client.post("/api/v1/fx/refresh").status_code == 400


def test_currency_and_factors_are_typed_on_the_connection_and_the_model(client, money):
    made = client.post("/api/v1/registry/providers", json={
        "id": "wd-gateway", "display_name": "Шлюз", "base_url": "https://gw.test/v1",
        "perimeter": "external", "currency": "RUB",
    })
    assert made.status_code == 201, made.text
    assert (made.json()["currency"], made.json()["cost_factor"]) == ("RUB", None)
    inside = client.post("/api/v1/registry/providers", json={
        "id": "wd-inside", "display_name": "Наш", "base_url": "http://in.test/v1",
        "perimeter": "internal",
    })
    assert inside.json()["currency"] == "USD"

    for bad in ({"currency": "EUR"}, {"cost_factor": 0}, {"cost_factor": -3}):
        assert client.patch("/api/v1/registry/providers/wd-gateway", json=bad).status_code == 400, bad
    # The money fields alone do not read the model list again.
    patched = client.patch("/api/v1/registry/providers/wd-gateway", json={"cost_factor": 151})
    assert patched.json()["cost_factor"] == 151 and "sync" not in patched.json()
    cleared = client.patch("/api/v1/registry/providers/wd-gateway", json={"cost_factor": None})
    assert cleared.json()["cost_factor"] is None
    # A built-in provider is described by the code, its currency included.
    assert client.patch(
        "/api/v1/registry/providers/openrouter", json={"currency": "RUB"}
    ).status_code == 400
    listed = {p["id"]: p for p in client.get("/api/v1/registry/providers").json()["items"]}
    assert listed["wd-gateway"]["currency"] == "RUB" and listed["openrouter"]["currency"] == "USD"

    _call(client, money.db.upsert_registry_model,
          _model("wd-mini", 0.0, "wd-gateway", price_source_kind="unknown"))
    path = "/api/v1/registry/models/wd-gateway/wd-mini"
    assert client.patch(path, json={"cost_factor": 0}).status_code == 400
    assert client.patch(path, json={"cost_factor": 60.4}).json()["cost_factor"] == 60.4
    assert client.patch(path, json={"cost_factor": None}).json()["cost_factor"] is None
    assert client.patch(path, json={"cost_factor": 60.4}).status_code == 200


def test_a_limit_is_typed_on_the_project_and_the_console_has_none(client, money):
    made = client.post("/api/v1/projects", json={
        "id": "wd-app", "name": "App", "contact_email": "app@example.org", "limit_rub": 500,
    })
    assert made.status_code == 201, made.text
    card = made.json()
    assert card["project"]["limit_rub"] == 500 and card["project"]["alert_thresholds"] == [80, 100]
    period = current_period()
    assert card["spend"] == {
        "limit_rub": 500, "spent_rub": 0, "limit_left_rub": 500,
        "period_start": period.first_day, "period_end": period.last_day,
    }

    for bad in ({"limit_rub": -1}, {"alert_thresholds": [0]}, {"alert_thresholds": [101]}):
        assert client.patch("/api/v1/projects/wd-app", json=bad).status_code == 400, bad
    edited = client.patch(
        "/api/v1/projects/wd-app", json={"limit_rub": None, "alert_thresholds": [50, 90, 50]}
    ).json()
    assert edited["project"]["limit_rub"] is None
    assert edited["project"]["alert_thresholds"] == [50, 90]
    assert edited["spend"]["limit_left_rub"] is None
    assert client.patch(
        "/api/v1/projects/wd-app", json={"alert_thresholds": []}
    ).json()["project"]["alert_thresholds"] == []

    assert client.patch("/api/v1/projects/console", json={"limit_rub": 10}).status_code == 400
    listed = {p["id"]: p for p in client.get("/api/v1/projects").json()["items"]}
    assert listed["wd-app"]["spend"]["limit_rub"] is None
    assert listed["console"]["spend"]["limit_rub"] is None


def test_a_project_meets_its_limit_as_a_402_and_keeps_its_free_model(client, money):
    core = money
    core.adapters["wd-gateway"]._api_key = "k"   # as a key in the environment would
    client.put("/api/v1/projects/wd-app/models", json={"models": [
        {"service_provider_id": "wd-gateway", "model_id": "wd-mini"},
        {"service_provider_id": "wd-inside", "model_id": "wd-free"},
    ]})
    client.patch("/api/v1/projects/wd-app", json={"limit_rub": 500, "alert_thresholds": [80]})
    token = client.post("/api/v1/projects/wd-app/tokens", json={"label": "t"}).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    def chat(model_id):
        return client.post(
            "/api/v1/chat", json={"text": "hi", "model_id": model_id, "external_user_id": "wd"},
            headers=headers,
        )

    first = chat("wd-mini")
    assert first.status_code == 200, first.text
    cost = first.json()["cost"]
    # 0.0000976 upstream dollars at 60.4 roubles each: BotHub's own 0.0059.
    assert cost["source"] == "provider" and cost["currency"] == "RUB"
    assert cost["rub"] == pytest.approx(0.0000976 * 60.4)
    assert cost["value"] == pytest.approx(cost["rub"] / 80)
    assert (cost["fx_rate"], cost["fx_date"], cost["provider_value"]) == (80, TODAY, 0.0000976)
    # The arithmetic a project reads names the sum and not the multiplier.
    assert cost["factored"] is True
    assert [term["kind"] for term in cost["breakdown"]] == ["total"]
    assert all(term["rate"] != 60.4 for term in cost["breakdown"])
    plan = client.post(
        "/api/v1/plan", json={"task": "text-to-text", "text": "hi", "model_id": "wd-mini"},
        headers=headers,
    ).json()
    assert plan["estimate"]["value"] is None and plan["estimate"]["source"] == "provider"
    assert "60" not in plan["estimate"]["assumption"]
    # The operator, on the same model, is shown the term with its rate.
    by_operator = client.post(
        "/api/v1/chat", json={"text": "hi", "model_id": "wd-mini", "external_user_id": "wd"}
    ).json()["cost"]["breakdown"]
    assert by_operator[0]["kind"] == "factor" and by_operator[0]["rate"] == 60.4

    me = client.get("/api/v1/project", headers=headers).json()
    assert me["limit_rub"] == 500 and me["spent_rub"] == pytest.approx(cost["rub"], abs=1e-4)
    assert me["limit_left_rub"] == pytest.approx(500 - cost["rub"], abs=1e-4)
    assert me["alert_thresholds"] == [80]
    # What a run cost is the project's to read; how it was derived is not.
    seen = client.get("/api/v1/registry/models", headers=headers).json()["items"]
    assert seen and all("cost_factor" not in m for m in seen)
    providers = client.get("/api/v1/capabilities", headers=headers).json()["providers"]
    assert all("cost_factor" not in p and "currency" not in p for p in providers)
    usage = client.get("/api/v1/usage", headers=headers).json()["facets"]["totals"]
    assert usage["total_rub"] == pytest.approx(cost["rub"])

    # The operator lowers the limit under what is already spent: two calls
    # make a little over a kopeck, and a limit is kept to the kopeck.
    assert chat("wd-mini").status_code == 200
    client.patch("/api/v1/projects/wd-app", json={"limit_rub": 0.01})
    refused = chat("wd-mini")
    assert refused.status_code == 402
    error = refused.json()["error"]
    assert error["code"] == "limit_exceeded" and error["retriable"] is False
    assert error["hint"]["limit_rub"] == 0.01 and error["hint"]["see"] == "get_project"
    assert error["hint"]["spent_rub"] == pytest.approx(2 * cost["rub"], abs=1e-4)
    assert chat("wd-free").status_code == 200

    card = client.get("/api/v1/projects/wd-app").json()
    assert card["spend"]["limit_left_rub"] == 0 and card["unfactored"] == []
    # Take the factor away: the card says this model's spend cannot be seen.
    client.patch("/api/v1/registry/models/wd-gateway/wd-mini", json={"cost_factor": None})
    card = client.get("/api/v1/projects/wd-app").json()
    assert card["unfactored"] == [{"service_provider_id": "wd-gateway", "model_id": "wd-mini"}]


def test_the_overview_says_when_roubles_cannot_be_counted(client, money):
    def lines():
        work = client.get("/api/v1/health/summary").json()["work"]
        return [item["text"] for item in work if "курс" in item["text"]]

    assert lines() == []

    async def _forget():
        conn = await money.db._get_conn()
        async with money.db._write_lock:
            await conn.execute("DELETE FROM fx_rates")
            await conn.commit()

    client.portal.call(_forget)
    assert any("нет курса доллара" in text for text in lines())
    old = (datetime.now(timezone.utc) - timedelta(days=9)).date().isoformat()
    client.put("/api/v1/fx", json={"usd_rub": 80, "date": old})
    assert any(old in text for text in lines())
