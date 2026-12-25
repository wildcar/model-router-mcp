"""The OpenAI-shaped door: `/v1` (ADR-0013).

A program written against `https://api.openai.com/v1`, or against a gateway
that copies it, changes two settings, the base URL and the key, and keeps
working: `GET /v1/models`, `POST /v1/chat/completions` with and without
`stream`, `POST /v1/embeddings`, `POST /v1/images/generations` and
`POST /v1/images/edits`.

Nothing is decided here. A request is translated into a `RouterRequest` and
goes through `ModelRouter.dispatch` like one from `/mcp` or `/api/v1`, so the
grant, the perimeter, the monthly limit, the fallback policy, the journal and
the cost are the same code and cannot disagree with the other two doors. What
this file owns is the shape: OpenAI's field names in, OpenAI's objects out,
and the router's own facts beside them under `x_router`.
"""

from __future__ import annotations

import asyncio
import base64
import json
import struct
import time
from collections import Counter
from datetime import datetime
from typing import Any, AsyncIterator

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.datastructures import UploadFile

from router_mcp.domain import stream
from router_mcp.domain.caller import Caller
from router_mcp.domain.errors import BadRequest, NotFound, RouterError
from router_mcp.domain.messages import Attachment, RouterRequest
from router_mcp.domain.pictures import picture_mime
from router_mcp.domain.task import Task
from router_mcp.registry.models import RegistryModel
from router_mcp.routing.router import DispatchResult
from router_mcp.runtime import get_core
from router_mcp.web import public_blobs
from router_mcp.web.access import api_gate, project_api
from router_mcp.web.api import _narrowed, parse_fallback
from router_mcp.web.views import openai_error_envelope

OPENAI_PREFIX = "/v1"

openai_router = APIRouter(prefix=OPENAI_PREFIX, dependencies=[Depends(api_gate)])

# What this door can run: a conversation, with or without pictures in it.
CHAT_TASKS = (Task.TEXT_TO_TEXT, Task.IMAGE_TO_TEXT)

# What `GET /v1/models` lists: every row some route here can run.
IMAGE_TASKS = (Task.TEXT_TO_IMAGE, Task.IMAGE_TO_IMAGE)
SERVED_TASKS = (*CHAT_TASKS, Task.TEXT_TO_EMBEDDINGS, *IMAGE_TASKS)

# OpenAI's own bound on one embeddings request.
MAX_INPUTS = 2048

# And on the pictures of one images request.
MAX_PICTURES = 10

# Body fields this layer reads itself; everything else is a model parameter.
_OWN_FIELDS = ("model", "messages", "stream", "stream_options", "user", "n", "fallback")

# The journal's key for a caller that sent no `user`.
ANONYMOUS = "anonymous"

# Stop reasons as the providers behind the other adapters name them.
_FINISH = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "tool_use": "tool_calls",
    "refusal": "content_filter",
}


def _bad(message: str, param: str) -> BadRequest:
    return BadRequest(message, hint={"kind": "bad_param", "param": param})


# --- models -------------------------------------------------------------------


async def served_models(caller: Caller | None = None) -> list[RegistryModel]:
    """The caller's live rows that a route here can run. `caller` is for the
    operator's card of a project; a request speaks for itself."""
    core = get_core()
    models = await core.registry.get_models(allow_sync=False)
    models = _narrowed(models, await core.router.grant(caller), await core.router.fence(caller))
    return [m for m in models if any(task in m.tasks for task in SERVED_TASKS)]


def listed(models: list[RegistryModel]) -> dict[str, RegistryModel]:
    """The name each row goes by on `/v1`.

    The registry's own id where it means one row. An id two of the caller's
    connections serve is listed once per connection, as `provider/model`, so
    a client can choose which server answers.

    An id may have a slash of its own (OpenRouter's `openai/gpt-4.1-mini`) and
    then look exactly like another row's `provider/model`. The row with the
    plain id gives way and is listed in full as well: a full name splits at
    the first slash into a connection and an id, so no two rows share one.
    """
    def full(model: RegistryModel) -> str:
        return f"{model.service_provider_id}/{model.model_id}"

    models = sorted(models, key=lambda m: (m.model_id, m.service_provider_id))
    served_by = Counter(m.model_id for m in models)
    first = [m.model_id if served_by[m.model_id] == 1 else full(m) for m in models]
    taken = Counter(first)
    return {
        (name if taken[name] == 1 else full(model)): model
        for name, model in zip(first, models)
    }


