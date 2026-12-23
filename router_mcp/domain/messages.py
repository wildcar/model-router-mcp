"""Normalized request/response/usage types that cross the adapter boundary.

Every adapter consumes a RouterRequest and produces a RouterResponse, regardless
of provider or task. Task asymmetries (audio in for speech-to-text, audio out for
text-to-speech, images for generation, token usage for chat) are all expressed
through the same shapes: bytes/urls live in Attachment, metering lives in Usage.

Both types carry `task` and expose `modality` as a property over it. That is
deliberate: the ~20 places that log a request or price it want the *billing
group*, and they keep reading `request.modality` — correctly — while routing and
capability checks read `request.task` (ADR-0006).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from router_mcp.domain.modality import Modality
from router_mcp.domain.task import Task


# What a second image *is* to the model that receives it. A try-on model takes a
# person and a garment, a face swap takes a target and a face, an inpainting model
# takes a picture and a mask — three pairs of images that a list can only order,
# never explain. Position is not meaning: bound by tuple order, which photograph
# is the garment is a coin flip. The vocabulary is closed on purpose, because a
# free-form label would have to be guessed at by every adapter.
ATTACHMENT_ROLES = ("image", "mask", "face", "garment", "reference", "style")


@dataclass(slots=True)
class Attachment:
    """A binary or referenced payload attached to a request or response.

    Exactly one of `data`, `url`, `ref` is the source of truth for a given
    attachment; the others may be populated as the payload is persisted.
    """

    kind: str  # "image" | "audio" | "file"
    mime: str
    data: bytes | None = None  # inline bytes (STT input, TTS output)
    url: str | None = None  # remote or data: URL (image outputs)
    ref: str | None = None  # blob-store id once persisted to disk
    # What this payload is *for*, out of `ATTACHMENT_ROLES`. None means "the
    # obvious one", which is what every caller before roles meant and is still
    # bound positionally. Adapters that cannot use it ignore it.
    role: str | None = None


@dataclass(slots=True)
class Usage:
    """Normalized metering. Fields are populated per modality; `raw` keeps the
    provider-native usage block verbatim so nothing is lost.

    The cache/reasoning breakdown is not cosmetic: Anthropic reports cache reads
    outside `input_tokens` and DeepSeek bills a cache hit about an order of
    magnitude cheaper, so a single prompt-token number makes the cost wrong by
    multiples rather than percents. Adapters fill what their provider reports;
    `None` means "not reported", which is not the same as zero.

    **The contract every adapter normalizes to**: `prompt_tokens` is the whole
    prompt *including* anything served from or written to cache, and
    `cache_read_tokens` / `cache_write_tokens` are the parts of that total which
    were. Providers disagree here — DeepSeek and the OpenAI-shaped APIs count
    cache inside their prompt total, Anthropic reports it alongside — so the
    adapter, which knows its provider, does the adding. Accounting then has one
    rule instead of a branch per provider:

        billed at the prompt rate = prompt_tokens - cache_read - cache_write
    """

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    reasoning_tokens: int | None = None
    audio_seconds: float | None = None
    images: int | None = None
    characters: int | None = None  # TTS is billed per character, not per token
    # Server-side web searches the provider ran (and bills per call, on top of
    # the tokens). None means "not reported", which for a run without search is
    # the normal case, not a gap.
    web_searches: int | None = None
    # Seconds of the provider's own compute, as the provider reported them
    # (Replicate's `metrics.predict_time`). Deliberately not `audio_seconds`:
    # those are seconds of a *file*, priced by a different rate, and one column
    # holding both would make every spend report ambiguous.
    compute_seconds: float | None = None
    # How long the audio or video that came back actually is. Metering only —
    # never a billing quantity, because no provider here charges by it.
    duration_seconds: float | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class FallbackPolicy:
    """What to do when the requested model is retired, unknown or unavailable.

    Callers pin a model id and then find out weeks later that the provider
    renamed it. This lets them say up-front which neighbour is acceptable
    instead of failing the batch.
    """

    OFF = "off"
    SAME = "same"  # nearest price to the requested model
    CHEAPER = "cheaper"  # one step down the price ladder
    PRICIER = "pricier"  # one step up

    policy: str = OFF
    max_steps: int = 1  # how many substitutes to try before giving up
    scope: str = "provider"  # "provider" | "vendor" | "any"

    @property
    def enabled(self) -> bool:
        return self.policy != self.OFF

    @classmethod
    def parse(cls, value: Any) -> "FallbackPolicy | None":
        """Accept `{"policy": "cheaper"}` or the shorthand `"cheaper"`."""
        if value is None:
            return None
        if isinstance(value, FallbackPolicy):
            return value
        if isinstance(value, str):
            value = {"policy": value}
        if not isinstance(value, dict):
            raise ValueError("fallback must be an object or a policy name")
        policy = str(value.get("policy", cls.OFF)).strip().lower()
        if policy not in (cls.OFF, cls.SAME, cls.CHEAPER, cls.PRICIER):
            raise ValueError(
                f"Unknown fallback policy {policy!r} "
                f"(expected {cls.OFF}/{cls.SAME}/{cls.CHEAPER}/{cls.PRICIER})"
            )
        scope = str(value.get("scope", "provider")).strip().lower()
        if scope not in ("provider", "vendor", "any"):
            raise ValueError(f"Unknown fallback scope {scope!r}")
        try:
            max_steps = int(value.get("max_steps", 1))
        except (TypeError, ValueError) as exc:
            raise ValueError("fallback.max_steps must be an integer") from exc
        return cls(policy=policy, max_steps=max(0, min(max_steps, 5)), scope=scope)


_PLAIN_ROLES = {"system": "system", "developer": "system", "user": "user", "assistant": "assistant"}


def plain_text_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """An OpenAI-shaped history as `{role, content: str}` turns, or None when
    it holds what a string cannot carry: a picture, a function call, a tool's
    result.

    Adapters written before `/v1` read `content` as a string and skip a turn
    whose content is anything else. Several client libraries send plain text
    as a one-element list of parts, so without this a whole turn would vanish
    on the way to such an adapter, without a word.
    """
    plain: list[dict[str, Any]] = []
    for message in messages:
        role = _PLAIN_ROLES.get(str(message.get("role")))
        if role is None or message.get("tool_calls") or message.get("function_call"):
            return None
        content = message.get("content")
        if content is None:
            content = ""
        elif isinstance(content, list):
            texts: list[str] = []
            for part in content:
                if (
                    isinstance(part, dict)
                    and part.get("type") == "text"
                    and isinstance(part.get("text"), str)
                ):
                    texts.append(part["text"])
                else:
                    return None
            content = "\n".join(texts)
        elif not isinstance(content, str):
            return None
        plain.append({"role": role, "content": content})
    return plain


@dataclass(slots=True)
class RouterRequest:
    task: Task
    external_user_id: str  # opaque id supplied by the caller; stats key only
    model_id: str | None = None  # explicit model override
    tier: str | None = None  # "free" | "cheap" | "expensive" preference
    provider_hint: str | None = None  # pin a service-provider id
    text: str | None = None  # prompt / single message text
    messages: list[dict[str, Any]] | None = None  # full chat history (OpenAI shape)
    attachments: list[Attachment] = field(default_factory=list)
    params: dict[str, Any] = field(default_factory=dict)  # passthrough knobs
    fallback: FallbackPolicy | None = None  # None == off
    # Call provenance, logged but never used for routing or access decisions.
    # Without it the log cannot answer "who is calling this service", which is
    # the question every MCP deployment asks first.
    channel: str = "api"  # "mcp" | "api" | "ui"
    tool: str | None = None  # MCP tool name, when the call came through /mcp
    client_id: str | None = None  # caller-supplied label; untrusted, like the user id
    client_request_id: str | None = None  # caller's idempotency key
    # What a provider is told when it asks who the application is (OpenRouter's
    # HTTP-Referer / X-Title): the site it runs on, else a plain name. Since
    # ADR-0011 these are fields of the project — the router overwrites them
    # from the caller, and whatever a request body carried is ignored. Only a
    # request made inside this process, with no caller, keeps its own.
    app_url: str | None = None
    app_name: str | None = None
    # Set when one operator action fanned out into several runs (the
    # multi-model mode). Grouping happens by this key rather than by timestamp,
    # which cannot tell two runs of one batch from two batches a second apart.
    batch_id: str | None = None
    # The project this request runs as (ADR-0011). Written by the router from
    # the caller the gate resolved, never by an entry point and never from the
    # request body: it is what the log row is booked to.
    project_id: str | None = None
    # Names in `params` that change what the answer *is* (`tools`,
    # `response_format`). A model that would drop one of them is refused
    # before it is called, instead of answering in prose a caller that is
    # waiting for a function call (ADR-0013). Everything else in `params`
    # keeps the old rule: dropped, and named in `ignored_params`.
    required_params: tuple[str, ...] = ()
    # `messages` is a conversation in OpenAI's own shape and has to be read as
    # one: content may be a list of parts, a turn may be a function call or a
    # tool's result. Set by the `/v1` door. An adapter that speaks the shape
    # gets the list as sent; any other gets it as plain text
    # (`plain_text_messages`), and a history plain text cannot carry is
    # refused for it before the call (ADR-0013).
    openai_messages: bool = False
    # What to embed, as OpenAI's `input` has it when it is a list: strings,
    # token ids, or lists of token ids. A single string travels in `text`.
    inputs: list[Any] | None = None

    @property
    def modality(self) -> Modality:
        """The group this request is billed in."""
        return self.task.billing_group

    @property
    def app(self) -> str | None:
        """The effective application identity: the site wins, the name is the
        fallback, None means the caller did not say. This one string is what
        the journal stores and filters by."""
        return self.app_url or self.app_name


@dataclass(slots=True)
class RouterResponse:
    task: Task
    provider: str  # service-provider id actually used
    model_id: str  # model actually used
    usage: Usage
    text: str | None = None
    # Function calls the model asked for, in the OpenAI shape
    # (`{id, type, function: {name, arguments}}`). An answer may be these and
    # no text at all, which is not an empty response (ADR-0013).
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    attachments: list[Attachment] = field(default_factory=list)
    # One vector per input, in the order of the inputs. `text` then says how
    # many and how long: the journal and the console show that, never these.
    embeddings: list[list[float]] | None = None
    raw_meta: dict[str, Any] = field(default_factory=dict)
    # Optional provider-reported cost (e.g. claude CLI total_cost_usd); when set
    # it overrides registry-based cost computation.
    cost_override_usd: float | None = None
    # True when that reported cost is what the work *would* have cost, but the
    # run went against a subscription and no money moved. Notional money must
    # never be added to real money in a total (§7.3).
    cost_is_notional: bool = False
    # The provider named a sum that is not what it charges: a gateway's
    # `usage.cost` is the upstream list price, and its own debit is in another
    # unit (BotHub, ADR-0011). Booked so the spend is visible, and labelled
    # `estimated` so nobody reconciles an invoice against it.
    cost_is_estimate: bool = False

    @property
    def modality(self) -> Modality:
        """The group this response is billed in."""
        return self.task.billing_group
