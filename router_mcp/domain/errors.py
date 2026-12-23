"""Normalized error hierarchy.

Adapters translate provider-native failures into these so the routing layer,
MCP tools and the web API can map them to clean responses uniformly. This
mirrors the *Error / *ServiceUnavailable / *AccessDenied / *ProviderError shape
the sibling services use, collapsed into one shared hierarchy.

Every class carries the wire contract for the failure it represents: a stable
`code`, the HTTP status the web layer answers with, and whether retrying the
same call could succeed. Callers switch on `code`; `message` is for humans and
may change. See `docs/UI_CONCEPT_v2.md` §17.3 for the envelope built from these.
"""

from __future__ import annotations

from typing import Any


class RouterError(Exception):
    """Base class for all router-level failures.

    Instances collect the fields the error envelope needs. `log_id` is filled in
    by the router after it writes the failure to `request_logs`: without it the
    console cannot offer "open this error in the log", which three screens of
    the concept rely on.
    """

    code = "internal_error"
    http_status = 500
    retriable = False

    def __init__(
        self,
        message: str,
        *,
        provider: str | None = None,
        model_id: str | None = None,
        provider_status: int | None = None,
        retry_after_s: float | None = None,
        hint: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.model_id = model_id
        self.provider_status = provider_status
        self.retry_after_s = retry_after_s
        self.hint = hint
        self.log_id: int | None = None
        # The answer behind the failure (a `RouterResponse`), when the provider
        # did the work and metered it but nothing usable came of it. Set by the
        # adapter: the router prices the failed run from it, for it was billed.
        self.spent: Any = None


class BadRequest(RouterError):
    """The caller asked for something malformed (bad enum, missing field)."""

    code = "bad_request"
    http_status = 400


class UnsupportedParameter(BadRequest):
    """The request needs a parameter the chosen model's adapter does not send.

    Only for the ones that change what the answer is (`tools`,
    `response_format`): dropping them without a word would return prose to a
    caller waiting for a function call. Raised before the provider is called,
    so nothing was spent (ADR-0013).
    """

    code = "unsupported_parameter"


class NotFound(RouterError):
    """The addressed resource (log entry, blob, provider row) does not exist."""

    code = "not_found"
    http_status = 404


# Where a caller without a working token reads how to get in. A path on this
# server (`web/discovery.py`), open without a token.
TOKEN_HINT = {"kind": "project_token", "see": "/llms.txt"}


class Unauthenticated(RouterError):
    """No project token, an unknown one or a revoked one (ADR-0011).

    A configuration fault on the caller's side, not an outage: retrying the
    same call with the same header cannot succeed.
    """

    code = "unauthenticated"
    http_status = 401

    def __init__(self, message: str, **fields: Any) -> None:
        # Every 401 says where signing in is described, whichever of the four
        # places raised it.
        fields.setdefault("hint", dict(TOKEN_HINT))
        super().__init__(message, **fields)


class ProjectSuspended(RouterError):
    """The token is valid but its project is suspended, closed or expired."""

    code = "project_suspended"
    http_status = 403


class OperatorOnly(RouterError):
    """A project token on an endpoint that administers the installation."""

    code = "operator_only"
    http_status = 403


class ModelNotAllowed(RouterError):
    """The pinned pair is outside the project's grant.

    Raised for a model the registry has never heard of as well: to a project
    the registry *is* its grant, and telling the two apart would let a token
    enumerate rows it was not given. Never a fallback trigger — substituting
    would answer with a model the project did not ask for, for a mistake only
    the operator can fix.
    """

    code = "model_not_allowed"
    http_status = 403


class OutsidePerimeter(RouterError):
    """A project asked for a provider beyond the perimeter it is confined to.

    Not `model_not_allowed`: the pair may well be in the project's grant. The
    refusal says the request would have left the network the project's data
    must stay in, which is a different fact for whoever reads it and a
    different thing to fix (widen the project's perimeter, or grant a nearer model). Never a
    fallback trigger, for the reason `ModelNotAllowed` is not one.
    """

    code = "outside_perimeter"
    http_status = 403


class LimitExceeded(RouterError):
    """The project's limit for the month is spent (ADR-0011, wave D).

    Raised for a model that can cost money; one that is free as a fact keeps
    answering. Not retriable: the same call fails until the month turns or the
    operator raises the limit, and `hint` says both numbers and the day. Never
    a fallback trigger, for the reason `ModelNotAllowed` is not one.
    """

    code = "limit_exceeded"
    http_status = 402


class InviteExpired(RouterError):
    """The invitation in the link has run out (ADR-0011, §7a).

    Said in so many words, unlike a revoked or a mistyped one, which answer
    `not_found`: whoever holds a real link should learn that the way out is a
    new one, and a stranger without a link learns nothing either way.
    """

    code = "invite_expired"
    http_status = 410


class TooManyAttempts(RouterError):
    """Too many wrong codes from one address; nothing is looked up for a while."""

    code = "too_many_attempts"
    http_status = 429
    retriable = True


class ImageTooLarge(BadRequest):
    """An input image above the pixel cap a local model will decode.

    Raised from the file header, before a single pixel is decoded: the point is
    to refuse a 200-megapixel scan with a message rather than have the process
    killed for memory while three full-size buffers are being allocated.
    """

    code = "image_too_large"
    http_status = 413


class UnknownModel(RouterError):
    """No registry row matches the requested model id."""

    code = "unknown_model"
    http_status = 404


class Conflict(RouterError):
    """The resource changed under the caller (optimistic-lock failure)."""

    code = "conflict"
    http_status = 409


class ModelRetired(RouterError):
    """The registry row exists but the provider has retired the model."""

    code = "model_retired"
    http_status = 409


class NotConfigured(RouterError):
    """The selected provider/adapter has no credentials or binary available."""

    code = "not_configured"
    http_status = 503


class ProviderDisabled(NotConfigured):
    """An administrator switched this provider off in the registry.

    Subclasses NotConfigured so a fallback policy treats it the same way (the
    provider cannot serve the request either way), but answers 409: it is a
    local decision, not a missing key.
    """

    code = "provider_disabled"
    http_status = 409


class ModelNotLoaded(NotConfigured):
    """A model computed on this host has no weights on disk.

    An installation fault, not a request fault: `deploy/fetch-models.sh` was
    not run, or the file it fetched is gone. Subclasses NotConfigured so a
    fallback policy may still pick a hosted model, and so «Обзор» reads it as
    "set up", never as "the request was wrong". Retrying the same call cannot
    help, which is what `retriable=False` (inherited) says.
    """

    code = "model_not_loaded"
    http_status = 503


class ProviderUnavailable(RouterError):
    """Transient upstream failure (timeout, 5xx, rate limit exhausted)."""

    code = "provider_unavailable"
    http_status = 502
    retriable = True


class ProviderBusy(ProviderUnavailable):
    """No slot on a capped provider in time (ADR-0011, wave F).

    Raised by the router before anything is sent, so the run cost nothing. A
    subclass of `ProviderUnavailable` because a fallback policy may answer it
    with a model on another provider, and because waiting does help:
    `retry_after_s` is about as long as a run on that provider takes.
    """

    code = "provider_busy"
    http_status = 503


class RateLimited(ProviderUnavailable):
    """The provider refused because the caller is over its rate limit.

    Carries `retry_after_s` when the provider named a wait: the console shows it
    on the timeline, and an operator staring at an 8-second answer needs to see
    that most of it was sleep.
    """

    code = "rate_limited"
    http_status = 429


class ProviderTimeout(ProviderUnavailable):
    """The provider did not answer inside the configured read timeout.

    The request was very likely executed and billed upstream, so the log keeps
    `cost_source='cost_unknown'` rather than pretending the run was free.
    """

    code = "provider_timeout"
    http_status = 504


class ComputeTimeout(ProviderUnavailable):
    """A run computed on this host did not finish inside its deadline.

    Not `ProviderTimeout`: that one marks the cost unknown because a remote
    provider very likely ran and billed the request. Local compute costs
    nothing whether it finished or not, and the thread that overran is left
    to finish on its own — it still holds its concurrency slot until it does.
    """

    code = "timeout"
    http_status = 504


class AccessDenied(RouterError):
    """Authentication/authorization failure against the upstream provider."""

    code = "access_denied"
    http_status = 502


class ProviderError(RouterError):
    """Application-level error reported by the provider (bad request, refusal)."""

    code = "provider_error"
    http_status = 502


class StreamInterrupted(ProviderError):
    """The provider stopped after part of a streamed answer had gone out.

    Its own code because the two things done about an upstream failure are
    both wrong here. A fallback policy must not retry: the caller already
    holds the first half, and another model would begin a second answer in
    the middle of it. And the run is not free: the provider very likely
    billed what it wrote, so the row keeps `cost_unknown` (ADR-0013).
    """

    code = "stream_interrupted"


class ResponseTruncated(ProviderError):
    """Generation hit the output-token ceiling before producing usable content.

    Providers signal this as `finish_reason="length"` / `stop_reason="max_tokens"`
    and often return an empty content block, which reads like "the model said
    nothing". Raising a distinct error (and naming the ceiling in the message)
    points the caller at `max_tokens` instead of at the prompt.
    """

    code = "response_truncated"
    http_status = 422


class EmptyResponse(ProviderError):
    """The provider answered with nothing usable: no text, no picture.

    Not truncation (no `finish_reason="length"`) and not a refusal: the model
    simply said nothing, which OpenRouter hosts do now and then. A property of
    the moment, not of the service, so the operator is not paged about it by
    default (it is in `NOTIFY_MUTE_CODES`); the row stays in the log under its
    own code. Same HTTP status as its parent, so callers see no change but the
    code.
    """

    code = "empty_response"


class ModelUnavailable(ProviderError):
    """The requested model cannot serve the request (unknown/retired upstream).

    Distinct from ProviderError because it is the one provider-side failure a
    fallback policy may retry on a different model.
    """

    code = "model_unavailable"
    http_status = 409


class ContentFiltered(ProviderError):
    """The provider's safety filter refused the input or withheld the output.

    A property of the request, not of the service: the same picture gets the
    same refusal from the same model, so `retriable` stays False, and the
    operator is not paged about it by default (it is in `NOTIFY_MUTE_CODES`).
    Replicate says «flagged as sensitive» / E005, OpenRouter «filtered due to
    the prompt triggering our content management policy», Anthropic ends with
    `stop_reason="refusal"`.
    """

    code = "content_filter"
    http_status = 422


class InsufficientCredits(ProviderError):
    """The provider account has no balance left. An operator has to top it up.

    The one provider error that no retry, fallback or prompt change fixes and
    that every following request of the provider will repeat — which is why it
    is the textbook case for a notification. OpenRouter answers HTTP 402
    «Insufficient credits», DeepSeek 402 «Insufficient Balance».
    """

    code = "insufficient_credits"
    http_status = 402