def _epoch(stamp: str | None) -> int:
    try:
        return int(datetime.fromisoformat(stamp or "").timestamp())
    except ValueError:
        return 0


def _model_object(name: str, model: RegistryModel) -> dict[str, Any]:
    return {
        "id": name,
        "object": "model",
        "created": _epoch(model.confirmed_at or model.updated_at),
        "owned_by": model.model_provider or model.service_provider_id,
        # Past OpenAI's four fields: the pair behind the name.
        "provider": model.service_provider_id,
        "model_id": model.model_id,
        "display_name": model.display_name or model.model_id,
        "tasks": [task.value for task in model.tasks],
        "context_length": model.context_length or None,
    }


@openai_router.get("/models")
@project_api
async def list_models() -> dict[str, Any]:
    names = listed(await served_models())
    return {
        "object": "list",
        "data": [_model_object(name, model) for name, model in names.items()],
    }


@openai_router.get("/models/{name:path}")
@project_api
async def get_model(name: str) -> dict[str, Any]:
    names = listed(await served_models())
    model = names.get(name)
    if model is None:
        # Both spellings of a row are accepted in a request, so both are here.
        model_id, provider = await _pair_of(name, names)
        model = next(
            (
                m for m in names.values()
                if m.model_id == model_id
                and (provider is None or m.service_provider_id == provider)
            ),
            None,
        )
    if model is None:
        raise NotFound(
            f"The model {name!r} does not exist or this project has no access to it",
            model_id=name,
            hint={"kind": "not_granted", "see": "/v1/models", "param": "model"},
        )
    return _model_object(name, model)


async def _pair_of(
    name: str, names: dict[str, RegistryModel] | None = None
) -> tuple[str, str | None]:
    """`model` as the caller wrote it → (registry id, provider or None).

    A name from `GET /v1/models` means the row it is listed for, connection
    included: the list and the request are read by one rule, or a name could
    be shown for one server and answered by another.

    Past the list a bare id is the router's to resolve (two connections may
    serve it), and `provider/model` is a pair the caller holds. Anything else
    is handed on as it came, and the router says what is wrong with it.
    """
    if names is None:
        names = listed(await served_models())
    row = names.get(name)
    if row is not None:
        return row.model_id, row.service_provider_id
    if "/" not in name:
        return name, None
    core = get_core()
    grant = await core.router.grant()
    provider, model_id = name.split("/", 1)
    row = await core.db.get_registry_model(provider, model_id)
    if row is not None and (grant is None or (provider, row.model_id) in grant):
        return row.model_id, provider
    return name, None


# --- the request --------------------------------------------------------------


def _has_picture(messages: list[dict[str, Any]]) -> bool:
    for message in messages:
        content = message.get("content")
        if isinstance(content, list) and any(
            isinstance(part, dict) and part.get("type") == "image_url" for part in content
        ):
            return True
    return False


def _required(params: dict[str, Any]) -> tuple[str, ...]:
    """The parameters without which the answer would be a different thing."""
    names = [name for name in ("tools", "functions") if params.get(name)]
    shape = params.get("response_format")
    if isinstance(shape, dict) and shape.get("type") not in (None, "text"):
        names.append("response_format")
    return tuple(names)


async def _body(http_request: Request) -> dict[str, Any]:
    try:
        body = json.loads(await http_request.body() or b"null")
    except (ValueError, UnicodeDecodeError) as exc:
        raise BadRequest("The request body is not valid JSON") from exc
    if not isinstance(body, dict):
        raise BadRequest("The request body must be a JSON object")
    return body


