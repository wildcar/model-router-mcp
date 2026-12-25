"""FastMCP tool definitions.

Each tool is a thin shell: build a RouterRequest, call ModelRouter.dispatch,
shape the result. The external user id is an explicit argument — MCP clients are
themselves the "user" of this server, so the end-user id is application data the
caller must forward.

Who is calling is not an argument. The gate in `app.py` resolves the Bearer
token on `/mcp` to a project before a tool runs (ADR-0011); every tool starts
by asking for that caller and fails as `unauthenticated` without one, and the
router bounds the request by the project's grant.

Binary payloads cross MCP as base64 (audio_b64, image_b64), since tool results
are JSON.
"""

from __future__ import annotations

import base64
import json
from typing import Any

from mcp.server.fastmcp import FastMCP

from router_mcp.domain.caller import current_caller, require_caller
from router_mcp.domain.errors import BadRequest, RouterError
from router_mcp.domain.messages import Attachment, FallbackPolicy, RouterRequest
from router_mcp.domain.task import Task
from router_mcp.mcp_server.serialize import (
    attachments_b64,
    dispatch_summary,
    model_to_dict,
)
from router_mcp.runtime import get_core

# streamable_http_path="/" so that mounting the sub-app at "/mcp" yields the
# endpoint at "/mcp" (not "/mcp/mcp").
mcp = FastMCP("model-router", stateless_http=True, streamable_http_path="/")


async def dispatch_tool(request: RouterRequest):
    """Dispatch and translate a failure into the shared error contract.

    FastMCP hands the client `str(exception)`, so the fields the web API puts in
    the error envelope — the stable code, the log id, the environment variable
    to set — are appended to the message. The caller here is usually a model
    reading text; without them "provider not configured" is a dead end.
    """
    try:
        # Fail closed: a tool reached with no caller must not run as nobody,
        # because to the router "nobody" is this process itself.
        require_caller()
        return await get_core().router.dispatch(request)
    except RouterError as exc:
        facts = [f"code={exc.code}"]
        if exc.log_id is not None:
            facts.append(f"log_id={exc.log_id}")
        if exc.provider:
            facts.append(f"provider={exc.provider}")
        if exc.provider_status:
            facts.append(f"provider_status={exc.provider_status}")
        if exc.retry_after_s is not None:
            facts.append(f"retry_after_s={exc.retry_after_s}")
        caller = current_caller()
        # The variable to set is the operator's next step; a project gets the
        # code and the provider, which is all it can act on.
        if exc.hint and exc.hint.get("env_var") and (caller is None or caller.operator):
            facts.append(f"env_var={exc.hint['env_var']}")
        raise type(exc)(f"{exc} [{' '.join(facts)}]") from exc


@mcp.tool()
async def list_models(
    task: str | None = None,
    modality: str | None = None,
    tier: str | None = None,
    provider: str | None = None,
) -> list[dict[str, Any]]:
    """List registered models, optionally filtered by task/tier/provider.

    `task` is what a model can be asked to do: `text-to-text`, `image-to-text`,
    `text-to-image`, `image-to-image`, `speech-to-text`, `text-to-speech`,
    `text-to-audio`, `text-to-video`, `image-to-video`, `text-to-decisions`,
    `cli`. `modality` is the
    coarser billing group (`chat`/`image`/`stt`/`tts`/`audio`/`video`/`cli`) and
    is kept for callers written before tasks existed. Models of a disabled
    provider are left out: routing would refuse them anyway.

    The list is the calling project's grant: the models its token may use, and
    no others. A request without `model_id` is routed inside the same list.
    """
    core = get_core()
    caller = require_caller()
    grant = await core.router.grant(caller)
    fence = await core.router.fence(caller)
    models = await core.registry.get_models(
        task=task, modality=modality, tier=tier, provider=provider
    )
    enabled = await core.db.get_enabled_provider_ids()
    return [
        model_to_dict(m)
        for m in models
        if m.service_provider_id in enabled
        and (grant is None or (m.service_provider_id, m.model_id) in grant)
        and m.service_provider_id not in fence
    ]


