"""Per-request cost computation.

Precedence:
 -1. the debit itself, named in the answer in the provider's own units at a
     known price (BotHub's caps) -> units x price
  0. a sum the provider reported times a `cost_factor` (a gateway that passes
     the upstream list price along and debits something else, ADR-0011)
  1. provider-reported cost (e.g. claude CLI total_cost_usd) -> used verbatim
  2. amortized subscription (hook) -> monthly_cost / monthly_quota_units * units
  3. per-request -> from registry prices x usage, by billing group

Prices follow OpenRouter conventions: USD per token (chat), USD per image,
USD per second (audio), USD per character (TTS), plus USD per second of the
provider's own compute for the hosted models that bill that way. Arithmetic uses
Decimal to avoid float drift.

"USD" above is the usual case, not the rule: a provider prices in its own
currency (`service_providers.currency`) and its rows' rates are in it. What
`compute_cost` returns is in that currency, and `settle` then states the sum
in both dollars and roubles at the day's rate.

This module deliberately knows nothing about `Task` (ADR-0006). It takes the
coarse billing group, and its callers pass `task.billing_group` — which is why
log rows written before tasks existed price exactly as they did.

Two rules the rest of the system leans on (§7 of docs/UI_CONCEPT_v2.md):

* every number comes back with a `cost_source` saying how much to trust it, and
  "нет методики" is one of those states rather than a zero;
* the sum arrives with its terms, each carrying its own rate, so a screen can
  print the arithmetic instead of a total the operator has to believe.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Callable

from router_mcp.domain.messages import Usage
from router_mcp.domain.modality import Modality
from router_mcp.registry.models import RegistryModel
from router_mcp.storage.database import SubscriptionRecord


@dataclass(slots=True)
class CostResult:
    cost_usd: float
    # "computed"  — from a price whose origin is known (API/page/admin);
    # "estimated" — from a guessed price nobody confirmed, so the number is
    #               indicative only and must read that way in logs and reports;
    # "provider"  — the provider named the sum and it was charged;
    # "provider_notional" — the provider named the sum but the work went against
    #               a subscription, so no money moved. Kept apart from real
    #               money in every total;
    # "unpriced"  — there is no rate for what this request consumed. Not zero:
    #               zero is a claim, this is a gap;
    # "amortized" — spread across a subscription pool;
    # "rent"      — the provider is paid by the month (ADR-0011, wave G): the
    #               request cost nothing by itself, the month is divided later.
    cost_source: str
    # "per_request" | "amortized_subscription" | "provider_factor" (the sum the
    # provider reported times a factor: by design it differs from that sum, so
    # the reconciliation does not hold the two against each other)
    pricing_mode: str
    # The sum by its terms: [{units, rate, kind, label, amount}]. The inspector
    # prints these so a price can be checked rather than trusted.
    breakdown: list[dict[str, Any]] = field(default_factory=list)
    # What the registry's rates were multiplied by, when the row prices its peak
    # hours differently (DeepSeek). 1.0 for every flat-rate row. Carried out
    # because the rates in the breakdown are the multiplied ones: without this an
    # operator comparing the log against the price table sees two numbers that
    # disagree and no reason why.
    price_factor: float = 1.0
    price_factor_label: str = ""
    # Wave D of ADR-0011. `currency` is what the provider priced the run in and
    # what the breakdown is counted in. Until `settle` has run, `cost_usd`
    # holds the sum in that currency whatever its name says; after it,
    # `cost_usd` is dollars, `cost_rub` roubles and `native` the original.
    currency: str = "USD"
    native: float | None = None
    # None where there is nothing to state: no rate known for a dollar sum, or
    # a run with no figure at all (`unpriced`, `cost_unknown`).
    cost_rub: float | None = None
    fx_rate: float | None = None
    fx_date: str | None = None


# Also the mode of a sum booked from the provider's own units: like a factored
# one it differs from `provider_cost_usd` by design.
FACTOR_MODE = "provider_factor"


def _d(value: float | int | None) -> Decimal:
    return Decimal(str(value or 0))


def _term(kind: str, label: str, units: float | int | None, rate: float) -> dict[str, Any]:
    return {
        "kind": kind,
        "label": label,
        "units": units or 0,
        "rate": rate,
        "amount": float(_d(units) * _d(rate)),
    }


def compute_cost(
    model: RegistryModel,
    modality: Modality,
    usage: Usage,
    *,
    override_usd: float | None = None,
    subscription: SubscriptionRecord | None = None,
    notional: bool = False,
    at: datetime | None = None,
    estimated: bool = False,
    reported: float | None = None,
    currency: str = "USD",
    provider_factor: float | None = None,
    charged_units: float | None = None,
    unit_price: float | None = None,
) -> CostResult:
    """Price one finished request, in the provider's `currency`.

    `at` is when the request ran, and matters only for a row whose rates depend
    on the time of day (`RegistryModel.price_schedule`). It defaults to now,
    which is right for a run being logged as it finishes and wrong for a
    recomputation of an old row — so the caller that has the timestamp passes it.

    `reported` is the sum the provider itself named for the run (`usage.cost`),
    and `provider_factor` the connection's default multiplier for it; the row's
    own is `model.cost_factor`. `charged_units` is what the provider says it
    debited, in units of its own worth `unit_price` each in `currency`.
    """
    if charged_units is not None and unit_price is not None and not notional:
        # No price and no factor kept by hand knows better than the debit.
        term = _term("factor", "списание поставщика, caps", charged_units, unit_price)
        return CostResult(
            term["amount"], "provider", FACTOR_MODE, [term], currency=currency
        )
    result = _compute(
        model, modality, usage, override_usd=override_usd, subscription=subscription,
        notional=notional, at=at, estimated=estimated, reported=reported,
        currency=currency, provider_factor=provider_factor,
    )
    result.currency = currency
    return result


def rented(cost: CostResult) -> CostResult:
    """A run on a provider paid by the month, before `settle`. A sum that was
    charged or priced stays: a rented server may also bill per request."""
    if cost.cost_usd == 0 and cost.cost_source in ("unpriced", "computed", "estimated"):
        cost.cost_source, cost.breakdown = "rent", []
    return cost


def settle(cost: CostResult, rate: float | None, rate_date: str | None = None) -> CostResult:
    """State a priced run in both currencies, at `rate` roubles per dollar.

    A dollar sum gets its rouble figure and a rouble sum its dollar one. With
    no rate at all a dollar row has no `cost_rub`, and a rouble row books zero
    dollars: the column cannot be empty, and the gap is reported elsewhere.
    A run without a figure (`unpriced`, `cost_unknown`) gets neither: zero
    roubles would be a claim.
    """
    native = cost.cost_usd
    cost.native = native
    has_figure = cost.cost_source not in ("unpriced", "cost_unknown")
    if cost.currency == "RUB":
        cost.cost_rub = native if has_figure else None
        cost.cost_usd = float(_d(native) / _d(rate)) if rate else 0.0
    else:
        cost.cost_rub = float(_d(native) * _d(rate)) if rate and has_figure else None
    if rate:
        cost.fx_rate, cost.fx_date = rate, rate_date
    return cost


def _compute(
    model: RegistryModel,
    modality: Modality,
    usage: Usage,
    *,
    override_usd: float | None,
    subscription: SubscriptionRecord | None,
    notional: bool,
    at: datetime | None,
    estimated: bool,
    reported: float | None,
    currency: str,
    provider_factor: float | None,
) -> CostResult:
    # 0. The provider named a sum that is not its charge, and somebody measured
    # the ratio. The row's own factor is a statement line read by a human, so
    # it outranks everything, a typed price included. The connection's default
    # is a guess across models that differ by a factor of 2.5, so a confirmed
    # price outranks it and what it yields is an estimate.
    if reported is not None and not notional:
        if model.cost_factor is not None:
            return CostResult(
                float(_d(reported) * _d(model.cost_factor)), "provider", FACTOR_MODE,
                [_term("factor", "сумма поставщика, множитель модели",
                       reported, model.cost_factor)],
            )
        if not model.price_is_verified:
            if provider_factor is not None:
                return CostResult(
                    float(_d(reported) * _d(provider_factor)), "estimated",
                    FACTOR_MODE,
                    [_term("factor", "сумма поставщика, множитель подключения",
                           reported, provider_factor)],
                )
            if currency != "USD":
                # The reported sum is dollars of somebody else's price list and
                # this provider debits another currency: booking it as it came
                # would put a dollar figure into a rouble column.
                return CostResult(0.0, "unpriced", "per_request")

    # 1. Provider-reported cost. Under a subscription the CLI still reports what
    # the work would have cost; that number is real information and fake money,
    # so it is labelled and kept out of the real total.
    if override_usd is not None:
        if estimated:
            # The provider's number, but not its charge: the upstream list
            # price a gateway passes along. Same footing as a sum computed
            # from a price nobody confirmed.
            return CostResult(
                float(override_usd), "estimated", model.pricing_mode,
                [_term("total", "оценка по данным поставщика", 1, float(override_usd))],
            )
        source = "provider_notional" if notional else "provider"
        return CostResult(
            float(override_usd), source, model.pricing_mode,
            [_term("total", "сумма от поставщика", 1, float(override_usd))],
        )

    # 2. Amortized subscription (design hook).
    if model.pricing_mode == "amortized_subscription" and subscription is not None:
        units = _units_for_modality(modality, usage)
        quota = subscription.monthly_quota_units
        if quota and quota > 0:
            rate = _d(subscription.monthly_cost) / _d(quota)
            amortized = rate * _d(units)
            return CostResult(
                float(amortized), "amortized", "amortized_subscription",
                [_term("amortized", subscription.name, units, float(rate))],
            )
        # No quota -> cannot attribute per-request; record zero but flag mode.
        return CostResult(0.0, "amortized", "amortized_subscription")

    # 3. Per-request from registry prices, as they stood when the request ran.
    # Everything below works on plain rates: a row that charges double between
    # 01:00 and 04:00 UTC hands back a copy of itself with the rates already
    # multiplied, so no term, no ladder and no dry run has to know about hours.
    factor = model.price_factor_at(at)
    label = model.price_schedule.label if factor != 1.0 and model.price_schedule else ""
    model = model.priced_at(at)
    if (
        not model.is_free
        and not model.has_rate_for(modality)
        and _consumed_anything(modality, usage)
    ):
        # The request used something and nobody ever established a rate for it.
        # Reporting 0.0 here is what made image, stt and tts bill at exactly
        # nothing. A row that is free *as a fact* — every rate zero, provenance
        # confirmed — falls through to the arithmetic below, which correctly
        # yields zero.
        #
        # The test is `is_free`, not `price_is_verified`: a row can carry a
        # confirmed rate for one group and none for another (a per-second-of-audio
        # price says nothing about seconds of GPU), and trusting the provenance
        # alone turned that gap into a confident zero.
        return CostResult(0.0, "unpriced", "per_request", price_factor=factor,
                          price_factor_label=label)

    terms = _terms(model, modality, usage)
    total = sum((_d(t["amount"]) for t in terms), Decimal(0))
    # A price with no confirmed origin yields a number that only looks precise,
    # and so does a cache rate we had to guess at.
    guessed_cache = any(t.get("assumed") for t in terms)
    # A row that is free as a fact stays `computed` whatever was guessed: a
    # cache rate assumed on top of zero is zero. Without this a server inside
    # the perimeter that reports cached tokens (Ollama does) booked every run
    # as an estimate of nothing.
    exact = model.price_is_verified and (not guessed_cache or model.is_free)
    source = "computed" if exact else "estimated"
    return CostResult(float(total), source, "per_request", terms, factor, label)


def _terms(model: RegistryModel, modality: Modality, usage: Usage) -> list[dict[str, Any]]:
    # Per second of the provider's own compute. Checked first because it is the
    # only rate some groups have (generated music, generated video), and because
    # a provider that names a per-unit price has already said how it bills — so a
    # per-unit rate, when one exists, wins below.
    if not model.has_unit_rate_for(modality) and (
        model.compute_price_per_second > 0.0 and usage.compute_seconds
    ):
        return [
            _term(
                "compute",
                "секунды расчёта",
                usage.compute_seconds,
                model.compute_price_per_second,
            )
        ]
    if modality is Modality.IMAGE:
        return [_term("image", "изображения", usage.images or 1, model.image_price)]
    if modality is Modality.STT:
        return [_term("audio", "секунды аудио", usage.audio_seconds, model.audio_price_per_second)]
    if modality is Modality.TTS:
        # Per character when the rate is known: ElevenLabs bills the text, not
        # the length of the speech it produced.
        if model.character_price > 0.0 and usage.characters:
            return [_term("characters", "символы", usage.characters, model.character_price)]
        return [_term("audio", "секунды аудио", usage.audio_seconds, model.audio_price_per_second)]
    if modality in (Modality.AUDIO, Modality.VIDEO):
        # Explicit, so these never fall through to the token arithmetic below:
        # a generated clip has no prompt and no completion, and pricing it by
        # tokens would quietly produce zero.
        return [
            _term(
                "compute",
                "секунды расчёта",
                usage.compute_seconds,
                model.compute_price_per_second,
            )
        ]

    # chat and cli: prompt, cache and completion, each at its own rate.
    cache_read = usage.cache_read_tokens or 0
    cache_write = usage.cache_write_tokens or 0
    # Per the Usage contract, prompt_tokens is the whole prompt including cache.
    plain_prompt = max((usage.prompt_tokens or 0) - cache_read - cache_write, 0)

    terms = [_term("prompt", "промпт", plain_prompt, model.prompt_price)]
    if cache_read:
        rate = model.cache_read_price or model.prompt_price
        term = _term("cache_read", "чтение кэша", cache_read, rate)
        # Charging a cache hit at the full prompt rate overstates it several
        # times over; say the number is a guess rather than let it look exact.
        term["assumed"] = model.cache_read_price == 0.0
        terms.append(term)
    if cache_write:
        rate = model.cache_write_price or model.prompt_price
        term = _term("cache_write", "запись в кэш", cache_write, rate)
        term["assumed"] = model.cache_write_price == 0.0
        terms.append(term)
    terms.append(
        _term("completion", "ответ", usage.completion_tokens, model.completion_price)
    )
    if usage.web_searches:
        # Billed per search call on top of the tokens. With no rate on the row
        # the term contributes zero and flags the total as an estimate — a
        # searched run priced by tokens alone is understated, and it must read
        # that way rather than look exact (§7).
        term = _term("web_search", "веб-поиск", usage.web_searches, model.web_search_price)
        term["assumed"] = model.web_search_price == 0.0
        terms.append(term)
    return terms


def _consumed_anything(modality: Modality, usage: Usage) -> bool:
    """Did this request use something a rate would have applied to?

    A request that consumed nothing is legitimately free; one that consumed
    something the registry cannot price is `unpriced`.
    """
    return bool(_units_for_modality(modality, usage))


def _units_for_modality(modality: Modality, usage: Usage) -> float:
    if modality is Modality.CHAT:
        units = float(
            usage.total_tokens
            or (usage.prompt_tokens or 0) + (usage.completion_tokens or 0)
        )
    elif modality is Modality.IMAGE:
        units = float(usage.images or 1)
    elif modality is Modality.TTS:
        units = float(usage.characters or usage.audio_seconds or 0)
    elif modality is Modality.STT:
        units = float(usage.audio_seconds or 0)
    elif modality in (Modality.AUDIO, Modality.VIDEO):
        # These groups have no unit of their own; compute time is what was bought.
        units = float(usage.compute_seconds or 0)
    else:
        units = float(usage.total_tokens or 1)
    # A run that reported nothing but compute time still consumed something. Without
    # this, a video run with no rate would come back as a confident zero instead of
    # `unpriced` — the exact failure the unpriced state exists to prevent.
    return units or float(usage.compute_seconds or 0)


# What each billing group is metered in, and the rate that prices it. One table
# instead of the four-way dict `_estimate` used to carry, so a new group cannot be
# added without an answer here.
@dataclass(frozen=True, slots=True)
class BillingUnitSpec:
    # The whole Russian phrase, not a bare noun: "за одну секунду" and "за одно
    # изображение" do not come out of one template, and building them from parts
    # means grammar logic in the router.
    per_unit: str
    rate: Callable[[RegistryModel], float]


BILLING_UNITS: dict[Modality, BillingUnitSpec] = {
    Modality.IMAGE: BillingUnitSpec("за одно изображение", lambda m: m.image_price),
    Modality.STT: BillingUnitSpec("за одну секунду записи", lambda m: m.audio_price_per_second),
    Modality.TTS: BillingUnitSpec(
        "за один символ", lambda m: m.character_price or m.audio_price_per_second
    ),
    Modality.AUDIO: BillingUnitSpec(
        "за одну секунду расчёта", lambda m: m.compute_price_per_second
    ),
    Modality.VIDEO: BillingUnitSpec(
        "за одну секунду расчёта", lambda m: m.compute_price_per_second
    ),
    # Token-billed groups have two rates and are estimated from the prompt length
    # instead, so they carry no single per-unit figure.
    Modality.CHAT: BillingUnitSpec("за один токен промпта", lambda m: m.prompt_price),
    Modality.CLI: BillingUnitSpec("за один токен промпта", lambda m: m.prompt_price),
}

# The groups whose cost is a rate times a unit nobody can count before the run.
# For these the estimate names the rate; for chat and cli it measures the prompt.
PER_UNIT_GROUPS = (
    Modality.IMAGE,
    Modality.STT,
    Modality.TTS,
    Modality.AUDIO,
    Modality.VIDEO,
)

# The rate a group falls back to when it has none of its own. Replicate hosts an
# image model and bills the seconds its hardware ran; the image group's rate is
# per picture, so `BILLING_UNITS[IMAGE]` reads zero and the row looks unpriced.
_COMPUTE_UNIT = BillingUnitSpec(
    "за одну секунду расчёта, длительность прогона заранее неизвестна",
    lambda m: m.compute_price_per_second,
)


def billing_unit(model: RegistryModel, group: Modality) -> tuple[BillingUnitSpec, float]:
    """The unit this row would actually be billed in for that group, and its rate.

    The same precedence `compute_cost` applies to a finished run: a per-unit rate
    wins where the row has one, and compute time is what is left when it does
    not. Shared so the dry run cannot say «ставки нет» about a model the log then
    prices — the screen contradicting the outcome is worse than either answer.
    """
    spec = BILLING_UNITS[group]
    rate = spec.rate(model)
    if not rate and model.compute_price_per_second > 0.0:
        return _COMPUTE_UNIT, model.compute_price_per_second
    return spec, rate