async def _router_request(body: dict[str, Any], http_request: Request) -> RouterRequest:
    name = body.get("model")
    if not isinstance(name, str) or not name.strip():
        raise _bad("`model` is required: a name from GET /v1/models", "model")
    messages = body.get("messages")
    if (
        not isinstance(messages, list)
        or not messages
        or not all(isinstance(message, dict) for message in messages)
    ):
        raise _bad("`messages` is required: a non-empty array of message objects", "messages")
    if body.get("n") not in (None, 1):
        raise _bad("`n` other than 1 is not served: an answer is one choice", "n")
    user = body.get("user")
    if user is not None and not isinstance(user, str):
        raise _bad("`user` must be a string", "user")
    if not isinstance(body.get("stream"), (bool, type(None))):
        raise _bad("`stream` must be true or false", "stream")

    params = {
        key: value for key, value in body.items()
        if key not in _OWN_FIELDS and value is not None
    }
    model_id, provider = await _pair_of(name.strip())
    return RouterRequest(
        task=Task.IMAGE_TO_TEXT if _has_picture(messages) else Task.TEXT_TO_TEXT,
        external_user_id=(user or "").strip()[:200] or ANONYMOUS,
        model_id=model_id,
        provider_hint=provider,
        messages=messages,
        params=params,
        required_params=_required(params),
        openai_messages=True,
        fallback=parse_fallback(body.get("fallback")),
        channel="api",
        tool="v1/chat/completions",
        client_id=http_request.headers.get("x-router-client") or None,
    )


# --- the answer ---------------------------------------------------------------


def _completion_id(log_id: int | None) -> str:
    """The journal row's number is the id, so a client's own log leads there."""
    return f"chatcmpl-mr{log_id or 0}"


def _headers(log_id: int | None) -> dict[str, str]:
    # `x-request-id` is what the OpenAI clients show as the request id.
    return {"x-request-id": f"mr-{log_id or 0}", "x-router-log-id": str(log_id or 0)}


def _finish(result: DispatchResult) -> str:
    reason = result.finish_reason
    if not reason:
        return "tool_calls" if result.response.tool_calls else "stop"
    return _FINISH.get(reason, reason)


def _usage(result: DispatchResult) -> dict[str, Any]:
    usage = result.response.usage
    prompt, completion = usage.prompt_tokens or 0, usage.completion_tokens or 0
    block: dict[str, Any] = {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": usage.total_tokens or prompt + completion,
    }
    if usage.cache_read_tokens is not None:
        block["prompt_tokens_details"] = {"cached_tokens": usage.cache_read_tokens}
    if usage.reasoning_tokens is not None:
        block["completion_tokens_details"] = {"reasoning_tokens": usage.reasoning_tokens}
    return block


def _x_router(result: DispatchResult) -> dict[str, Any]:
    """What the router knows and OpenAI's shape has no field for."""
    response, cost = result.response, result.cost
    return {
        "log_id": result.log_id,
        "provider": response.provider,
        "model_id": response.model_id,
        "cost_usd": cost.cost_usd,
        "cost_rub": cost.cost_rub,
        "cost_source": cost.cost_source,
        "latency_ms": result.latency_ms,
        "fallback": (
            {"requested": result.requested_model_id, "reason": result.fallback_reason}
            if result.requested_model_id
            else None
        ),
        "ignored_params": result.ignored_params,
    }


def _answered_as(name: str, result: DispatchResult) -> str:
    """The name the caller used, unless another model answered in its place."""
    return result.response.model_id if result.requested_model_id else name


def _message(result: DispatchResult) -> dict[str, Any]:
    response = result.response
    kept = (response.raw_meta or {}).get("openai_message")
    if isinstance(kept, dict) and kept:
        # An OpenAI-shaped server wrote this object; it goes back as written,
        # but for a content some servers send as parts: clients read a string.
        content = kept.get("content")
        if not isinstance(content, (str, type(None))):
            content = response.text
        return {**kept, "role": "assistant", "content": content}
    message: dict[str, Any] = {"role": "assistant", "content": response.text}
    if response.tool_calls:
        message["tool_calls"] = response.tool_calls
    return message