@mcp.tool()
async def get_project() -> dict[str, Any]:
    """What the calling project is: its name, state, the models granted to it
    and where it stands against its monthly limit.

    Call it first with a new token: it answers whether the token works. `models`
    is the grant as (provider, model_id) pairs with the tasks each can do; a
    model missing here answers `model_not_allowed`, and getting it added is a
    request to the operator (`request_change`), not a fault of the router.
    `open_requests` lists what the project asked for and is not decided yet.
    Each model has `context_length` in tokens (null: the provider did not say),
    `max_concurrency` and `queue_timeout_s` (null: no cap). `journal` says what
    the router keeps of a request, for how long and who can read it.

    `limit_rub` is what the project may spend in a calendar month (UTC), in
    roubles; null means no limit. `spent_rub` is the month so far and
    `limit_left_rub` what remains. Once the limit is spent, a model that can
    cost money answers `limit_exceeded` until the day after `period_end`; free
    models served inside the installation keep answering.
    """
    return await get_core().projects.describe(require_caller())


@mcp.tool()
async def request_change(
    kind: str,
    models_add: list[dict[str, str]] | None = None,
    models_remove: list[dict[str, str]] | None = None,
    limit_rub: float | None = None,
    message: str | None = None,
) -> dict[str, Any]:
    """Ask the operator of this router to change what the calling project may use.

    One request asks for one thing, named by `kind`:

      `models`  — `models_add` and/or `models_remove`, lists of
                  {"provider": ..., "model_id": ...}. Models to remove must be in
                  the project's grant (`get_project`).
      `limit`   — `limit_rub`, the wished monthly limit in roubles; leaving it
                  out asks for no limit at all.
      `message` — a question or a wish in words. Use it when you do not know
                  the model's exact name: say what the task is.

    `message` may accompany any kind; say why, it is a person who decides.
    Nothing changes until the operator approves, which takes hours rather than
    seconds: do not wait in a loop. Read the decision later with `get_request`;
    it is also mailed to the project's contact address. Ask on behalf of the
    person you work for, not on your own.
    """
    core = get_core()
    request = await core.requests.create(
        require_caller(), kind, models_add=models_add, models_remove=models_remove,
        limit_rub=limit_rub, message=message,
    )
    return await core.requests.project_view(request)


@mcp.tool()
async def list_requests() -> list[dict[str, Any]]:
    """The calling project's requests, open ones first, then newest first, with
    the changes the operator made without being asked (`opened_by` "operator").

    `status` is `open`, `approved`, `changed` (approved with the operator's
    edits: compare `granted` with `asked`), `rejected` or `withdrawn`.
    `waiting_for` "project" means the operator asked something: read it with
    `get_request` and answer with `reply_request`.
    """
    return await get_core().requests.list_own(require_caller())


@mcp.tool()
async def get_request(request_id: int) -> dict[str, Any]:
    """One request of the calling project with its thread of messages."""
    core = get_core()
    return await core.requests.project_view(
        await core.requests.own(require_caller(), request_id)
    )


@mcp.tool()
async def reply_request(request_id: int, text: str) -> dict[str, Any]:
    """Write to the operator in the thread of an open request."""
    core = get_core()
    return await core.requests.project_view(
        await core.requests.write(require_caller(), request_id, text)
    )


@mcp.tool()
async def withdraw_request(request_id: int) -> dict[str, Any]:
    """Take back an open request that is no longer needed."""
    core = get_core()
    return await core.requests.project_view(
        await core.requests.withdraw(require_caller(), request_id)
    )


