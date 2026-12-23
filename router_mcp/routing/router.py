"""ModelRouter: resolve a request to (adapter, model), execute, log, return.

Routing is deliberately simple in v1 but structured for extension:
  - explicit model_id wins;
  - else filter the registry by task (+ provider/tier hints), order by tier
    preference then cheapest, pick the first whose adapter is configured+enabled;
  - else fall back to a per-billing-group default model id from settings.

Adding a provider later requires no change here: register an adapter + a
service_providers row + registry rows.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from router_mcp.domain.perimeter import FOREIGN
from router_mcp.accounting.cost import (
    PER_UNIT_GROUPS,
    CostResult,
    billing_unit,
    compute_cost,
    rented,
    settle,
)
from router_mcp.accounting.fx import FxRates
from router_mcp.adapters.base import (
    ProviderAdapter,
    ignored_params,
    start_http_trace,
    take_http_trace,
    unhonoured_params,
)
from router_mcp.blobs.store import BlobStore
from router_mcp.domain.caller import Caller, current_caller
from router_mcp.domain.errors import (
    BadRequest,
    LimitExceeded,
    ModelNotAllowed,
    OutsidePerimeter,
    ProviderBusy,
    ModelRetired,
    ModelUnavailable,
    NotConfigured,
    ProviderDisabled,
    ProviderTimeout,
    ProviderUnavailable,
    RouterError,
    StreamInterrupted,
    UnknownModel,
    UnsupportedParameter,
)
from router_mcp.domain.messages import (
    Attachment,
    FallbackPolicy,
    RouterRequest,
    RouterResponse,
    plain_text_messages,
)
from router_mcp.domain import progress
from router_mcp.domain.modality import Modality
from router_mcp.domain.task import Task
from router_mcp.projects.limits import Budget, LimitWatch
from router_mcp.registry.models import RegistryModel
from router_mcp.registry.service import RegistryService
from router_mcp.routing.queue import ProviderQueue
from router_mcp.storage.database import Database, RequestLogRecord

if TYPE_CHECKING:  # the notifier is wired in bootstrap; routing only calls it
    from router_mcp.notify.service import Notifier

logger = logging.getLogger(__name__)

# Sorts after every real `catalog_rank`.
_UNRANKED = 1_000_000
_TIER_ORDER = {"free": 0, "cheap": 1, "expensive": 2}
_TEXT_TRUNCATE = 4000
# What a cost estimate assumes about the answer, since its length is the one
# number nobody can know before the call. Stated on screen next to the figure.
_ASSUMED_COMPLETION_TOKENS = 500
# How many timeline steps one run may store. A CLI engine emits an event per
# tool call and can produce thousands; the whole list is read back on every
# inspector open.
_MAX_STEPS = 500
# How many messages of a chat history the request snapshot keeps, for the same
# reason: a long conversation is sent in full and stored capped.
_MAX_MESSAGES = 50


def _steps_json(steps: list[dict[str, Any]], dropped: int = 0) -> str | None:
    """The timeline as it goes into the row, with the truncation stated."""
    if not steps:
        return None
    payload = list(steps)
    if dropped:
        payload.append(
            {
                "at_ms": payload[-1].get("at_ms"),
                "kind": "truncated",
                "title": f"ещё {dropped} шаг(ов) не сохранено",
                "dropped": dropped,
            }
        )
    return json.dumps(payload, ensure_ascii=False)


def _pair(model: RegistryModel) -> dict[str, Any]:
    """A model is addressed by the pair, never by the id alone: two providers can
    serve the same id at different prices."""
    return {
        "provider": model.service_provider_id,
        "model_id": model.model_id,
        "display_name": model.display_name,
        "is_active": model.is_active,
        "deprecated_at": model.deprecated_at,
    }


def _last_status(trace: list[dict[str, Any]]) -> int | None:
    """The upstream HTTP status of the last try, when there was one."""
    for entry in reversed(trace):
        status = entry.get("status")
        if status is not None:
            return int(status)
    return None


def _provider_request_id(meta: dict[str, Any]) -> str | None:
    """Providers name their request id half a dozen ways; keep whichever came.

    It is the one string a support ticket is answered by, so it must reach the
    screen verbatim.
    """
    for key in ("provider_request_id", "request_id", "id", "x-request-id"):
        value = meta.get(key)
        if value:
            return str(value)[:200]
    return None


def _float_or_none(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _finish_reason(response: RouterResponse) -> str | None:
    """Providers name the stop reason differently; log whichever one arrived."""
    meta = response.raw_meta or {}
    for key in ("finish_reason", "stop_reason"):
        value = meta.get(key)
        if value:
            return str(value)[:100]
    return None


# What a project may call: its (service provider, model id) pairs. None is the
# whole registry — the console, and code that runs inside this process.
Grant = frozenset[tuple[str, str]] | None


def _answer_text(response: RouterResponse) -> str | None:
    """What the journal shows as the answer. A model that answered with
    function calls and no text said something, and the row must not read as
    an empty one: the calls are stored as their JSON."""
    text = response.text or ""
    if not text and response.tool_calls:
        text = json.dumps(response.tool_calls, ensure_ascii=False)
    return text[:_TEXT_TRUNCATE] or None


# What one request may leave in its log row of `messages` and of `params`,
# in characters, on top of the cut text. A row is read back on every inspector
# open, and binary payloads do not go into SQLite at all.
_MESSAGES_BUDGET = 60_000
_PARAMS_BUDGET = 20_000
# Of texts sent to be embedded. Small: indexing a document base makes thousands
# of such rows, and each batch may be megabytes.
_INPUTS_BUDGET = 4_000
_BLOB_HEAD = 64
_MAX_ITEMS = 100
_MAX_DEPTH = 8


class _Snapshot:
    """Copies a JSON value for the log row, bounded by size.

    The rule is about size and never about field names: a picture arrives as
    `image_url`, `video_url`, `input_audio`, a key some server made up, or as
    the arguments of a tool call, and a list of names would always be one
    short. A `data:` address is named with its length. Any other long string
    is cut, to a few characters when it has no spaces (an encoded file under
    another name). Lists are cut at a count, and the whole copy at a budget.
    """

    SPENT = "[not stored: this request's share of the row is spent]"

    def __init__(self, budget: int) -> None:
        self.left = budget

    def text(self, value: str, keep: int = _TEXT_TRUNCATE) -> str:
        if value.startswith("data:") and len(value) > _BLOB_HEAD:
            head = value.split(",", 1)[0][:_BLOB_HEAD]
            value = f"{head},… [{len(value)} characters, not stored]"
        elif len(value) > keep:
            if not any(char.isspace() for char in value[:400]):
                keep = _BLOB_HEAD
            value = f"{value[:keep]}… [{len(value)} characters, cut]"
        if len(value) > self.left:
            self.left = 0
            return self.SPENT
        self.left -= len(value)
        return value

    def copy(self, value: Any, depth: int = 0) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if depth >= _MAX_DEPTH and isinstance(value, (dict, list)):
            return "[nested too deep, not stored]"
        if isinstance(value, dict):
            items = list(value.items())
            out = {str(k)[:200]: self.copy(v, depth + 1) for k, v in items[:_MAX_ITEMS]}
            if len(items) > _MAX_ITEMS:
                out["…"] = f"[{len(items) - _MAX_ITEMS} more keys, not stored]"
            return out
        if isinstance(value, list):
            out_list = [self.copy(v, depth + 1) for v in value[:_MAX_ITEMS]]
            if len(value) > _MAX_ITEMS:
                out_list.append(f"[{len(value) - _MAX_ITEMS} more items, not stored]")
            return out_list
        return value

    def message(self, message: dict[str, Any]) -> dict[str, Any]:
        """One chat turn. A string `content` keeps the cut and the flag the
        console has always read; everything else goes through `copy`."""
        item: dict[str, Any] = {}
        for key, value in list(message.items())[:_MAX_ITEMS]:
            if key == "content" and isinstance(value, str) and not value.startswith("data:"):
                cut = len(value) > _TEXT_TRUNCATE
                kept = value[:_TEXT_TRUNCATE]
                if len(kept) > self.left:
                    kept, self.left = self.SPENT, 0
                else:
                    self.left -= len(kept)
                item[key] = kept
                if cut:
                    item["content_truncated"] = True
            else:
                item[str(key)[:200]] = self.copy(value, 1)
        return item


def _granted(model: RegistryModel, grant: Grant) -> bool:
    return grant is None or (model.service_provider_id, model.model_id) in grant


# The providers a caller must not reach: every one beyond the perimeter of its
# project; empty for a project that has no border. Kept apart from the grant
# because it is a different promise — the grant says which models a project
# was given, the fence says where its data may travel — and a granted pair on
# the wrong side of it is refused under its own name (ADR-0011).
Fence = frozenset[str]
NO_FENCE: Fence = frozenset()


def _inside(model: RegistryModel, fence: Fence) -> bool:
    return model.service_provider_id not in fence


def _usable(model: RegistryModel, grant: Grant, fence: Fence) -> bool:
    return _granted(model, grant) and _inside(model, fence)


def _costless(
    model: RegistryModel, outside: frozenset[str], *, subscribed: bool = False
) -> bool:
    """A model a spent limit does not stop (ADR-0011, wave D).

    Two kinds. One runs on a flat subscription (`subscribed`, the adapter's
    word): the month is paid for and a run moves no money. Unless the operator
    wrote a price or a factor on the row: that says it does.

    The other is served inside the perimeter, free as a fact, priced per
    request and with no factor. All four: the registry's zeros are not the last word on what a run
    costs. An outside provider may name a sum of its own that is booked as
    charged (a CLI engine outside a subscription), a subscription row is
    amortized whatever its rates say, and a factor turns a reported sum into
    money. A row whose price is merely unknown is not free either: its zeros
    are a gap. `outside` is every provider not marked `internal`.
    """
    if subscribed and model.cost_factor is None:
        if model.is_free or model.price_is_unknown:
            return True
    return (
        model.service_provider_id not in outside
        and model.is_free
        and model.cost_factor is None
        and model.pricing_mode == "per_request"
    )


# Failures that mean "this model cannot serve the request" — the only ones a
# fallback policy retries. A refusal, a malformed prompt or a truncated answer
# would fail the same way on any model, so those are left to the caller.
FALLBACK_TRIGGERS = (ModelUnavailable, NotConfigured, ProviderUnavailable)


@dataclass(slots=True)
class Attempt:
    """One planned (adapter, model) try. `reason` is set when this attempt is a
    substitute chosen before the first call was even made."""

    adapter: ProviderAdapter
    model: RegistryModel
    reason: str | None = None


@dataclass(slots=True)
class Candidate:
    """One model the fallback ladder looked at, and what became of it."""

    model: RegistryModel
    verdict: str  # "eligible" | "filtered"
    why: str
    price: float  # the billing group's rate, USD per its unit
    rank: int | None = None  # position on the ladder, for eligible ones


@dataclass(slots=True)
class _Problem:
    """A pre-flight reason a model cannot run, plus the error to raise when no
    fallback policy is in play (kept identical to the pre-fallback messages)."""

    reason: str
    error: RouterError


@dataclass(slots=True)
class DispatchResult:
    response: RouterResponse
    cost: CostResult
    log_id: int
    # Set only when a fallback policy substituted a model: what the caller asked
    # for, and why it did not get it.
    requested_model_id: str | None = None
    fallback_reason: str | None = None
    # Execution detail. It all exists inside dispatch already; before this it
    # died here and the console showed a result with no path behind it.
    latency_ms: int = 0
    attempts: int = 1  # HTTP tries inside the provider attempt that succeeded
    provider_status: int | None = None
    provider_request_id: str | None = None
    finish_reason: str | None = None
    steps: list[dict[str, Any]] = field(default_factory=list)
    ignored_params: list[str] = field(default_factory=list)
    finished_at: str | None = None
    # The stored request payload (uploaded audio, mostly). Carried out so the
    # console can repeat a transcription without asking for the file again.
    request_ref: str | None = None
    # The request as it was received, exactly as it went into the log row, so the
    # envelope built from a live run and the one read back agree.
    request_snapshot: dict[str, Any] = field(default_factory=dict)


class ModelRouter:
    def __init__(
        self,
        db: Database,
        registry: RegistryService,
        adapters: dict[str, ProviderAdapter],
        blobs: BlobStore,
        defaults: dict[Modality, str | None] | None = None,
        notifier: "Notifier | None" = None,
        fx: FxRates | None = None,
        limits: LimitWatch | None = None,
        queue: ProviderQueue | None = None,
    ) -> None:
        # The line in front of each provider (wave F). A provider nobody capped
        # has no limit in it, so a bare router sends at once.
        self._queue = queue or ProviderQueue()
        self._db = db
        # The rate a run is booked at, and the month's spend against a
        # project's limit. Both have a working default so that a router built
        # bare (the tests) still books roubles from a stored rate and still
        # refuses past a limit; bootstrap passes the configured ones.
        self._fx = fx or FxRates(db, source="off")
        self._limits = limits or LimitWatch(db, notifier)
        self._registry = registry
        self._adapters = adapters
        self._blobs = blobs
        self._defaults = defaults or {}
        # Who to tell when a run fails. Optional: the tests and a bare install
        # run without one, and the router never waits for it (see notify/).
        self._notifier = notifier

    async def resolve(self, request: RouterRequest) -> tuple[ProviderAdapter, RegistryModel]:
        """The model this request would run on right now (first planned attempt)."""
        attempt = (await self.plan(request))[0]
        return attempt.adapter, attempt.model

    async def plan(
        self, request: RouterRequest, *, allow_sync: bool = True
    ) -> list[Attempt]:
        """Ordered attempts: the resolved model first, then policy substitutes.

        Planning up-front keeps dispatch honest: the substitutes are chosen from
        the registry state at the time of the request, not re-derived after each
        failure, so a retry storm cannot walk the whole catalog.

        `allow_sync=False` keeps the dry run off the network — see `explain`.
        """
        policy = request.fallback or FallbackPolicy()
        if request.task is Task.TEXT_TO_EMBEDDINGS:
            self._one_embedder(request, policy)
        enabled = await self._db.get_enabled_provider_ids()
        # Read once per plan. Everything below — the pinned pair, the scan, the
        # ladder — is bounded by it, so no branch can step outside (ADR-0011).
        grant = await self.grant()
        fence = await self.fence()
        # The month's spend against the limit, for a project that has one. With
        # the limit spent, what the scan and the ladder may range over shrinks
        # to the rows that cannot cost money: local and subscription models.
        budget = await self.budget()
        spent = budget is not None and budget.exhausted
        outside = (
            frozenset(await self._db.get_external_provider_ids()) if spent else frozenset()
        )
        open_grant = (
            await self._free_grant(request, grant, fence, outside) if spent else grant
        )
        attempts: list[Attempt] = []
        reference: RegistryModel | None = None
        first_reason: str | None = None

        if request.model_id:
            model, allowed = await self._pinned(
                request.model_id, grant, fence, request.provider_hint
            )
            if not allowed:
                # Before the fallback policy is even looked at: a model the
                # project was not given is not a dead model to step around.
                raise self._not_allowed(request.model_id)
            if model is not None and not _inside(model, fence):
                # Likewise before the policy: stepping to a neighbour would
                # hide that the request was about to leave the perimeter.
                raise self._outside(model.model_id, model.service_provider_id)
            if spent and model is not None and not self._costless(model, outside):
                # The same id may be served free from inside as well, and a
                # caller cannot name the provider of a pinned id: the free row
                # is then the one it gets, as an inside row is for the
                # perimeter. With none, the refusal comes before the policy: a
                # cheaper neighbour is still money the project no longer has,
                # and a free one is a different model than the caller named.
                twin = await self._free_twin(model.model_id, grant, fence, outside)
                if twin is None:
                    assert budget is not None
                    raise self._limit_exceeded(
                        budget, model.model_id, model.service_provider_id
                    )
                model = twin
            reference = model
            if model is not None and not model.supports(request.task):
                # A task mismatch is a caller mistake, not a dead model:
                # substituting would silently answer a different question. This is
                # the check that refuses to edit an image with a model that can
                # only draw one (ADR-0006).
                raise BadRequest(
                    f"Model {model.model_id!r} does not support task {request.task.value}",
                    provider=model.service_provider_id,
                    model_id=model.model_id,
                    hint={"kind": "task_mismatch", "param": "model"},
                )
            problem = self._problem_with(model, request.model_id, enabled)
            if problem is None:
                assert model is not None
                attempts.append(Attempt(self._adapters[model.service_provider_id], model))
            elif not policy.enabled:
                raise problem.error
            else:
                first_reason = problem.reason
        else:
            model = await self._pick_by_hints(
                request, enabled, open_grant, fence, allow_sync=allow_sync
            )
            if model is None:
                held, inside = await self._grant_covers(request, grant, fence)
                if spent and held and inside and not open_grant:
                    # It holds models for the task and every one it could
                    # reach costs money. With a free one that is merely
                    # switched off the answer below is about the provider.
                    assert budget is not None
                    raise self._limit_exceeded(
                        budget, None, request.provider_hint, task=request.task.value
                    )
                if grant is not None and not held:
                    # Not an outage: nothing this project holds can do the
                    # task (on the provider it named), and only the operator
                    # can change that.
                    raise self._not_allowed(
                        None, task=request.task.value, provider=request.provider_hint
                    )
                if held and not inside:
                    # It holds models for the task, and every one of them is
                    # outside. Saying «нет поставщика» would send the reader
                    # looking for an outage.
                    raise self._outside(
                        None, request.provider_hint, task=request.task.value
                    )
                raise RouterError(
                    f"No configured provider available for task {request.task.value}"
                )
            reference = model
            attempts.append(Attempt(self._adapters[model.service_provider_id], model))

        if policy.enabled:
            exclude = {a.model.model_id for a in attempts}
            if request.model_id:
                exclude.add(request.model_id)
            for sub in await self._substitutes(
                request, reference, policy, exclude, open_grant, fence,
                allow_sync=allow_sync,
            ):
                attempts.append(
                    Attempt(
                        self._adapters[sub.service_provider_id],
                        sub,
                        reason=first_reason if not attempts else None,
                    )
                )
                first_reason = None

        if grant is not None:
            for attempt in attempts:
                named = [
                    key for key in attempt.adapter.MODEL_PARAMS if request.params.get(key)
                ]
                if named:
                    # The row is granted; the model the parameter names is not
                    # a row at all, so nothing could have granted it.
                    raise ModelNotAllowed(
                        f"Parameter {named[0]!r} picks a model past the registry "
                        f"({request.params[named[0]]!r}); a project runs "
                        f"{attempt.model.model_id!r} as granted, without it",
                        provider=attempt.model.service_provider_id,
                        model_id=attempt.model.model_id,
                        hint={"kind": "drop_param", "param": named[0]},
                    )

        if not attempts:
            # Fallback was on but the ladder is empty — report the original
            # problem rather than a vague "nothing available".
            raise RouterError(
                f"{first_reason} and no substitute matched policy "
                f"{(request.fallback or FallbackPolicy()).policy!r}"
            )
        if request.required_params or request.openai_messages:
            attempts = self._honouring(request, attempts)
        return attempts

    @staticmethod
    def _one_embedder(request: RouterRequest, policy: FallbackPolicy) -> None:
        """Vectors come from the model the caller named or not at all.

        Two models' vectors cannot be compared. An index filled by one and
        searched with the other answers without an error and finds the wrong
        things, so neither a substitute nor a choice made here is a service.
        """
        if not request.model_id:
            raise BadRequest(
                "Embeddings need a model by name: vectors of different models "
                "cannot be compared, so the router does not choose one",
                hint={"kind": "bad_param", "param": "model"},
            )
        if policy.enabled:
            raise BadRequest(
                "`fallback` is not available for embeddings: vectors of another "
                "model cannot be compared with the ones already stored",
                model_id=request.model_id,
                hint={"kind": "bad_param", "param": "fallback"},
            )

    @staticmethod
    def _honouring(request: RouterRequest, attempts: list[Attempt]) -> list[Attempt]:
        """The attempts that can take the request as it is (ADR-0013): their
        adapter sends every parameter the request cannot do without (`tools`,
        `response_format`), and reads the conversation it was given.

        The model the caller addressed is refused by name. A substitute that
        would drop a parameter or a turn is not a substitute and leaves the
        ladder without a word: answering a function-calling request in prose
        is a different answer, not a fallback.
        """
        plain = (
            request.openai_messages
            and plain_text_messages(request.messages or []) is not None
        )
        kept: list[Attempt] = []
        refused: tuple[Attempt, list[str]] | None = None
        for attempt in attempts:
            missing = unhonoured_params(
                attempt.adapter, request.task, request.required_params, attempt.model
            )
            if request.openai_messages and not attempt.adapter.OPENAI_MESSAGES and not plain:
                missing.append("messages")
            if not missing:
                kept.append(attempt)
            elif refused is None:
                refused = (attempt, missing)
        first = attempts[0]
        if kept and kept[0] is first:
            return kept
        if kept and first.reason is not None:
            # The first attempt was already a substitute; the next one stands
            # in for the same model, for the same reason.
            kept[0].reason = kept[0].reason or first.reason
            return kept
        assert refused is not None
        attempt, missing = refused
        where = (
            f"Model {attempt.model.model_id!r} on provider "
            f"{attempt.model.service_provider_id!r}"
        )
        if missing == ["messages"]:
            what = (
                f"{where} takes a conversation as plain text; this one has pictures, "
                "function calls or tool results in it"
            )
        else:
            names = ", ".join(f"`{name}`" for name in missing if name != "messages")
            what = (
                f"{where} is not sent {names} by this router, and the request "
                "cannot be answered without it"
            )
        raise UnsupportedParameter(
            f"{what}; pick a model on an OpenAI-compatible connection",
            provider=attempt.model.service_provider_id,
            model_id=attempt.model.model_id,
            hint={"kind": "unsupported_parameter", "params": missing, "param": missing[0]},
        )

    @staticmethod
    def _as_read_by(adapter: ProviderAdapter, request: RouterRequest) -> RouterRequest:
        """The request in the form this adapter reads. A conversation in
        OpenAI's shape goes to an adapter that does not speak it as plain
        text; the plan has already refused the ones plain text cannot carry.
        The request itself is not touched: the next attempt may speak it."""
        if not request.openai_messages or adapter.OPENAI_MESSAGES:
            return request
        plain = plain_text_messages(request.messages or [])
        return request if plain is None else replace(request, messages=plain)

    # --- the grant ----------------------------------------------------------
    async def grant(self, caller: Caller | None = None) -> Grant:
        """The pairs the current caller may use; None means all of them.

        Public because the lists a project can read (`list_models`,
        `/registry/models`, the picker tree) are narrowed by the same set that
        bounds its requests — one source, so they cannot disagree.
        """
        caller = caller or current_caller()
        if caller is None or caller.all_models:
            return None
        return frozenset(await self._db.get_granted_pairs(caller.project_id))

    async def fence(self, caller: Caller | None = None) -> Fence:
        """The providers the current caller must not reach; empty for most.

        Public for the reason `grant` is: the lists a project reads are
        narrowed by the same set that bounds its requests.
        """
        caller = caller or current_caller()
        if caller is None or caller.perimeter == FOREIGN:
            return NO_FENCE
        return frozenset(await self._db.get_providers_beyond(caller.perimeter))

    async def budget(self, caller: Caller | None = None) -> Budget | None:
        """Where the current caller stands against its monthly limit; None for
        a caller that has none (the console, code inside this process, most
        projects). One SUM over the project's rows of the month."""
        caller = caller or current_caller()
        if caller is None or caller.limit_rub is None:
            return None
        return await self._limits.budget(caller.project_id, caller.limit_rub)

    def _costless(self, model: RegistryModel, outside: frozenset[str]) -> bool:
        adapter = self._adapters.get(model.service_provider_id)
        return _costless(
            model, outside, subscribed=adapter is not None and adapter.on_subscription
        )

    async def _free_twin(
        self, model_id: str, grant: Grant, fence: Fence, outside: frozenset[str]
    ) -> RegistryModel | None:
        """Another row of the same id that the caller holds and that cannot
        cost money; a live one first."""
        twins = [
            row for row in await self._db.get_registry_models_by_id(model_id)
            if _usable(row, grant, fence) and self._costless(row, outside)
        ]
        twins.sort(key=lambda row: (not row.is_active, row.service_provider_id))
        return twins[0] if twins else None

    async def _free_grant(
        self, request: RouterRequest, grant: Grant, fence: Fence,
        outside: frozenset[str],
    ) -> Grant:
        """The caller's rows for this task that cannot cost money, as a grant.

        Handed to the scan and the ladder in place of the real one while the
        limit is spent, so neither can step onto a paid model. Read from the
        registry's cache, never from the network.
        """
        pool = await self._registry.get_models(task=request.task.value, allow_sync=False)
        return frozenset(
            (m.service_provider_id, m.model_id)
            for m in pool
            if _usable(m, grant, fence) and self._costless(m, outside)
        )

    @staticmethod
    def _limit_exceeded(
        budget: Budget,
        model_id: str | None,
        provider: str | None,
        *,
        task: str | None = None,
    ) -> LimitExceeded:
        limit = budget.limit_rub or 0.0
        what = (
            f"Project {budget.project_id!r} has spent its limit for the month: "
            f"{budget.spent_rub:.2f} of {limit:.2f} RUB"
        )
        until = budget.period.next_start[:10]
        if model_id:
            tail = f"model {model_id!r} can cost money and is refused until {until}"
        else:
            where = f" on provider {provider!r}" if provider else ""
            tail = (
                f"it holds no free model for task {task}{where}, "
                f"and paid ones are refused until {until}"
            )
        return LimitExceeded(
            f"{what}; {tail}; ask the operator",
            provider=provider,
            model_id=model_id,
            hint={
                "kind": "limit_exceeded",
                "project": budget.project_id,
                "limit_rub": limit,
                "spent_rub": round(budget.spent_rub, 4),
                "period_end": budget.period.last_day,
                "resets_at": budget.period.next_start,
                "see": "get_project",
                "ask": "request_change",
            },
        )

    async def _pinned(
        self,
        model_id: str,
        grant: Grant,
        fence: Fence = NO_FENCE,
        provider: str | None = None,
    ) -> tuple[RegistryModel | None, bool]:
        """The row a pinned id means for this caller, and whether it may be used.

        An id can be served by two providers. The registry's own lookup takes
        the first; a project holding the other pair must get the one it was
        granted, not a refusal for the one it was not. The same goes for the
        perimeter: with the id on a server of ours and on a gateway, a
        confined project gets the row it may reach. A row returned from here
        may still be outside — then no inside one exists, and the caller of
        this method refuses it as `outside_perimeter`.

        A caller that names the provider as well means that pair, and gets it
        when it may use it: this is how one model served by two connections is
        told apart (`provider/model` on `/v1`, ADR-0013). A pair it may not
        use falls through to the rules above, as if no provider were named.
        """
        if provider:
            named = await self._db.get_registry_model(provider, model_id)
            if named is not None and _usable(named, grant, fence):
                return named, True
        model = await self._db.get_registry_model_by_id(model_id, active_only=False)
        if grant is None:
            if model is None or _inside(model, fence):
                return model, True
            twins = [
                r for r in await self._db.get_registry_models_by_id(model_id)
                if _inside(r, fence)
            ]
            return (twins or [model])[0], True
        if model is not None and _usable(model, grant, fence):
            return model, True
        providers = sorted(p for p, m in grant if m == model_id)
        if not providers:
            return None, False
        rows = [await self._db.get_registry_model(p, model_id) for p in providers]
        # Granted, whether or not the registry still has a row: with none the
        # answer is `unknown_model`, with only retired ones `model_retired`,
        # both accurate. A live row wins over a retired one, in provider order;
        # an inside row wins over an outside one before either.
        known = [r for r in rows if r is not None]
        known.sort(key=lambda r: (not _inside(r, fence), not r.is_active))
        return (known or [None])[0], True

    @staticmethod
    def _not_allowed(
        model_id: str | None, *, task: str | None = None, provider: str | None = None
    ) -> ModelNotAllowed:
        caller = current_caller()
        project = caller.project_id if caller else None
        if model_id:
            what = f"Model {model_id!r} is not granted to project {project!r}"
        else:
            where = f" on provider {provider!r}" if provider else ""
            what = f"Project {project!r} has no model granted for task {task}{where}"
        return ModelNotAllowed(
            f"{what}; ask the operator",
            model_id=model_id,
            # `get_project` lists what the project does hold.
            hint={"kind": "not_granted", "project": project, "see": "get_project",
                  "ask": "request_change"},
        )

    @staticmethod
    def _outside(
        model_id: str | None, provider: str | None, *, task: str | None = None
    ) -> OutsidePerimeter:
        caller = current_caller()
        project = caller.project_id if caller else None
        border = caller.perimeter if caller else FOREIGN
        if model_id:
            what = (
                f"Model {model_id!r} is served by {provider!r}, outside the "
                f"{border} perimeter project {project!r} is confined to"
            )
        else:
            where = f" on provider {provider!r}" if provider else ""
            what = (
                f"Project {project!r} is confined to the {border} perimeter and every "
                f"model it holds for task {task}{where} is outside it"
            )
        return OutsidePerimeter(
            f"{what}; ask the operator",
            provider=provider,
            model_id=model_id,
            hint={"kind": "outside_perimeter", "project": project,
                  "perimeter": border, "see": "get_project",
                  "ask": "request_change"},
        )

    async def _grant_covers(
        self, request: RouterRequest, grant: Grant, fence: Fence = NO_FENCE
    ) -> tuple[bool, bool]:
        """Whether any granted row can do this task, on the provider the
        request named if it named one — and whether any of those is inside the
        caller's perimeter. A `run_cli` call from a project that holds no CLI
        engine lands here: the hint is the engine."""
        pool = await self._registry.get_models(
            task=request.task.value, provider=request.provider_hint, allow_sync=False
        )
        held = [m for m in pool if _granted(m, grant)]
        return bool(held), any(_inside(m, fence) for m in held)

    async def _pick_by_hints(
        self,
        request: RouterRequest,
        enabled: set[str],
        grant: Grant = None,
        fence: Fence = NO_FENCE,
        *,
        allow_sync: bool = True,
    ) -> RegistryModel | None:
        """Task (+ tier/provider hints) selection, then the per-group default."""
        # A configured per-group default (DEFAULT_*_MODEL) outranks the price
        # scan — but only when the caller expressed no preference at all: any
        # hint means they are choosing, and the scan is how choices are
        # honoured. Without this, which of two same-tier unpriced rows answers
        # an unhinted request is decided by their model_id sort — an accident,
        # not a setting.
        if not request.tier and not request.provider_hint:
            default_id = self._defaults.get(request.modality)
            if default_id:
                model = await self._db.get_registry_model_by_id(default_id)
                if (
                    model is not None
                    and _usable(model, grant, fence)
                    and request.task in model.tasks
                    and self._problem_with(model, default_id, enabled) is None
                ):
                    return model

        candidates = await self._registry.get_models(
            task=request.task.value,
            tier=request.tier,
            provider=request.provider_hint,
            allow_sync=allow_sync,
        )
        candidates = [
            m for m in candidates
            if m.service_provider_id in enabled and _usable(m, grant, fence)
        ]
        candidates.sort(key=self._candidate_sort_key(request))
        for model in candidates:
            adapter = self._adapters.get(model.service_provider_id)
            if adapter is not None and adapter.is_configured():
                return model

        default_id = self._defaults.get(request.modality)
        if default_id:
            model = await self._db.get_registry_model_by_id(default_id)
            if (
                model is not None
                and _usable(model, grant, fence)
                and self._problem_with(model, default_id, enabled) is None
            ):
                return model
        return None

    def _problem_with(
        self, model: RegistryModel | None, model_id: str, enabled: set[str]
    ) -> _Problem | None:
        """Why this model cannot run, phrased for both the error and the log."""
        if model is None:
            return _Problem(
                f"model_id {model_id!r} is not in the registry",
                UnknownModel(f"Unknown model_id: {model_id!r}", model_id=model_id),
            )
        if not model.is_active:
            when = f" on {model.deprecated_at}" if model.deprecated_at else ""
            return _Problem(
                f"model {model_id!r} was retired by its provider{when}",
                ModelRetired(
                    f"Model {model_id!r} is retired (deprecated{when})",
                    provider=model.service_provider_id,
                    model_id=model_id,
                    hint={"kind": "pick_model", "action": "choose an active model"},
                ),
            )
        provider = model.service_provider_id
        adapter = self._adapters.get(provider)
        if adapter is None:
            return _Problem(
                f"no adapter for provider {provider!r}",
                RouterError(f"No adapter for provider {provider!r}", provider=provider),
            )
        if provider not in enabled:
            return _Problem(
                f"provider {provider!r} is disabled",
                ProviderDisabled(
                    f"Provider {provider!r} is disabled",
                    provider=provider,
                    model_id=model_id,
                    hint={"kind": "enable_provider", "target": provider},
                ),
            )
        if not adapter.is_configured():
            return _Problem(
                f"provider {provider!r} is not configured",
                NotConfigured(
                    f"Provider {provider!r} is not configured",
                    provider=provider,
                    model_id=model_id,
                    # Name the variable, never its value: the operator's next
                    # step is to set it, and the console must not leak secrets.
                    hint={
                        "kind": "env_var",
                        "env_var": adapter.env_var,
                        "target": provider,
                    },
                ),
            )
        return None

    async def _ladder(
        self,
        request: RouterRequest,
        reference: RegistryModel | None,
        policy: FallbackPolicy,
        exclude: set[str],
        grant: Grant = None,
        fence: Fence = NO_FENCE,
        *,
        allow_sync: bool = True,
    ) -> list[Candidate]:
        """Every model the policy considered, in ladder order, with a verdict.

        Dispatch only needs the eligible head of this list, but the console needs
        the whole thing: "почему запрос ушёл не на ту модель" is answered by the
        rows that were dropped, not by the one that won.
        """
        enabled = await self._db.get_enabled_provider_ids()
        pool = await self._registry.get_models(
            task=request.task.value, allow_sync=allow_sync
        )
        # The ladder is ordered by the rate of *this task's* billing group. A sum
        # of the two token rates is zero for every image, audio and video row, so
        # ordering by it meant «дешевле» ranked by model_id.
        group = request.task.billing_group
        # At the rates in force now, so that «дешевле» compares what the two rows
        # would actually charge for this request. A row in its peak hours really
        # is the more expensive one, and a ladder built on the base rate would
        # step onto it saying the opposite.
        now = datetime.now(timezone.utc)
        ref = reference.priced_at(now).ladder_price(group) if reference is not None else None

        considered: list[Candidate] = []
        eligible: list[Candidate] = []
        for model in pool:
            if model.model_id in exclude:
                continue
            if not _usable(model, grant, fence):
                # Not a rejected candidate — not a candidate. A fallback that
                # leaves the grant is the leak the grant exists to prevent, and
                # the dry run must not list rows the project cannot see. A
                # fallback that leaves the perimeter is the same leak, of data.
                continue
            price = model.priced_at(now).ladder_price(group)
            adapter = self._adapters.get(model.service_provider_id)
            if model.price_is_unknown:
                # A price ladder cannot place a model whose price nobody knows,
                # and stepping "one cheaper" onto it would be a guess.
                verdict, why = "filtered", "цены нет, на лестницу не ставится"
            elif not self._in_scope(model, reference, request, policy.scope):
                verdict, why = "filtered", "вне области подстановки"
            elif model.service_provider_id not in enabled:
                verdict, why = "filtered", "поставщик выключен"
            elif adapter is None or not adapter.is_configured():
                verdict, why = "filtered", "поставщик не настроен"
            elif ref is not None and policy.policy == FallbackPolicy.CHEAPER and price >= ref:
                verdict, why = "filtered", "не дешевле опорной"
            elif ref is not None and policy.policy == FallbackPolicy.PRICIER and price <= ref:
                verdict, why = "filtered", "не дороже опорной"
            else:
                verdict, why = "eligible", ""
            candidate = Candidate(model=model, verdict=verdict, why=why, price=price)
            considered.append(candidate)
            if verdict == "eligible":
                eligible.append(candidate)

        eligible.sort(key=lambda c: (c.price, c.model.model_id))
        if ref is None:
            # Nothing to step from (the id was never in the registry): the
            # cheapest working model is the least surprising answer.
            ordered = eligible
        elif policy.policy == FallbackPolicy.CHEAPER:
            ordered = list(reversed(eligible))  # closest step down first
        elif policy.policy == FallbackPolicy.PRICIER:
            ordered = eligible
        else:  # SAME: nearest price in either direction, cheaper on a tie
            ordered = sorted(eligible, key=lambda c: (abs(c.price - ref), c.price))
        for rank, candidate in enumerate(ordered, start=1):
            candidate.rank = rank
            candidate.why = (
                "ближайшая ступень" if rank <= max(policy.max_steps, 0) else "дальше по лестнице"
            )
        rejected = [c for c in considered if c.verdict == "filtered"]
        return ordered + sorted(rejected, key=lambda c: (c.price, c.model.model_id))

    async def _substitutes(
        self,
        request: RouterRequest,
        reference: RegistryModel | None,
        policy: FallbackPolicy,
        exclude: set[str],
        grant: Grant = None,
        fence: Fence = NO_FENCE,
        *,
        allow_sync: bool = True,
    ) -> list[RegistryModel]:
        """Walk the price ladder in the direction the policy asked for."""
        if policy.max_steps <= 0:
            return []
        ladder = await self._ladder(
            request, reference, policy, exclude, grant, fence, allow_sync=allow_sync
        )
        chosen = [c.model for c in ladder if c.verdict == "eligible"]
        return chosen[: policy.max_steps]

    @staticmethod
    def _in_scope(
        model: RegistryModel,
        reference: RegistryModel | None,
        request: RouterRequest,
        scope: str,
    ) -> bool:
        if scope == "any":
            return True
        if scope == "vendor":
            if reference is not None:
                return model.model_provider == reference.model_provider
            return True
        # "provider": stay with the service provider the caller was using.
        pinned = reference.service_provider_id if reference else request.provider_hint
        return pinned is None or model.service_provider_id == pinned

    @staticmethod
    def _candidate_sort_key(request: RouterRequest):
        requested_tier = request.tier
        # One clock for the whole sort: rates read model by model could straddle
        # the edge of a peak window and order the pool by two different price
        # lists, which is not an ordering at all.
        now = datetime.now(timezone.utc)

        def key(m: RegistryModel) -> tuple:
            # When a tier is requested, exact matches first; otherwise prefer
            # cheaper tiers, then cheaper absolute price. Models whose price is
            # simply unknown go last: their zeros are missing data, not a bargain.
            tier_rank = 0 if (requested_tier and m.tier == requested_tier) else 1
            priced = m.priced_at(now)
            return (
                1 if m.price_is_unknown else 0,
                tier_rank,
                _TIER_ORDER.get(m.tier, 99),
                priced.prompt_price + priced.completion_price,
                # Equal so far, and the caller named the provider: its own order
                # is its default (ADR-0014). Without a named provider the ranks
                # of two catalogs say nothing about each other.
                m.catalog_rank
                if request.provider_hint and m.catalog_rank is not None
                else _UNRANKED,
                m.model_id,
            )

        return key

    async def explain(self, request: RouterRequest) -> dict[str, Any]:
        """The dry run: what would happen, without anything happening.

        Two properties this owes the caller. It never touches the network — the
        button says "ничего не отправляем и не тратим", and a plan that quietly
        polls eight catalogs breaks that promise. And when there is nothing to
        run it still answers successfully, describing the problem: "почему
        запрос не ушёл" is exactly the case the screen exists for.
        """
        policy = request.fallback or FallbackPolicy()
        enabled = await self._db.get_enabled_provider_ids()
        grant = await self.grant()
        fence = await self.fence()
        budget = await self.budget()
        spent = budget is not None and budget.exhausted
        outside = (
            frozenset(await self._db.get_external_provider_ids()) if spent else frozenset()
        )
        open_grant = (
            await self._free_grant(request, grant, fence, outside) if spent else grant
        )

        requested: RegistryModel | None = None
        problem: _Problem | None = None
        if request.model_id:
            requested, allowed = await self._pinned(
                request.model_id, grant, fence, request.provider_hint
            )
            if not allowed:
                problem = _Problem(
                    f"модель {request.model_id!r} не выдана проекту",
                    self._not_allowed(request.model_id),
                )
            elif requested is not None and not _inside(requested, fence):
                problem = _Problem(
                    f"модель {request.model_id!r} у поставщика за периметром, "
                    "проекту туда нельзя",
                    self._outside(requested.model_id, requested.service_provider_id),
                )
            elif (
                spent
                and requested is not None
                and not self._costless(requested, outside)
                and await self._free_twin(requested.model_id, grant, fence, outside) is None
            ):
                assert budget is not None
                problem = _Problem(
                    "месячный лимит проекта израсходован, платная модель "
                    f"{request.model_id!r} до {budget.period.next_start[:10]} недоступна",
                    self._limit_exceeded(
                        budget, requested.model_id, requested.service_provider_id
                    ),
                )
            elif requested is not None and not requested.supports(request.task):
                problem = _Problem(
                    # The task, not the group: «не поддерживает модальность image»
                    # was both the wrong word and the wrong fact — the model does
                    # bill in that group, it just cannot do this with it.
                    f"модель {request.model_id!r} не умеет "
                    f"{request.task.value}",
                    RouterError("task mismatch"),
                )
            else:
                problem = self._problem_with(requested, request.model_id, enabled)

        attempts: list[Attempt] = []
        blocked: str | None = None
        try:
            attempts = await self.plan(request, allow_sync=False)
        except RouterError as exc:
            blocked = str(exc)

        exclude = {request.model_id} if request.model_id else set()
        ladder = await self._ladder(
            request, requested, policy, exclude, open_grant, fence, allow_sync=False
        )

        will_call = attempts[0].model if attempts else None
        # The estimate is in the currency the provider prices in, and a row
        # booked through a factor has no figure before the answer.
        will_call_provider = (
            await self._db.get_service_provider(will_call.service_provider_id)
            if will_call is not None
            else None
        )
        pool_total = sum(
            1
            for m in await self._registry.get_models(
                task=request.task.value, allow_sync=False
            )
            if _usable(m, grant, fence)
        )
        return {
            "task": request.task.value,
            "modality": request.modality.value,
            "requested": _pair(requested) if requested else (
                {"provider": request.provider_hint, "model_id": request.model_id}
                if request.model_id
                else None
            ),
            "problem": problem.reason if problem else None,
            "blocked": blocked,
            "policy": {
                "policy": policy.policy,
                "scope": policy.scope,
                "max_steps": policy.max_steps,
            },
            "considered": pool_total,
            "eligible": sum(1 for c in ladder if c.verdict == "eligible"),
            "candidates": [
                {
                    "rank": c.rank,
                    "provider": c.model.service_provider_id,
                    "model_id": c.model.model_id,
                    "price_per_1m": round(c.price * 1e6, 6),
                    "price_source_kind": c.model.price_source_kind,
                    "verdict": c.verdict,
                    "why": c.why,
                }
                for c in ladder[:20]
            ],
            "will_call": _pair(will_call) if will_call else None,
            "estimate": self._estimate(
                request, will_call,
                currency=will_call_provider.currency if will_call_provider else "USD",
                provider_factor=(
                    will_call_provider.cost_factor if will_call_provider else None
                ),
                names_debit=bool(will_call_provider and will_call_provider.caps_price),
                is_rented=bool(
                    will_call and await self._is_rented(will_call.service_provider_id)
                ),
            ),
            "plan": [
                {
                    "provider": a.model.service_provider_id,
                    "model_id": a.model.model_id,
                    "reason": a.reason,
                }
                for a in attempts
            ],
        }

    def _estimate(
        self,
        request: RouterRequest,
        model: RegistryModel | None,
        *,
        currency: str = "USD",
        provider_factor: float | None = None,
        names_debit: bool = False,
        is_rented: bool = False,
    ) -> dict[str, Any]:
        """A price before the money is spent, in the provider's `currency`.

        The prompt is measured; the answer cannot be, so a fixed assumption is
        used and stated. For the modalities with no pricing method at all the
        answer is "неизвестна" — never a confident zero (§7.5).
        """
        out = self._estimate_native(request, model, provider_factor, names_debit)
        if is_rented and out["source"] in ("unpriced", "computed", "estimated") and not out["value"]:
            out = {
                "value": 0.0, "source": "rent",
                "assumption": "поставщик оплачен помесячно, отдельной цены у запроса нет",
            }
        return out | {"currency": currency}

    def _estimate_native(
        self,
        request: RouterRequest,
        model: RegistryModel | None,
        provider_factor: float | None,
        names_debit: bool = False,
    ) -> dict[str, Any]:
        if model is None:
            return {"value": None, "source": "unpriced", "assumption": None}
        if names_debit and not model.price_is_verified and request.modality in (
            Modality.CHAT, Modality.IMAGE,
        ):
            return {
                "value": None,
                "source": "provider",
                "assumption": "считается после ответа: поставщик называет в нём своё списание",
            }
        if model.cost_factor is not None or (
            provider_factor is not None and not model.price_is_verified
        ):
            # Booked from what the provider reports once it has answered, so
            # there is a method and no figure yet. Not `unpriced`: the run
            # will have a cost.
            # The factor itself is not printed: the dry run answers a project
            # too, and the number is on the model's card for the operator.
            own = model.cost_factor is not None
            return {
                "value": None,
                "source": "provider" if own else "estimated",
                "assumption": (
                    "считается после ответа: сумма, которую назовёт поставщик, "
                    f"умноженная на множитель {'модели' if own else 'подключения'}"
                ),
            }
        if model.price_is_unknown:
            return {
                "value": None,
                "source": "unpriced",
                "assumption": "у модели нет цены в реестре",
            }
        # Quoted at the rate in force right now: a price the screen shows at
        # 02:00 UTC and the log then doubles is worse than no price at all. The
        # note says so, because the same run an hour later costs half as much.
        factor = model.price_factor_at()
        peak = (
            f"; сейчас {model.price_schedule.label} ×{factor:g}"
            if factor != 1.0 and model.price_schedule
            else ""
        )
        model = model.priced_at()
        group = request.modality
        if group in PER_UNIT_GROUPS:
            spec, per_unit = billing_unit(model, group)
            if not per_unit:
                return {
                    "value": None,
                    "source": "unpriced",
                    "assumption": "для этой группы тарификации ставки в реестре нет",
                }
            return {
                "value": per_unit,
                "source": "computed" if model.price_is_verified else "estimated",
                "assumption": spec.per_unit + peak,
            }
        text = request.text or json.dumps(
            request.messages or request.inputs or [], ensure_ascii=False
        )
        # Four characters to a token is the usual rule of thumb; it is a rough
        # figure and the screen says so rather than implying precision.
        prompt_tokens = max(1, len(text) // 4)
        embeds = request.task is Task.TEXT_TO_EMBEDDINGS
        completion_tokens = 0 if embeds else _ASSUMED_COMPLETION_TOKENS
        value = (
            prompt_tokens * model.prompt_price + completion_tokens * model.completion_price
        )
        return {
            "value": value,
            "source": "computed" if model.price_is_verified else "estimated",
            "assumption": (
                f"промпт ≈{prompt_tokens} токенов (по длине текста)"
                + ("" if embeds else f", ответ {completion_tokens} токенов") + peak
            ),
        }

    async def dispatch(
        self, request: RouterRequest, *, steps_out: list[dict[str, Any]] | None = None
    ) -> DispatchResult:
        """Execute one request, from planning to the logged row.

        `steps_out` is the live timeline: pass a list and it fills up as the run
        proceeds, which is how the run registry answers "что сейчас происходит"
        without waiting for the result.
        """
        t0 = time.monotonic()
        caller = current_caller()
        if caller is not None:
            # The row is booked to the project the gate resolved, and a provider
            # that asks who the application is hears the project's own site and
            # name. Whatever the request body said about either is dropped here,
            # once, for every entry point.
            request.project_id = caller.project_id
            request.app_url, request.app_name = caller.app_url, caller.app_name
        # Wall clock as well, because `t0` cannot say what hour it is and a row
        # with peak-hour pricing is charged by the clock. Taken at the start: a
        # long run that crosses into the peak is billed the rate it was quoted.
        started_at = datetime.now(timezone.utc)
        # Persist large request payloads up-front so they survive failures.
        request_ref = self._persist_request_attachment(request)
        # Built once and written by every path out of here, including the ones
        # that fail: an entry that says nothing about the request is exactly the
        # entry an operator opens after a failure.
        request_json = self._request_snapshot(request, request_ref)
        request_text = self._truncate_request_text(request, request_json)
        steps = steps_out if steps_out is not None else []
        dropped = 0

        def step(kind: str, title: str, **detail: Any) -> dict[str, Any]:
            nonlocal dropped
            entry = {
                "at_ms": int((time.monotonic() - t0) * 1000),
                "kind": kind,
                "title": title,
                **detail,
            }
            # A CLI engine can print thousands of events. The timeline is stored
            # in the log row and re-read on every inspector open, so it is
            # capped — with the count of what was left out, because a silently
            # shortened timeline reads like a run that stopped early.
            if len(steps) < _MAX_STEPS:
                steps.append(entry)
            else:
                dropped += 1
            return entry

        # The row exists before the provider is called: a run in flight has to be
        # visible in the log (and to a second browser tab), and a service that
        # dies mid-run must leave a row that says so rather than nothing at all.
        log_id = await self._db.log_request(
            RequestLogRecord(
                external_user_id=request.external_user_id,
                modality=request.modality.value,
                task=request.task.value,
                service_provider_id=request.provider_hint,
                model_id=request.model_id,
                status="running",
                request_text=request_text,
                request_ref=request_ref,
                request_json=request_json,
                cost_source="cost_unknown",
                channel=request.channel,
                tool=request.tool,
                client_id=request.client_id,
                client_request_id=request.client_request_id,
                batch_id=request.batch_id,
                app=request.app,
                project_id=request.project_id,
            )
        )

        step("log", "запись журнала открыта", log_id=log_id)

        def _sink(event: dict[str, Any]) -> None:
            detail = dict(event)
            step(detail.pop("kind", "progress"), detail.pop("title", ""), **detail)

        sink_token = progress.set_sink(_sink)
        try:
            return await self._dispatch_inner(
                request, log_id, steps, step, t0, request_text, request_ref, request_json,
                lambda: dropped, started_at,
            )
        except asyncio.CancelledError:
            # Cancellation is an outcome, not an absence of one: the provider may
            # have run the request already, so the row says "прервано" and marks
            # the cost unknown instead of recording a confident zero.
            await self._db.finish_request_log(
                log_id,
                RequestLogRecord(
                    external_user_id=request.external_user_id,
                    modality=request.modality.value,
                    task=request.task.value,
                    service_provider_id=request.provider_hint,
                    model_id=request.model_id,
                    status="cancelled",
                    error_message="Прогон отменён оператором",
                    request_text=request_text,
                    request_ref=request_ref,
                    request_json=request_json,
                    cost_source="cost_unknown",
                    latency_ms=int((time.monotonic() - t0) * 1000),
                    channel=request.channel,
                    tool=request.tool,
                    client_id=request.client_id,
                    client_request_id=request.client_request_id,
                    batch_id=request.batch_id,
                    app=request.app,
                    project_id=request.project_id,
                    plan_json=_steps_json(steps, dropped),
                    finished_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                ),
            )
            raise
        finally:
            progress.reset_sink(sink_token)

    async def _dispatch_inner(
        self,
        request: RouterRequest,
        log_id: int,
        steps: list[dict[str, Any]],
        step,
        t0: float,
        request_text: str | None,
        request_ref: str | None,
        request_json: dict[str, Any] | None,
        dropped,
        # When the run started, in wall-clock UTC. Only the peak-hour rows read
        # it, and they need the hour rather than the elapsed milliseconds `t0`
        # carries. Defaulted so a caller that has no clock still prices at now.
        started_at: datetime | None = None,
    ) -> DispatchResult:
        try:
            attempts = await self.plan(request)
        except RouterError as exc:
            step("plan", "plan failed", error=str(exc))
            await self._log_error(
                request, None, request_text, request_ref, request_json, exc, t0, steps=steps,
                row_id=log_id, dropped=dropped(),
            )
            raise
        step(
            "plan",
            "plan built",
            planned=[
                {"provider": a.model.service_provider_id, "model_id": a.model.model_id}
                for a in attempts
            ],
        )

        response: RouterResponse | None = None
        model: RegistryModel | None = None
        used_adapter: ProviderAdapter | None = None
        reason: str | None = None  # why we are not on the originally chosen model
        requested_model_id: str | None = None
        http_trace: list[dict[str, Any]] = []
        for index, attempt in enumerate(attempts):
            model = attempt.model
            if index or attempt.reason:
                requested_model_id = request.model_id or attempts[0].model.model_id
                reason = attempt.reason or reason
                logger.info(
                    "Fallback: %s -> %s (%s)", requested_model_id, model.model_id, reason
                )
            last = index == len(attempts) - 1
            attempt_step_index = len(steps)
            step(
                "attempt",
                f"attempt {index + 1}",
                provider=model.service_provider_id,
                model_id=model.model_id,
                reason=attempt.reason or (reason if index else None),
                status="running",
            )
            start_http_trace()
            try:
                async with self._queue.slot(
                    model.service_provider_id, attempt.adapter
                ) as waited:
                    if waited is not None:
                        steps[attempt_step_index].update(queued_ms=int(waited * 1000))
                    # The connection may have been edited while the request
                    # stood in line, and the adapter planned with is then closed.
                    attempt.adapter = self._adapters.get(
                        model.service_provider_id, attempt.adapter
                    )
                    response = await attempt.adapter.generate(
                        self._as_read_by(attempt.adapter, request), model
                    )
                http_trace = take_http_trace()
                used_adapter = attempt.adapter
                steps[attempt_step_index].update(status="ok", retries=http_trace)
                break
            except FALLBACK_TRIGGERS as exc:
                http_trace = take_http_trace()
                if isinstance(exc, ProviderBusy):
                    # The line is the server's, not the model's: another model
                    # on it would stand in the same one for as long again.
                    attempts[index + 1:] = [
                        a for a in attempts[index + 1:]
                        if a.model.service_provider_id != model.service_provider_id
                    ]
                    last = index == len(attempts) - 1
                steps[attempt_step_index].update(
                    status="error", retries=http_trace, error=f"{type(exc).__name__}: {exc}"
                )
                await self._log_error(
                    request, model, request_text, request_ref, request_json, exc, t0,
                    requested_model_id=requested_model_id, fallback_reason=reason,
                    steps=steps, http_trace=http_trace,
                    # Only the last attempt closes the run's own row. An earlier
                    # failure that a fallback recovered from is its own log
                    # entry, as it has been since the fallback policy landed.
                    row_id=log_id if last else None, dropped=dropped(),
                )
                if last:
                    raise
                # The next attempt carries the failure that caused it.
                reason = f"{model.model_id} failed: {type(exc).__name__}: {exc}"
            except RouterError as exc:
                http_trace = take_http_trace()
                steps[attempt_step_index].update(
                    status="error", retries=http_trace, error=f"{type(exc).__name__}: {exc}"
                )
                await self._log_error(
                    request, model, request_text, request_ref, request_json, exc, t0,
                    requested_model_id=requested_model_id, fallback_reason=reason,
                    steps=steps, http_trace=http_trace,
                    row_id=log_id, dropped=dropped(),
                )
                raise
            except Exception as exc:  # normalize unexpected failures
                http_trace = take_http_trace()
                steps[attempt_step_index].update(
                    status="error", retries=http_trace, error=f"{type(exc).__name__}: {exc}"
                )
                normalized = RouterError(str(exc))
                await self._log_error(
                    request, model, request_text, request_ref, request_json, normalized, t0,
                    requested_model_id=requested_model_id, fallback_reason=reason,
                    steps=steps, http_trace=http_trace,
                    row_id=log_id, dropped=dropped(),
                )
                raise normalized from exc

        assert response is not None and model is not None and used_adapter is not None
        internal = (response.raw_meta or {}).get("fallback_reason")
        if internal:
            # A substitution made *inside* one attempt: codex-oauth swapping the
            # text model that leads an image request when the backend retires
            # it. The row the caller addressed did answer, so `model` is right;
            # the reason travels the same fields a ladder fallback uses, because
            # a silent substitution is the one thing this file forbids.
            requested_model_id = requested_model_id or model.model_id
            reason = f"{reason}; {internal}" if reason else str(internal)
            step("fallback", "substituted inside the provider", reason=str(internal))
        latency_ms = int((time.monotonic() - t0) * 1000)
        response_ref = self._persist_response_attachment(response)
        step("response", "response parsed", finish_reason=_finish_reason(response))
        if response_ref:
            step("blob", "response file stored", ref=response_ref)

        meta = response.raw_meta or {}
        cost = await self._price(request, model, response, started_at)
        step(
            "cost", "cost computed", cost_usd=cost.cost_usd, cost_source=cost.cost_source,
            cost_rub=cost.cost_rub, currency=cost.currency,
        )
        if cost.price_factor != 1.0:
            # The rates in the breakdown are not the ones in the price table, and
            # the timeline is where an operator goes to find out why.
            step(
                "cost",
                f"{cost.price_factor_label} ×{cost.price_factor:g}",
                price_factor=cost.price_factor,
            )

        finished_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        rec = RequestLogRecord(
            external_user_id=request.external_user_id,
            modality=request.modality.value,
            task=request.task.value,
            service_provider_id=model.service_provider_id,
            model_provider=model.model_provider,
            model_id=model.model_id,
            status="ok",
            request_text=request_text,
            request_ref=request_ref,
            request_json=request_json,
            response_text=_answer_text(response),
            response_ref=response_ref,
            prompt_tokens=response.usage.prompt_tokens,
            completion_tokens=response.usage.completion_tokens,
            total_tokens=response.usage.total_tokens,
            cache_read_tokens=response.usage.cache_read_tokens,
            cache_write_tokens=response.usage.cache_write_tokens,
            reasoning_tokens=response.usage.reasoning_tokens,
            audio_seconds=response.usage.audio_seconds,
            compute_seconds=response.usage.compute_seconds,
            images=response.usage.images,
            characters=response.usage.characters,
            usage_raw=response.usage.raw,
            cost_usd=cost.cost_usd,
            cost_source=cost.cost_source,
            pricing_mode=cost.pricing_mode,
            latency_ms=latency_ms,
            finish_reason=_finish_reason(response),
            requested_model_id=requested_model_id,
            fallback_reason=reason,
            channel=request.channel,
            tool=request.tool,
            client_id=request.client_id,
            client_request_id=request.client_request_id,
            batch_id=request.batch_id,
            app=request.app,
            project_id=request.project_id,
            attempts=max(len(http_trace), 1),
            provider_status=_last_status(http_trace),
            provider_request_id=_provider_request_id(meta),
            provider_cost_usd=_float_or_none(meta.get("provider_cost_usd")),
            cost_rub=cost.cost_rub,
            cost_currency=cost.currency,
            fx_rate=cost.fx_rate,
            fx_date=cost.fx_date,
            session_id=meta.get("session_id"),
            return_code=meta.get("return_code"),
            finished_at=finished_at,
        )
        step("log", "logged", log_id=log_id, channel=request.channel)
        # The timeline is stored with the row, so opening the entry a week later
        # replays the same steps the operator watched go by.
        rec.plan_json = _steps_json(steps, dropped())
        await self._db.finish_request_log(log_id, rec)
        # An answer is the only proof the model id is real (ADR-0008). Written
        # after the row is closed, and only for a row that has no date yet, so a
        # provider in daily use pays for this once.
        if model.confirmed_at is None:
            await self._db.confirm_registry_model(
                model.service_provider_id, model.model_id, finished_at
            )
        # The row is written, so the month's sum includes it: was a share of
        # the limit crossed by this request? Only for a project that has a
        # limit and a run that cost something; never raises.
        caller = current_caller()
        if cost.cost_rub and request.project_id and caller is not None and caller.limit_rub:
            await self._limits.after_spend(request.project_id)
        return DispatchResult(
            response=response,
            cost=cost,
            log_id=log_id,
            requested_model_id=requested_model_id,
            fallback_reason=reason,
            latency_ms=latency_ms,
            attempts=rec.attempts or 1,
            provider_status=rec.provider_status,
            provider_request_id=rec.provider_request_id,
            finish_reason=rec.finish_reason,
            steps=steps,
            # The row, not just the adapter: a knob an operator allowed through
            # `extra_params` must not be reported as ignored on the run that
            # honoured it. Plus what the adapter itself dropped against the
            # model's own schema — text sent to a promptless background remover
            # ends up there, and without this line the caller has no way to see
            # their instruction went nowhere.
            ignored_params=list(dict.fromkeys(
                ignored_params(used_adapter, request.task, request.params, model)
                + list(meta.get("dropped_params") or [])
            )),
            finished_at=finished_at,
            request_ref=request_ref,
            request_snapshot=request_json or {},
        )

    # --- blob / text helpers -------------------------------------------
    def _persist_request_attachment(self, request: RouterRequest) -> str | None:
        """Store every uploaded payload; answer with the first ref for the column.

        Two things it must not do, both of which it used to. Stop at the first
        attachment — editing an image with a mask sends two, and the second would
        never reach the store, so the entry could not be replayed. And re-save a
        payload that is already stored: the console uploads once and then passes
        a ref, so a run against three models wrote three more copies of the same
        file and pointed the log at the last of them.
        """
        first_ref: str | None = None
        for att in request.attachments:
            if att.data and not att.ref:
                att.ref = self._blobs.save(att.data, att.mime)
            if first_ref is None and att.ref:
                first_ref = att.ref
        return first_ref

    def _persist_response_attachment(self, response: RouterResponse) -> str | None:
        first_ref: str | None = None
        for att in response.attachments:
            if att.data and not att.ref:
                att.ref = self._blobs.save(att.data, att.mime)
            if first_ref is None and att.ref:
                first_ref = att.ref
        return first_ref

    @staticmethod
    def _request_snapshot(
        request: RouterRequest, request_ref: str | None
    ) -> dict[str, Any]:
        """The request as it arrived, in the shape the console's «Запрос» tab shows.

        Stored with the row instead of being reconstructed later: the registry,
        the defaults and the fallback policy all move, so a request re-derived
        against today's configuration is not the request that ran.

        Long payloads are cut here and the cut is stated. A chat history is
        unbounded, and this column is read back on every inspector open.
        """
        text = request.text
        messages: list[dict[str, Any]] | None = None
        dropped_messages = 0
        if request.messages:
            messages = []
            kept = _Snapshot(_MESSAGES_BUDGET)
            for message in request.messages[:_MAX_MESSAGES]:
                messages.append(
                    kept.message(message) if isinstance(message, dict) else kept.copy(message)
                )
            dropped_messages = len(request.messages) - len(messages)

        fallback = request.fallback
        return {
            "task": request.task.value,
            "modality": request.modality.value,
            "external_user_id": request.external_user_id,
            # What the caller asked for, before routing had its say. The model
            # that actually ran is on the row itself.
            "model_id": request.model_id,
            "tier": request.tier,
            "provider_hint": request.provider_hint,
            "text": (text[:_TEXT_TRUNCATE] if text is not None else None),
            "text_truncated": bool(text and len(text) > _TEXT_TRUNCATE),
            "messages": messages,
            "dropped_messages": dropped_messages,
            "inputs": (
                _Snapshot(_INPUTS_BUDGET).copy(request.inputs) if request.inputs else None
            ),
            "inputs_count": len(request.inputs) if request.inputs else None,
            "params": _Snapshot(_PARAMS_BUDGET).copy(dict(request.params or {})),
            "fallback": (
                {
                    "policy": fallback.policy,
                    "scope": fallback.scope,
                    "max_steps": fallback.max_steps,
                }
                if fallback is not None
                else None
            ),
            # The bytes live in the blob store; the row keeps what they were.
            "attachments": [
                {
                    "kind": att.kind,
                    # What it was sent *as*. Without it a two-image run reads as
                    # two identical rows and the log cannot answer which photo
                    # the model was told was the garment.
                    "role": att.role,
                    "mime": att.mime,
                    "bytes": len(att.data) if att.data else None,
                    # A data: URL is megabytes of base64 — name it, don't store it.
                    "url": (att.url[:200] if att.url else None),
                    "ref": att.ref,
                }
                for att in request.attachments
            ],
            "request_ref": request_ref,
            "channel": request.channel,
            "tool": request.tool,
            "client_id": request.client_id,
            "client_request_id": request.client_request_id,
            "batch_id": request.batch_id,
            # Both halves as they arrived; the row's `app` column keeps the
            # effective one (site, else name).
            "app_url": request.app_url,
            "app_name": request.app_name,
            "project_id": request.project_id,
        }

    @staticmethod
    def _truncate_request_text(
        request: RouterRequest, snapshot: dict[str, Any] | None = None
    ) -> str | None:
        """The row's one-line view of what was asked. A history is taken from
        the snapshot, which has already named its pictures instead of holding
        them: the first characters of the raw list may be a file."""
        if request.text is not None:
            return request.text[:_TEXT_TRUNCATE]
        if request.messages:
            messages = (snapshot or {}).get("messages")
            if messages is None:
                kept = _Snapshot(_MESSAGES_BUDGET)
                messages = [kept.copy(m) for m in request.messages[:_MAX_MESSAGES]]
            return json.dumps(messages, ensure_ascii=False)[:_TEXT_TRUNCATE]
        if request.inputs:
            inputs = (snapshot or {}).get("inputs")
            if inputs is None:
                inputs = _Snapshot(_INPUTS_BUDGET).copy(request.inputs)
            return json.dumps(inputs, ensure_ascii=False)[:_TEXT_TRUNCATE]
        return None

    async def _is_rented(self, provider_id: str, at: datetime | None = None) -> bool:
        month = (at or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m")
        return await self._db.provider_is_rented(provider_id, month)

    async def _price(
        self,
        request: RouterRequest,
        model: RegistryModel,
        response: RouterResponse,
        started_at: datetime | None,
    ) -> CostResult:
        """What a run the provider metered cost, stated in both currencies."""
        subscription = None
        if model.pricing_mode == "amortized_subscription" and model.subscription_id:
            subscription = await self._db.get_subscription(model.subscription_id)
        meta = response.raw_meta or {}
        # The provider's row says what currency its rates are in and what a
        # sum it reports is worth; the day's rate turns one figure into two.
        provider_row = await self._db.get_service_provider(model.service_provider_id)
        cost = compute_cost(
            model,
            request.modality,
            response.usage,
            override_usd=response.cost_override_usd,
            subscription=subscription,
            notional=response.cost_is_notional,
            at=started_at,
            estimated=response.cost_is_estimate,
            reported=_float_or_none(meta.get("provider_cost_usd")),
            currency=provider_row.currency if provider_row is not None else "USD",
            provider_factor=provider_row.cost_factor if provider_row is not None else None,
            charged_units=_float_or_none(meta.get("provider_charged_units")),
            unit_price=_float_or_none(meta.get("provider_unit_price")),
        )
        rate = await self._fx.rate_on((started_at or datetime.now(timezone.utc)).date())
        if (response.usage.raw or {}).get("estimated_by_router") and cost.cost_source == "computed":
            # The tokens were counted by length, because the server sent no
            # usage. The sum is booked, against a limit as well, and labelled
            # so nobody reconciles an invoice with it.
            cost.cost_source = "estimated"
        if await self._is_rented(model.service_provider_id, started_at):
            rented(cost)
        settle(cost, rate.usd_rub if rate else None, rate.date if rate else None)
        return cost

    async def _log_error(
        self,
        request: RouterRequest,
        model: RegistryModel | None,
        request_text: str | None,
        request_ref: str | None,
        request_json: dict[str, Any] | None,
        exc: Exception,
        t0: float,
        *,
        requested_model_id: str | None = None,
        fallback_reason: str | None = None,
        steps: list[dict[str, Any]] | None = None,
        http_trace: list[dict[str, Any]] | None = None,
        row_id: int | None = None,
        dropped: int = 0,
    ) -> int:
        trace = http_trace or []
        # A read timeout means the provider most likely ran — and billed — the
        # request; recording zero would understate the bill with confidence.
        cost_source = (
            "cost_unknown"
            if isinstance(exc, (ProviderTimeout, StreamInterrupted))
            else "computed"
        )
        # A failure the provider metered was billed like an answer: the tokens
        # and the sum go on the row, or a project could spend past its limit
        # on answers cut short.
        spent = getattr(exc, "spent", None) if model is not None else None
        billed: dict[str, Any] = {}
        cost: CostResult | None = None
        if spent is not None:
            started_at = datetime.now(timezone.utc) - timedelta(seconds=time.monotonic() - t0)
            cost = await self._price(request, model, spent, started_at)
            cost_source = cost.cost_source
            meta = spent.raw_meta or {}
            billed = {
                "prompt_tokens": spent.usage.prompt_tokens,
                "completion_tokens": spent.usage.completion_tokens,
                "total_tokens": spent.usage.total_tokens,
                "cache_read_tokens": spent.usage.cache_read_tokens,
                "cache_write_tokens": spent.usage.cache_write_tokens,
                "reasoning_tokens": spent.usage.reasoning_tokens,
                "usage_raw": spent.usage.raw,
                "cost_usd": cost.cost_usd,
                "pricing_mode": cost.pricing_mode,
                "finish_reason": _finish_reason(spent),
                "provider_request_id": _provider_request_id(meta),
                "provider_cost_usd": _float_or_none(meta.get("provider_cost_usd")),
                "cost_rub": cost.cost_rub,
                "cost_currency": cost.currency,
                "fx_rate": cost.fx_rate,
                "fx_date": cost.fx_date,
            }
        rec = RequestLogRecord(
            **billed,
            external_user_id=request.external_user_id,
            modality=request.modality.value,
            task=request.task.value,
            service_provider_id=model.service_provider_id if model else request.provider_hint,
            model_provider=model.model_provider if model else None,
            model_id=model.model_id if model else request.model_id,
            status="error",
            error_message=f"{type(exc).__name__}: {exc}"[:1000],
            error_code=getattr(exc, "code", None),
            request_text=request_text,
            request_ref=request_ref,
            request_json=request_json,
            cost_source=cost_source,
            latency_ms=int((time.monotonic() - t0) * 1000),
            requested_model_id=requested_model_id,
            fallback_reason=fallback_reason,
            channel=request.channel,
            tool=request.tool,
            client_id=request.client_id,
            client_request_id=request.client_request_id,
            batch_id=request.batch_id,
            app=request.app,
            project_id=request.project_id,
            attempts=len(trace) or None,
            provider_status=_last_status(trace)
            or getattr(exc, "provider_status", None),
            plan_json=_steps_json(steps or [], dropped),
            finished_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        if row_id is None:
            log_id = await self._db.log_request(rec)
        else:
            # This failure is the outcome of the run, so it closes the row that
            # was opened when the run started rather than adding a second one.
            await self._db.finish_request_log(row_id, rec)
            log_id = row_id
        # "Open this error in the log" is offered on three screens; without the
        # id travelling with the exception the link has nowhere to point.
        if isinstance(exc, RouterError):
            exc.log_id = log_id
            if exc.provider is None:
                exc.provider = rec.service_provider_id
            if exc.model_id is None:
                exc.model_id = rec.model_id
        # Only the failure that closes the run's own row reaches the operator:
        # an attempt a fallback recovered from is a line in the log, not news.
        # A spent limit is not news either, after the first time: the threshold
        # notice told the operator once, and a client that keeps calling would
        # otherwise repeat it every cooldown until the month turns.
        if (
            self._notifier is not None
            and row_id is not None
            and not isinstance(exc, LimitExceeded)
        ):
            self._notifier.failed(exc, rec, log_id)
        caller = current_caller()
        if (
            cost is not None and cost.cost_rub and request.project_id
            and caller is not None and caller.limit_rub
        ):
            await self._limits.after_spend(request.project_id)
        return log_id