def _completion(name: str, result: DispatchResult) -> dict[str, Any]:
    return {
        "id": _completion_id(result.log_id),
        "object": "chat.completion",
        "created": int(time.time()),
        "model": _answered_as(name, result),
        "choices": [
            {
                "index": 0,
                "message": _message(result),
                "logprobs": (result.response.raw_meta or {}).get("openai_logprobs"),
                "finish_reason": _finish(result),
            }
        ],
        "usage": _usage(result),
        "x_router": _x_router(result),
    }


@openai_router.post("/chat/completions")
@project_api
async def chat_completions(http_request: Request):
    body = await _body(http_request)
    request = await _router_request(body, http_request)
    name = body["model"].strip()
    if body.get("stream") is True:
        options = body.get("stream_options")
        with_usage = bool(isinstance(options, dict) and options.get("include_usage"))
        return await _streamed(request, name, with_usage)
    result = await get_core().router.dispatch(request)
    return JSONResponse(_completion(name, result), headers=_headers(result.log_id))


# --- embeddings ---------------------------------------------------------------


def _inputs(value: Any) -> list[Any] | str:
    """OpenAI's `input`, checked for shape only: what a text may hold is the
    provider's to say."""
    if isinstance(value, str) and value:
        return value

    def tokens(item: Any) -> bool:
        return isinstance(item, list) and bool(item) and all(type(t) is int for t in item)

    if isinstance(value, list) and value:
        if tokens(value):
            return value
        if len(value) > MAX_INPUTS:
            raise _bad(f"`input` holds {len(value)} items; at most {MAX_INPUTS} go in "
                       "one request", "input")
        if all(isinstance(item, str) for item in value) or all(tokens(i) for i in value):
            return value
    raise _bad(
        "`input` is required: a non-empty string, a list of strings, a list of token "
        "ids or a list of such lists", "input",
    )


def _packed(vector: list[float]) -> str:
    """float32, little-endian, base64: what OpenAI's own client asks for
    unless told otherwise."""
    return base64.b64encode(struct.pack(f"<{len(vector)}f", *vector)).decode()


@openai_router.post("/embeddings")
@project_api
async def embeddings(http_request: Request):
    body = await _body(http_request)
    name = body.get("model")
    if not isinstance(name, str) or not name.strip():
        raise _bad("`model` is required: a name from GET /v1/models", "model")
    name = name.strip()
    inputs = _inputs(body.get("input"))
    user = body.get("user")
    if user is not None and not isinstance(user, str):
        raise _bad("`user` must be a string", "user")
    encoding = body.get("encoding_format") or "float"
    if encoding not in ("float", "base64"):
        raise _bad("`encoding_format` must be `float` or `base64`", "encoding_format")
    params = {
        key: value for key, value in body.items()
        if key not in ("model", "input", "user", "encoding_format", "fallback")
        and value is not None
    }
    model_id, provider = await _pair_of(name)
    result = await get_core().router.dispatch(RouterRequest(
        task=Task.TEXT_TO_EMBEDDINGS,
        external_user_id=(user or "").strip()[:200] or ANONYMOUS,
        model_id=model_id,
        provider_hint=provider,
        text=inputs if isinstance(inputs, str) else None,
        inputs=inputs if isinstance(inputs, list) else None,
        params=params,
        # Vectors of another length do not fit the caller's index.
        required_params=("dimensions",) if "dimensions" in params else (),
        fallback=parse_fallback(body.get("fallback")),
        channel="api",
        tool="v1/embeddings",
        client_id=http_request.headers.get("x-router-client") or None,
    ))
    usage = result.response.usage
    prompt = usage.prompt_tokens or 0
    return JSONResponse(
        {
            "object": "list",
            "data": [
                {
                    "object": "embedding",
                    "index": index,
                    "embedding": _packed(vector) if encoding == "base64" else vector,
                }
                for index, vector in enumerate(result.response.embeddings or [])
            ],
            "model": name,
            "usage": {"prompt_tokens": prompt, "total_tokens": usage.total_tokens or prompt},
            "x_router": _x_router(result),
        },
        headers=_headers(result.log_id),
    )