@mcp.tool()
async def chat(
    external_user_id: str,
    text: str | None = None,
    messages: list[dict[str, Any]] | None = None,
    images_b64: list[str] | None = None,
    image_mime: str = "image/png",
    model_id: str | None = None,
    tier: str | None = None,
    provider: str | None = None,
    params: dict[str, Any] | None = None,
    fallback: dict[str, Any] | str | None = None,
    app_url: str | None = None,
    app_name: str | None = None,
) -> dict[str, Any]:
    """Route a chat request to a model and return its text response with usage/cost.

    Provide either `text` (a single user message) or `messages` (OpenAI-shaped
    history). `model_id` pins a specific model; otherwise the router picks one by
    `tier`/`provider` hints.

    `app_url` / `app_name` are accepted and ignored: the application is known
    from the project token, and its site and name are kept on the project.

    Pass `images_b64` to ask about pictures. The task then becomes `image-to-text`
    and only models that declare it are eligible — a model that can *draw* is not
    thereby able to *look*, so the two are routed separately.

    `fallback` covers the case where the pinned model was retired or is down:
    `{"policy": "same"|"cheaper"|"pricier", "max_steps": 1, "scope":
    "provider"|"vendor"|"any"}` (or just the policy name). The reply then carries
    `requested_model_id` and `fallback_reason` alongside the model actually used.
    """
    attachments = [
        Attachment(kind="image", mime=image_mime, data=base64.b64decode(raw))
        for raw in images_b64 or []
    ]
    request = RouterRequest(
        # The task follows from what arrived rather than from the tool name: one
        # tool, two tasks, and the caller does not have to know the vocabulary.
        task=Task.IMAGE_TO_TEXT if attachments else Task.TEXT_TO_TEXT,
        attachments=attachments,
        external_user_id=external_user_id,
        model_id=model_id,
        tier=tier,
        provider_hint=provider,
        text=text,
        messages=messages,
        params=params or {},
        fallback=FallbackPolicy.parse(fallback),
        channel="mcp",
        tool="chat",
        app_url=app_url,
        app_name=app_name,
    )
    result = await dispatch_tool(request)
    out = dispatch_summary(result)
    out["text"] = result.response.text
    if result.response.attachments:
        out["image_urls"] = [a.url for a in result.response.attachments if a.url]
    # Present only when `params.web_search` was honoured: which search actually
    # ran ("server_tool" | "plugin" | "off") — the adapter may have degraded to
    # no search at all, and the caller must hear that from the reply, not guess
    # it from an answer that cites nothing.
    if "web_search_mode" in result.response.raw_meta:
        out["web_search_mode"] = result.response.raw_meta["web_search_mode"]
    return out


@mcp.tool()
async def decide(
    external_user_id: str,
    questions: dict[str, Any],
    state: str | dict[str, Any] | list[Any] | None = None,
    text: str | None = None,
    model_id: str | None = None,
    provider: str | None = None,
    fallback: dict[str, Any] | str | None = None,
    app_url: str | None = None,
    app_name: str | None = None,
) -> dict[str, Any]:
    """Ask a decision model typed questions about a text (`text-to-decisions`).

    Not a chat: the model (TypeSafe Jev via OpenRouter, ~0.25 s, input tokens
    only are billed) returns probabilities, not prose. Give it the `state` to
    judge — a string, or a JSON object/array of related context — and a
    `questions` object, name → question. Three question types:

      {"type": "noul", "instructions": "Is the customer asking for a refund?",
       "criteria": {"true": "...", "false": "..."}}          # criteria optional
      {"type": "choice", "instructions": "Which team owns this?",
       "criteria": {"billing": "Charges and refunds", "tech": "Bugs"}}
      {"type": "score", "instructions": "How urgent?",
       "criteria": ["Can wait", "This week", "Blocking revenue"]}  # ordered

    The reply carries `answers`, name → {type, noul: 0.96} | {type, choice,
    confidence, probabilities} | {type, score, confidence, probabilities,
    legend}, plus the usual usage and cost. `text` is accepted as an alias for
    a string `state`. `fallback` works as in `chat`.
    """
    if state is None or state == "":
        state = text
    if state is None or state == "":
        raise BadRequest("Provide the text to judge in `state` (or `text`)")
    params: dict[str, Any] = {"questions": questions}
    if isinstance(state, str):
        prompt = state
    else:
        # The structure travels to the provider as-is; the log gets it as text.
        params["state"] = state
        prompt = json.dumps(state, ensure_ascii=False)
    request = RouterRequest(
        task=Task.TEXT_TO_DECISIONS,
        external_user_id=external_user_id,
        model_id=model_id,
        provider_hint=provider,
        text=prompt,
        params=params,
        fallback=FallbackPolicy.parse(fallback),
        channel="mcp",
        tool="decide",
        app_url=app_url,
        app_name=app_name,
    )
    result = await dispatch_tool(request)
    out = dispatch_summary(result)
    out["answers"] = result.response.raw_meta.get("answers")
    # `~typesafe/jev-latest` is an alias; this is the dated release that answered.
    out["served_model_id"] = result.response.raw_meta.get("served_model_id")
    return out