# --- pictures -----------------------------------------------------------------


def _count(value: Any) -> int:
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value)  # a form has no numbers
    if type(value) is not int or not 1 <= value <= MAX_PICTURES:
        raise _bad(f"`n` must be a whole number from 1 to {MAX_PICTURES}", "n")
    return value


def _form_fallback(value: Any) -> Any:
    """A form carries the policy as its name or as the object's JSON."""
    if isinstance(value, str) and value.lstrip().startswith("{"):
        try:
            return json.loads(value)
        except ValueError as exc:
            raise _bad("`fallback` is not valid JSON", "fallback") from exc
    return value


async def _pictures(
    body: dict[str, Any], http_request: Request, task: Task, tool: str,
    attachments: list[Attachment],
) -> JSONResponse:
    name = body.get("model")
    if not isinstance(name, str) or not name.strip():
        raise _bad("`model` is required: a name from GET /v1/models", "model")
    name = name.strip()
    prompt = body.get("prompt")
    if prompt is not None and not isinstance(prompt, str):
        raise _bad("`prompt` must be a string", "prompt")
    if task is Task.TEXT_TO_IMAGE and not (prompt or "").strip():
        raise _bad("`prompt` is required: what to draw", "prompt")
    user = body.get("user")
    if user is not None and not isinstance(user, str):
        raise _bad("`user` must be a string", "user")
    if body.get("stream") not in (None, False, "false"):
        raise _bad("`stream` is not served for pictures: the answer comes whole", "stream")
    shape = body.get("response_format") or "b64_json"
    if shape not in ("b64_json", "url"):
        raise _bad("`response_format` must be `b64_json` or `url`", "response_format")
    core = get_core()
    if shape == "url" and public_blobs.missing_settings(core.settings):
        # Before the run: a picture that cannot be handed over is still paid for.
        raise _bad(
            "`response_format: url` is not available: this installation gives out no "
            "public links. Ask for `b64_json`", "response_format",
        )
    params = {
        key: value for key, value in body.items()
        if key not in ("model", "prompt", "user", "stream", "response_format", "fallback",
                       "image", "image[]", "mask")
        and value is not None
    }
    if "n" in params:
        params["n"] = _count(params["n"])
        if params["n"] == 1:
            del params["n"]
    model_id, provider = await _pair_of(name)
    result = await core.router.dispatch(RouterRequest(
        task=task,
        external_user_id=(user or "").strip()[:200] or ANONYMOUS,
        model_id=model_id,
        provider_hint=provider,
        text=prompt or None,
        attachments=attachments,
        params=params,
        # Fewer pictures than were asked for is a different answer.
        required_params=("n",) if "n" in params else (),
        fallback=parse_fallback(body.get("fallback")),
        channel="api",
        tool=tool,
        client_id=http_request.headers.get("x-router-client") or None,
    ))
    answer: dict[str, Any] = {
        "created": int(time.time()),
        "data": [
            _picture(att, shape) for att in result.response.attachments if att.kind == "image"
        ],
    }
    usage = result.response.usage
    if usage.prompt_tokens is not None or usage.completion_tokens is not None:
        spent, drawn = usage.prompt_tokens or 0, usage.completion_tokens or 0
        answer["usage"] = {
            "input_tokens": spent,
            "output_tokens": drawn,
            "total_tokens": usage.total_tokens or spent + drawn,
        }
        details = (usage.raw or {}).get("input_tokens_details")
        if isinstance(details, dict):
            answer["usage"]["input_tokens_details"] = details
    answer["x_router"] = _x_router(result)
    return JSONResponse(answer, headers=_headers(result.log_id))


def _picture(att: Attachment, shape: str) -> dict[str, Any]:
    """One picture in the form the caller asked for. One that the provider left
    on its own host goes back as that link: it is paid for, and fetching an
    address somebody else wrote is not this door's business."""
    core = get_core()
    if shape == "url" and att.ref:
        link = public_blobs.make_url(core.settings, att.ref)
        if link:
            return {"url": link}
    data = att.data
    if data is None and att.ref and core.blobs.exists(att.ref):
        data = core.blobs.load(att.ref)
    if data is not None:
        return {"b64_json": base64.b64encode(data).decode()}
    url = att.url or ""
    if url.startswith("data:") and ";base64," in url and shape == "b64_json":
        return {"b64_json": url.split(";base64,", 1)[1]}
    return {"url": url}


@openai_router.post("/images/generations")
@project_api
async def image_generations(http_request: Request):
    return await _pictures(
        await _body(http_request), http_request, Task.TEXT_TO_IMAGE,
        "v1/images/generations", [],
    )


@openai_router.post("/images/edits")
@project_api
async def image_edits(http_request: Request):
    kind = http_request.headers.get("content-type", "").lower()
    if not kind.startswith("multipart/form-data"):
        raise _bad("An edit is sent as multipart/form-data with the picture in `image`", "image")
    async with http_request.form() as form:
        sources = [*form.getlist("image"), *form.getlist("image[]")]
        masks = form.getlist("mask")
        if not sources:
            raise _bad("`image` is required: the picture to change", "image")
        if len(sources) > 16:
            raise _bad("`image` holds more than 16 pictures", "image")
        if len(masks) > 1:
            raise _bad("Only one `mask` is taken", "mask")
        attachments = [await _uploaded(item, "image") for item in sources]
        attachments += [await _uploaded(item, "mask") for item in masks]
        body = {
            key: value for key, value in form.items() if not isinstance(value, UploadFile)
        }
    body["fallback"] = _form_fallback(body.get("fallback"))
    return await _pictures(
        body, http_request, Task.IMAGE_TO_IMAGE, "v1/images/edits", attachments
    )


async def _uploaded(item: Any, field: str) -> Attachment:
    data = await item.read() if isinstance(item, UploadFile) else b""
    mime = picture_mime(data)
    if mime is None:
        raise _bad(f"`{field}` must be a PNG, JPEG, WebP or GIF file", field)
    return Attachment(
        kind="image", mime=mime, data=data, role="mask" if field == "mask" else None
    )


# --- the answer, as it is written -----------------------------------------------


def _event(payload: dict[str, Any]) -> bytes:
    return b"data: " + json.dumps(payload, ensure_ascii=False).encode() + b"\n\n"


def _opened_log_id(steps: list[dict[str, Any]]) -> int | None:
    """The row's number before the run is over: dispatch opens the row first
    and says so in the first step of its timeline."""
    for step in steps:
        if step.get("kind") == "log" and step.get("log_id"):
            return int(step["log_id"])
    return None