@mcp.tool()
async def generate_image(
    external_user_id: str,
    prompt: str,
    model_id: str | None = None,
    provider: str | None = None,
    params: dict[str, Any] | None = None,
    fallback: dict[str, Any] | str | None = None,
    app_url: str | None = None,
    app_name: str | None = None,
) -> dict[str, Any]:
    """Generate an image from a text prompt. Returns image(s) as base64 and/or
    URLs, with usage and cost. `fallback` works as in `chat`."""
    core = get_core()
    request = RouterRequest(
        task=Task.TEXT_TO_IMAGE,
        external_user_id=external_user_id,
        model_id=model_id,
        provider_hint=provider,
        text=prompt,
        params=params or {},
        fallback=FallbackPolicy.parse(fallback),
        channel="mcp",
        tool="generate_image",
        app_url=app_url,
        app_name=app_name,
    )
    result = await dispatch_tool(request)
    out = dispatch_summary(result)
    out.update(attachments_b64(result.response.attachments, core.blobs))
    return out


@mcp.tool()
async def edit_image(
    external_user_id: str,
    prompt: str,
    image_b64: str,
    mime: str = "image/png",
    mask_b64: str | None = None,
    model_id: str | None = None,
    provider: str | None = None,
    params: dict[str, Any] | None = None,
    fallback: dict[str, Any] | str | None = None,
    app_url: str | None = None,
    app_name: str | None = None,
) -> dict[str, Any]:
    """Change an existing image according to a text instruction (`image-to-image`).

    A separate tool from `generate_image` because it is a separate capability:
    most models that draw from a description cannot edit a picture they are given,
    and asking one to do so used to route silently to a generator, which returned
    a brand-new image instead of the edit. If nothing configured here supports it,
    the call fails saying so.

    `mask_b64` marks the region to change, where the model accepts one.
    `fallback` works as in `chat`.
    """
    core = get_core()
    attachments = [Attachment(kind="image", mime=mime, data=base64.b64decode(image_b64))]
    if mask_b64:
        attachments.append(
            Attachment(kind="image", mime=mime, data=base64.b64decode(mask_b64))
        )
    request = RouterRequest(
        task=Task.IMAGE_TO_IMAGE,
        external_user_id=external_user_id,
        model_id=model_id,
        provider_hint=provider,
        text=prompt,
        attachments=attachments,
        params=params or {},
        fallback=FallbackPolicy.parse(fallback),
        channel="mcp",
        tool="edit_image",
        app_url=app_url,
        app_name=app_name,
    )
    result = await dispatch_tool(request)
    out = dispatch_summary(result)
    out.update(attachments_b64(result.response.attachments, core.blobs))
    return out