def _whole_as_chunks(result: DispatchResult) -> list[dict[str, Any]]:
    """An answer that arrived whole, in the two pieces a stream reader expects:
    the message, then the reason it ended."""
    message = _message(result)
    delta: dict[str, Any] = {"role": "assistant", "content": message.get("content")}
    if message.get("tool_calls"):
        delta["tool_calls"] = [
            {"index": index, **call} for index, call in enumerate(message["tool_calls"])
        ]
    for key in ("function_call", "refusal"):
        if message.get(key):
            delta[key] = message[key]
    return [
        {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": _finish(result)}]},
    ]


# How long a run may go on after its reader left, before it is cancelled.
DRAIN_SECONDS = 300.0
_draining: set[asyncio.Task] = set()


def _let_finish(run: asyncio.Task) -> None:
    """The reader is gone and the answer is still being written.

    The run is not cancelled. The provider bills what it has generated
    whether or not anyone reads it, and a cancelled row has no usage and no
    cost: a client that hung up before the last line would get its text and
    leave nothing booked against the project's limit. So the run goes on to
    its end, unread, and is priced and logged like any other. A deadline
    keeps a stuck one from staying forever.
    """
    if run.done():
        return
    _draining.add(run)
    deadline = asyncio.get_running_loop().call_later(DRAIN_SECONDS, run.cancel)

    def finished(task: asyncio.Task) -> None:
        deadline.cancel()
        _draining.discard(task)
        if not task.cancelled():
            task.exception()  # read, so the loop does not report it as lost

    run.add_done_callback(finished)


def _writing_model(steps: list[dict[str, Any]], name: str) -> str:
    """Who is writing the chunks right now: the name the caller used, or the
    substitute's own id once a fallback has stepped in."""
    attempts = [step for step in steps if step.get("kind") == "attempt"]
    if attempts and (len(attempts) > 1 or attempts[-1].get("reason")):
        return str(attempts[-1].get("model_id") or name)
    return name


async def _streamed(request: RouterRequest, name: str, with_usage: bool):
    """Run the request and answer with server-sent events.

    The run is a task of its own with a sink installed (`domain/stream.py`).
    Nothing is sent until the first event is known: a refusal that comes
    before any text (no such model, the limit, a provider that is down)
    is still an ordinary HTTP error with its status, which is what a client
    expects from a request that never started. A failure after the first
    chunk has no status left to use and is sent as an `error` event.
    """
    events: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
    steps: list[dict[str, Any]] = []
    listening = True

    def sink(piece: dict[str, Any]) -> None:
        if listening:
            events.put_nowait(piece)

    marker = stream.set_sink(sink)
    try:
        # The task copies the context here, sink and caller included.
        run = asyncio.create_task(get_core().router.dispatch(request, steps_out=steps))
    finally:
        stream.reset_sink(marker)
    run.add_done_callback(lambda _: events.put_nowait(None))

    try:
        first = await events.get()
    except asyncio.CancelledError:
        listening = False
        _let_finish(run)
        raise
    if first is None:
        if run.cancelled():
            raise RouterError("The run was stopped before it answered")
        if run.exception() is not None:
            raise run.exception()  # type: ignore[misc]

    created = int(time.time())

    def chunk(piece: dict[str, Any]) -> bytes:
        return _event({
            **piece,
            "id": _completion_id(_opened_log_id(steps)),
            "object": "chat.completion.chunk",
            "created": created,
            "model": _writing_model(steps, name),
            # With `include_usage` every chunk but the last says null here.
            **({"usage": None} if with_usage else {}),
        })

    async def body() -> AsyncIterator[bytes]:
        nonlocal listening
        try:
            piece = first
            while piece is not None:
                # The provider's closing usage chunk has no choices. Ours is
                # written below from the normalized count, if it was asked for.
                if piece.get("choices"):
                    yield chunk({k: v for k, v in piece.items() if k != "usage"})
                piece = await events.get()
            try:
                result = run.result()
            except RouterError as exc:
                yield _event(openai_error_envelope(exc))
                return
            except (Exception, asyncio.CancelledError):
                # Dispatch turns every failure into a RouterError; this is for
                # the one it did not, so a reader is never left without a word.
                yield _event(openai_error_envelope(
                    RouterError("The run ended without a result")
                ))
                return
            if first is None:
                for piece in _whole_as_chunks(result):
                    yield chunk(piece)
            if with_usage:
                yield _event({
                    "id": _completion_id(result.log_id),
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": _answered_as(name, result),
                    "choices": [],
                    "usage": _usage(result),
                    "x_router": _x_router(result),
                })
            yield b"data: [DONE]\n\n"
        finally:
            listening = False
            _let_finish(run)

    return StreamingResponse(
        body(),
        media_type="text/event-stream",
        headers={
            **_headers(_opened_log_id(steps)),
            "Cache-Control": "no-cache",
            # nginx buffers a proxied body unless told not to, per response.
            "X-Accel-Buffering": "no",
        },
    )


# --- everything else under /v1 ------------------------------------------------


@openai_router.api_route(
    "/{rest:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    include_in_schema=False,
)
@project_api
async def not_served(rest: str) -> None:
    """The rest of OpenAI's API, answered in its error shape instead of the
    framework's own 404."""
    raise NotFound(
        f"/v1/{rest} is not served by this router; it answers "
        "GET /v1/models, POST /v1/chat/completions, POST /v1/embeddings, "
        "POST /v1/images/generations and POST /v1/images/edits",
        hint={"kind": "not_served", "see": "/llms.txt"},
    )