@mcp.tool()
async def transcribe(
    external_user_id: str,
    audio_b64: str,
    mime: str = "audio/ogg",
    model_id: str | None = None,
    provider: str | None = None,
    fallback: dict[str, Any] | str | None = None,
    app_url: str | None = None,
    app_name: str | None = None,
) -> dict[str, Any]:
    """Transcribe base64-encoded audio to text (speech-to-text).
    `fallback` works as in `chat`."""
    request = RouterRequest(
        task=Task.SPEECH_TO_TEXT,
        external_user_id=external_user_id,
        model_id=model_id,
        provider_hint=provider,
        attachments=[Attachment(kind="audio", mime=mime, data=base64.b64decode(audio_b64))],
        fallback=FallbackPolicy.parse(fallback),
        channel="mcp",
        tool="transcribe",
        app_url=app_url,
        app_name=app_name,
    )
    result = await dispatch_tool(request)
    out = dispatch_summary(result)
    out["text"] = result.response.text
    return out


@mcp.tool()
async def synthesize_speech(
    external_user_id: str,
    text: str,
    voice: str | None = None,
    model_id: str | None = None,
    provider: str | None = None,
    params: dict[str, Any] | None = None,
    fallback: dict[str, Any] | str | None = None,
    app_url: str | None = None,
    app_name: str | None = None,
) -> dict[str, Any]:
    """Synthesize speech from text (text-to-speech). Returns base64 audio.
    `fallback` works as in `chat`."""
    core = get_core()
    merged = dict(params or {})
    if voice:
        merged["voice"] = voice
    request = RouterRequest(
        task=Task.TEXT_TO_SPEECH,
        external_user_id=external_user_id,
        model_id=model_id,
        provider_hint=provider,
        text=text,
        params=merged,
        fallback=FallbackPolicy.parse(fallback),
        channel="mcp",
        tool="synthesize_speech",
        app_url=app_url,
        app_name=app_name,
    )
    result = await dispatch_tool(request)
    out = dispatch_summary(result)
    out.update(attachments_b64(result.response.attachments, core.blobs))
    return out


@mcp.tool()
async def run_cli(
    external_user_id: str,
    prompt: str,
    engine: str = "codex",
    cwd: str | None = None,
    timeout_sec: int | None = None,
    app_url: str | None = None,
    app_name: str | None = None,
) -> dict[str, Any]:
    """Run a prompt through a local CLI engine (`codex` or `claude`).

    `cwd` (optional) must be under a server-allowed root. Returns the engine's
    text output with usage and cost.
    """
    engine = engine.strip().lower()
    if engine not in ("codex", "claude"):
        raise BadRequest("engine must be 'codex' or 'claude'")
    params: dict[str, Any] = {}
    if cwd:
        params["cwd"] = cwd
    if timeout_sec:
        params["timeout_sec"] = timeout_sec
    request = RouterRequest(
        task=Task.CLI,
        external_user_id=external_user_id,
        provider_hint=f"{engine}-cli",
        text=prompt,
        params=params,
        channel="mcp",
        tool="run_cli",
        app_url=app_url,
        app_name=app_name,
    )
    result = await dispatch_tool(request)
    out = dispatch_summary(result)
    out["text"] = result.response.text
    out["session_id"] = result.response.raw_meta.get("session_id")
    return out


@mcp.tool()
async def get_usage(
    external_user_id: str | None = None,
    since: str | None = None,
) -> list[dict[str, Any]]:
    """Aggregated per-user usage: request count, total tokens, total cost in
    dollars and in roubles (`total_cost_rub`, each request at its day's rate).

    Counts the calling project's own requests only.
    """
    core = get_core()
    caller = require_caller()
    rows = await core.db.get_usage(
        external_user_id=external_user_id,
        since=since,
        project_id=None if caller.operator else caller.project_id,
    )
    return [
        {
            "external_user_id": r.external_user_id,
            "requests": r.requests,
            "total_tokens": r.total_tokens,
            "total_cost_usd": r.total_cost_usd,
            "total_cost_rub": r.total_cost_rub,
        }
        for r in rows
    ]
