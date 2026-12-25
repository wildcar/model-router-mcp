"""A provider that is a row: any server speaking the OpenAI HTTP API.

One instance per `service_providers` row with `adapter = 'openai-compat'`
(ADR-0011): a self-hosted vLLM, an Ollama through its `/v1` path, a gateway
such as BotHub. The row carries the address, the perimeter and the catalog
scope, the environment carries the key. One thing is specific to a gateway:
`caps_price` on the row makes the adapter speak BotHub's extension that names
the debit in the answer; without it nothing outside the OpenAI schema is sent.

What the class cannot declare, the instance does: `name`, `env_var`,
`perimeter` and `catalog_scope` are set per row, because the same code serves
a market of three hundred ids and a server with one model.
"""

from __future__ import annotations

import base64
import json
import logging
import math
import re
import struct
from collections import Counter
from typing import Any, Callable

import httpx

from router_mcp.domain.perimeter import FOREIGN, INTERNAL, provider_perimeter
from router_mcp.adapters.base import (
    ProviderAdapter,
    RetryClientMixin,
    merge_params,
    openai_shaped_usage,
    provider_error_for,
    truncated_error,
)
from router_mcp.config import provider_key_env
from router_mcp.domain import progress, stream
from router_mcp.domain.errors import (
    BadRequest,
    ContentFiltered,
    EmptyResponse,
    ProviderError,
    ProviderTimeout,
    ProviderUnavailable,
    StreamInterrupted,
)
from router_mcp.domain.messages import Attachment, RouterRequest, RouterResponse, Usage
from router_mcp.domain.pictures import picture_mime
from router_mcp.domain.task import Task
from router_mcp.registry.models import RegistryModel, split_address

logger = logging.getLogger(__name__)

IMAGE_TASKS = (Task.TEXT_TO_IMAGE, Task.IMAGE_TO_IMAGE)

# An answer may take minutes when the server has to load the model first (an
# Ollama holding one model in memory) or simply generates a long text on a
# shared GPU. The chat default of 60 seconds cut such requests off while the
# server kept working; nginx in front of the router already waits longer.
READ_TIMEOUT_SECONDS = 300.0


# What vLLM publishes on `/metrics`, one line per model and engine. The name is
# matched to its end: `…_waiting_by_reason` counts the same requests again.
_VLLM_WAITING_RE = re.compile(
    r"^vllm:num_requests_waiting(?:\{[^}]*\})?\s+([0-9.eE+-]+)", re.MULTILINE
)
# Parts of a model id that name an embeddings model. Most catalogs publish ids
# and nothing else, and one listed as a chat model is offered to chats, which it
# cannot answer. A guess: the operator's word on the row outranks it.
_EMBEDS_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:embed[a-z]*|bge|gte|e5|minilm|mpnet|sbert|labse|voyage)(?![a-z0-9])",
    re.IGNORECASE,
)
# A probe stands in front of every request, so it may not take long itself.
PROBE_TIMEOUT_SECONDS = 2.0


class _StreamedChat:
    """A stream of `chat.completion.chunk` objects folded back into one body.

    The caller already has the chunks; this is for the router, which prices
    and logs a whole answer. The result has the shape of a non-streamed
    `/chat/completions` body so one parser reads both.
    """

    def __init__(self) -> None:
        self.id: str | None = None
        self.finish: str | None = None
        self.usage: dict[str, Any] | None = None
        self._content: list[str] = []
        self._refusal: list[str] = []
        self._tools: dict[int, dict[str, Any]] = {}
        self._function: dict[str, str] | None = None

    def add(self, chunk: dict[str, Any]) -> None:
        if self.id is None and isinstance(chunk.get("id"), str):
            self.id = chunk["id"]
        if isinstance(chunk.get("usage"), dict):
            self.usage = chunk["usage"]
        choices = chunk.get("choices") or []
        choice = choices[0] if choices and isinstance(choices[0], dict) else {}
        if choice.get("finish_reason"):
            self.finish = choice["finish_reason"]
        delta = choice.get("delta") if isinstance(choice.get("delta"), dict) else {}
        if isinstance(delta.get("content"), str):
            self._content.append(delta["content"])
        if isinstance(delta.get("refusal"), str):
            self._refusal.append(delta["refusal"])
        for call in delta.get("tool_calls") or []:
            if isinstance(call, dict):
                self._add_tool(call)
        legacy = delta.get("function_call")
        if isinstance(legacy, dict):
            held = self._function or {"name": "", "arguments": ""}
            held["name"] = held["name"] or str(legacy.get("name") or "")
            held["arguments"] += str(legacy.get("arguments") or "")
            self._function = held

    def _add_tool(self, call: dict[str, Any]) -> None:
        index = call.get("index")
        index = index if isinstance(index, int) else len(self._tools)
        held = self._tools.setdefault(
            index, {"id": None, "type": "function", "function": {"name": "", "arguments": ""}}
        )
        if call.get("id"):
            held["id"] = call["id"]
        if call.get("type"):
            held["type"] = call["type"]
        function = call.get("function") if isinstance(call.get("function"), dict) else {}
        # The name comes whole in the first piece; the arguments in pieces.
        held["function"]["name"] = held["function"]["name"] or str(function.get("name") or "")
        held["function"]["arguments"] += str(function.get("arguments") or "")

    def body(self) -> dict[str, Any]:
        message: dict[str, Any] = {
            "role": "assistant", "content": "".join(self._content) or None,
        }
        if self._refusal:
            message["refusal"] = "".join(self._refusal)
        if self._tools:
            message["tool_calls"] = [self._tools[i] for i in sorted(self._tools)]
        if self._function:
            message["function_call"] = self._function
        return {
            "id": self.id,
            "choices": [{"message": message, "finish_reason": self.finish}],
            "usage": self.usage or {},
        }


def _image_part(att: Attachment) -> dict[str, Any] | None:
    """One image as an OpenAI content part, inline: an inside server fetches
    nothing, and an outside one must not be handed an address inside."""
    if att.kind != "image":
        return None
    if att.data is not None:
        encoded = base64.b64encode(att.data).decode()
        return {"type": "image_url", "image_url": {"url": f"data:{att.mime};base64,{encoded}"}}
    if att.url:
        return {"type": "image_url", "image_url": {"url": att.url}}
    return None


class OpenAICompatAdapter(RetryClientMixin, ProviderAdapter):
    supported_tasks = {
        Task.TEXT_TO_TEXT, Task.IMAGE_TO_TEXT, Task.TEXT_TO_IMAGE, Task.IMAGE_TO_IMAGE,
        Task.TEXT_TO_EMBEDDINGS,
    }
    _CHAT_PARAMS = (
        "reasoning_effort", "temperature", "max_tokens", "top_p", "seed", "response_format",
    )
    _IMAGE_PARAMS = ("size", "quality", "n")
    # The knobs the console draws. A server's own (`chat_template_kwargs`) are
    # let through per model with `extra_params`, and what a model must always
    # be sent goes into its `default_params`.
    SUPPORTED_PARAMS = {
        Task.TEXT_TO_TEXT: _CHAT_PARAMS,
        Task.IMAGE_TO_TEXT: _CHAT_PARAMS,
        Task.TEXT_TO_IMAGE: _IMAGE_PARAMS,
        Task.IMAGE_TO_IMAGE: _IMAGE_PARAMS,
        Task.TEXT_TO_EMBEDDINGS: ("dimensions",),
    }
    # The rest of the OpenAI chat schema, forwarded as the caller sent it
    # (ADR-0013). This server speaks that schema, so a program that worked
    # against it directly must find the same parameters behind the router.
    # `stream`, `stream_options` and `n` are not here: the first two are set
    # by this adapter, and an answer is one choice.
    _CHAT_PASSTHROUGH = (
        "max_completion_tokens", "stop", "frequency_penalty",
        "presence_penalty", "logit_bias", "logprobs", "top_logprobs",
        "tools", "tool_choice", "parallel_tool_calls",
        "functions", "function_call",
    )
    # `response_format` is not here: OpenAI's own image models reject it, and
    # the entry point serves it from the stored picture.
    _IMAGE_PASSTHROUGH = (
        "background", "moderation", "output_format", "output_compression",
        "style", "input_fidelity",
    )
    PASSTHROUGH_PARAMS = {
        Task.TEXT_TO_TEXT: _CHAT_PASSTHROUGH,
        Task.IMAGE_TO_TEXT: _CHAT_PASSTHROUGH,
        Task.TEXT_TO_IMAGE: _IMAGE_PASSTHROUGH,
        Task.IMAGE_TO_IMAGE: _IMAGE_PASSTHROUGH,
    }
    OPENAI_MESSAGES = True

    def __init__(
        self,
        provider_id: str,
        base_url: str | None,
        *,
        display_name: str | None = None,
        api_key: str | None = None,
        perimeter: str = FOREIGN,
        catalog_scope: str = "full",
        timeout_seconds: float = 60.0,
        retries: int = 2,
        # Price of a million caps in the row's currency (BotHub). Set: the
        # debit is asked for with every chat request.
        caps_price: float | None = None,
        # `vllm`: look at the server's own queue before sending (wave F).
        load_probe: str = "none",
        # Sent as the request's priority; None sends nothing.
        priority: int | None = None,
        # For an attachment that arrives as a blob ref without its bytes.
        load_blob: Callable[[str], bytes] | None = None,
        # Tests hand in a transport; production leaves it alone.
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.name = provider_id
        self.display_name = display_name or provider_id
        self.env_var = provider_key_env(provider_id)
        self.perimeter = provider_perimeter(perimeter)
        self.catalog_scope = "browse" if catalog_scope == "browse" else "full"
        self.base_url = (base_url or "").strip().rstrip("/")
        self._api_key = api_key
        self._retries = retries
        self._caps_price = caps_price
        self.load_probe = load_probe
        self.priority = priority
        self._load_blob = load_blob
        # No default Content-Type: httpx names the right one per request, JSON
        # for a chat and a multipart boundary for an image edit, and a default
        # here would win over both.
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = httpx.AsyncClient(
            base_url=self.base_url or "http://unconfigured.invalid",
            timeout=httpx.Timeout(timeout_seconds, read=max(timeout_seconds, READ_TIMEOUT_SECONDS)),
            headers=headers,
            # A host may carry proxy variables for other software; a request to
            # a server inside the perimeter must never be handed to a proxy.
            trust_env=self.perimeter != INTERNAL,
            transport=transport,
        )

    @property
    def internal(self) -> bool:
        return self.perimeter == INTERNAL

    def is_configured(self) -> bool:
        """An address, and a key unless the server is ours.

        A self-hosted server is commonly started without a key and works
        without one. A hosted service without a key is not a configuration
        that can answer, so it reads «не настроен» and names the variable.
        """
        return bool(self.base_url) and (self.internal or bool(self._api_key))

    # --- the owner's queue ----------------------------------------------------
    async def requests_waiting(self) -> int | None:
        if self.load_probe != "vllm":
            return None
        # The metrics live beside the API, not under it: `/metrics`, no `/v1`.
        url = re.sub(r"/v\d+$", "", self.base_url) + "/metrics"
        try:
            response = await self._client.get(url, timeout=PROBE_TIMEOUT_SECONDS)
            found = _VLLM_WAITING_RE.findall(response.text) if response.is_success else []
            if found:
                return round(sum(float(value) for value in found))
            problem = f"HTTP {response.status_code}, no vllm:num_requests_waiting in it"
        except (httpx.HTTPError, ValueError, OverflowError) as exc:
            problem = f"{type(exc).__name__}: {exc}"
        logger.warning("%s: load probe %s failed: %s", self.name, url, problem)
        # The caller may read its own timeline, so the address stays in the log.
        progress.emit("queue", "проба загрузки не ответила, отправляем без неё")
        return None

    # --- chat ---------------------------------------------------------------
    async def generate(self, request: RouterRequest, model: RegistryModel) -> RouterResponse:
        if request.task in IMAGE_TASKS:
            return await self._generate_image(request, model)
        if request.task is Task.TEXT_TO_EMBEDDINGS:
            return await self._embed(request, model)
        # The row's defaults first, so anything the caller sent lands on top.
        payload: dict[str, Any] = dict(model.default_params)
        payload["model"] = model.wire_id
        payload["messages"] = self._build_messages(request)
        declared = self.SUPPORTED_PARAMS[request.task] + self.PASSTHROUGH_PARAMS[request.task]
        for key in merge_params(declared, model):
            if key in request.params:
                payload[key] = request.params[key]
        self._add_own_fields(payload)

        sink = stream.current_sink()
        if sink is not None:
            data = await self._chat_stream(payload, sink)
        else:
            data = await self._post_json("/chat/completions", payload)
        choices = data.get("choices") or []
        choice0 = choices[0] if choices and isinstance(choices[0], dict) else {}
        message = choice0.get("message") if isinstance(choice0.get("message"), dict) else {}
        text = self._text_of(message.get("content"))
        tool_calls = [c for c in message.get("tool_calls") or [] if isinstance(c, dict)]
        raw_usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        finish = choice0.get("finish_reason")
        if not raw_usage and sink is not None:
            # A server that streams without the closing usage block. A run
            # with no tokens would be booked at zero and slip past a project's
            # limit, so the count is estimated and says so.
            raw_usage = self._estimated_usage(payload, text, tool_calls)
            progress.emit(
                "usage", "сервер не прислал usage в потоке: токены оценены по длине текста"
            )
        details = openai_shaped_usage(raw_usage)
        usage = Usage(
            prompt_tokens=raw_usage.get("prompt_tokens"),
            completion_tokens=raw_usage.get("completion_tokens"),
            total_tokens=raw_usage.get("total_tokens"),
            cache_read_tokens=details["cache_read"],
            cache_write_tokens=details["cache_write"],
            reasoning_tokens=details["reasoning"],
            raw=raw_usage,
        )
        reported = self._reported_cost(raw_usage)
        override, estimate = self._booked_cost(model, reported)
        response = RouterResponse(
            task=request.task,
            provider=self.name,
            model_id=model.model_id,
            usage=usage,
            text=text or None,
            tool_calls=tool_calls,
            raw_meta={
                "finish_reason": finish,
                "provider_request_id": data.get("id"),
                "provider_cost_usd": reported,
                **self._debit(raw_usage),
                # The assistant message as the server wrote it, for an entry
                # point that answers in the same shape (`/v1`): a refusal, a
                # legacy `function_call` and the reasoning a server adds have
                # no field of their own here.
                "openai_message": message,
                "openai_logprobs": choice0.get("logprobs"),
            },
            cost_override_usd=override,
            cost_is_estimate=estimate,
        )

        # A function call is an answer: no text is what it looks like.
        if not text and not tool_calls and not message.get("function_call"):
            failure: ProviderError
            if finish == "length":
                failure = truncated_error(
                    f"{self.display_name} model {model.model_id}",
                    max_tokens=payload.get("max_tokens"),
                    completion_tokens=raw_usage.get("completion_tokens"),
                )
            elif finish == "content_filter":
                failure = ContentFiltered(
                    f"{self.display_name} model {model.model_id} withheld the answer "
                    "(finish_reason=content_filter)"
                )
            else:
                logger.warning(
                    "%s parse miss model=%s sample=%s", self.name, model.model_id,
                    json.dumps(choice0 or data, ensure_ascii=False)[:600],
                )
                failure = EmptyResponse(f"{self.display_name} returned an empty response")
            if raw_usage:
                # The gateway metered the run and charged for it all the same.
                failure.spent = response
            raise failure
        return response

    def _add_own_fields(self, payload: dict[str, Any]) -> None:
        """What the connection itself adds to a request priced by tokens."""
        if self.priority is not None:
            # Last, over anything a caller or the row's defaults said: a
            # project must not be able to put itself ahead of the owner.
            payload["priority"] = self.priority
        self._ask_for_debit(payload)

    def _ask_for_debit(self, payload: dict[str, Any]) -> None:
        """BotHub names what it charged only when asked, in a form as in JSON."""
        if self._caps_price is not None:
            own = payload.get("bothub")
            payload["bothub"] = {**(own if isinstance(own, dict) else {}), "include_usage": True}

    # --- embeddings ----------------------------------------------------------
    async def _embed(self, request: RouterRequest, model: RegistryModel) -> RouterResponse:
        """POST /embeddings: one vector per input, in the order of the inputs."""
        payload: dict[str, Any] = dict(model.default_params)
        for key in merge_params(self.SUPPORTED_PARAMS[request.task], model):
            if key in request.params:
                payload[key] = request.params[key]
        payload["model"] = model.wire_id
        payload["input"] = request.inputs if request.inputs else request.text
        # Numbers, whatever the caller wants to read: not every server knows
        # `base64`, and the entry point packs the vectors itself.
        payload["encoding_format"] = "float"
        self._add_own_fields(payload)

        data = await self._post_json("/embeddings", payload)
        # A flat list of token ids is one text; any other list is a batch.
        batch = request.inputs if request.inputs else [request.text]
        expected = 1 if isinstance(batch[0], int) else len(batch)
        vectors = self._vectors_of(data.get("data"), expected)

        raw_usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        if not raw_usage.get("prompt_tokens") and not raw_usage.get("total_tokens"):
            # Unmetered, the run would be booked at zero and pass a limit by.
            tokens = max(1, self._input_tokens(batch))
            raw_usage = {
                **raw_usage, "prompt_tokens": tokens, "total_tokens": tokens,
                "estimated_by_router": True,
            }
            progress.emit("usage", "сервер не прислал usage: токены оценены по длине текста")
        prompt = raw_usage.get("prompt_tokens") or raw_usage.get("total_tokens")
        reported = self._reported_cost(raw_usage)
        override, estimate = self._booked_cost(model, reported)
        response = RouterResponse(
            task=request.task,
            provider=self.name,
            model_id=model.model_id,
            usage=Usage(
                prompt_tokens=prompt,
                total_tokens=raw_usage.get("total_tokens") or prompt,
                raw=raw_usage,
            ),
            embeddings=vectors,
            raw_meta={
                "provider_request_id": data.get("id"),
                "provider_cost_usd": reported,
                **self._debit(raw_usage),
            },
            cost_override_usd=override,
            cost_is_estimate=estimate,
        )
        if vectors is None:
            logger.warning(
                "%s embeddings parse miss model=%s expected=%d keys=%s",
                self.name, model.model_id, expected, sorted(data),
            )
            failure = EmptyResponse(
                f"{self.display_name} did not return one vector for each of "
                f"{expected} inputs"
            )
            failure.spent = response
            raise failure
        response.text = json.dumps({"vectors": len(vectors), "dimensions": len(vectors[0])})
        return response

    @staticmethod
    def _vectors_of(items: Any, expected: int) -> list[list[float]] | None:
        """The vectors by their `index`, or None unless each input has one."""
        found: dict[int, list[float]] = {}
        for position, item in enumerate(items if isinstance(items, list) else []):
            if not isinstance(item, dict):
                return None
            vector = item.get("embedding")
            if isinstance(vector, str):
                # Asked for numbers and got base64 all the same: float32, little-endian.
                try:
                    raw = base64.b64decode(vector, validate=True)
                    vector = list(struct.unpack(f"<{len(raw) // 4}f", raw))
                except (ValueError, struct.error):
                    return None
            if (
                not isinstance(vector, list) or not vector
                or not all(isinstance(number, (int, float)) for number in vector)
            ):
                return None
            index = item.get("index")
            found[index if isinstance(index, int) else position] = vector
        if sorted(found) != list(range(expected)):
            return None
        return [found[index] for index in range(expected)]

    @classmethod
    def _input_tokens(cls, batch: list[Any]) -> int:
        """Tokens by length, three characters each, as `_estimated_usage` counts;
        token ids are counted as they are."""
        return sum(
            -(-len(item) // 3) if isinstance(item, str)
            else cls._input_tokens(item) if isinstance(item, list)
            else 1
            for item in batch
        )

    # --- streaming ----------------------------------------------------------
    async def _chat_stream(
        self, payload: dict[str, Any], sink: stream.Sink
    ) -> dict[str, Any]:
        """POST /chat/completions as a stream: hand every chunk to `sink` as it
        arrives and return the whole answer, shaped like a non-streamed body.

        A failure before the first chunk is an ordinary one, and a fallback
        policy may answer it with another model. After the first chunk the
        caller already holds half an answer, so the failure is
        `stream_interrupted`, which no policy retries: a second model would
        start its own answer in the middle of the first one's.
        """
        body = dict(payload)
        body["stream"] = True
        # Without this an OpenAI-shaped server sends no usage in a stream.
        body["stream_options"] = {**(body.get("stream_options") or {}), "include_usage": True}
        response = await self._request_with_retry(
            "POST", "/chat/completions", json=body, stream=True
        )
        folded = _StreamedChat()
        relayed = False
        try:
            if "json" in response.headers.get("content-type", ""):
                # The server ignored `stream` and answered whole. Anything
                # else is read as events: not every server names the type.
                await response.aread()
                return self._parsed(response)
            closed = False
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if raw == "[DONE]":
                    closed = True
                    break
                try:
                    chunk = json.loads(raw) if raw else None
                except json.JSONDecodeError:
                    continue
                if not isinstance(chunk, dict):
                    continue
                error = chunk.get("error")
                if isinstance(error, dict) and not chunk.get("choices"):
                    raise self._stream_error(error, relayed)
                folded.add(chunk)
                sink(chunk)
                relayed = True
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
            if relayed:
                raise StreamInterrupted(
                    f"{self.display_name} stopped in the middle of the answer: "
                    f"{type(exc).__name__}"
                ) from exc
            if isinstance(exc, httpx.TimeoutException):
                raise ProviderTimeout("Provider did not answer within the read timeout") from exc
            raise ProviderUnavailable("Could not reach upstream provider") from exc
        finally:
            await response.aclose()
        if relayed and not closed and folded.finish is None:
            # The connection ended politely and the answer did not: no reason
            # it stopped and no closing line. Half an answer, as above.
            raise StreamInterrupted(
                f"{self.display_name} closed the stream before the answer ended"
            )
        return folded.body()

    def _stream_error(self, error: dict[str, Any], relayed: bool) -> ProviderError:
        """An `error` object a gateway sent inside the stream."""
        message = str(error.get("message") or f"{self.display_name} error")
        if relayed:
            return StreamInterrupted(
                f"{self.display_name} stopped in the middle of the answer: {message}"
            )
        code = error.get("code")
        if code in (429, 500, 502, 503, 504):
            return ProviderUnavailable(f"{self.display_name} temporarily unavailable: {message}")
        return provider_error_for(message, provider_status=code if isinstance(code, int) else None)

    @staticmethod
    def _estimated_usage(
        payload: dict[str, Any], text: str, tool_calls: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Tokens by length, for a run the server did not meter.

        Three characters a token: the usual four is right for English and
        about half the truth for Cyrillic, and a guess that feeds a limit
        should err upwards. Everything the model was sent is counted, the
        tool definitions and earlier tool calls with it. A picture is counted
        as a flat thousand, since its length in characters says nothing.
        """
        pictures = 0

        def length(value: Any) -> int:
            nonlocal pictures
            if isinstance(value, str):
                if value.startswith("data:"):
                    pictures += 1
                    return 0
                return len(value)
            if isinstance(value, dict):
                return sum(length(v) for v in value.values())
            if isinstance(value, list):
                return sum(length(v) for v in value)
            return 0

        asked = length(payload.get("messages")) + length(payload.get("tools"))
        answered = len(text) + length(tool_calls)
        prompt = max(1, -(-asked // 3)) + 1000 * pictures
        completion = max(1, -(-answered // 3))
        return {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
            "estimated_by_router": True,
        }

    @staticmethod
    def _build_messages(request: RouterRequest) -> list[dict[str, Any]]:
        images = [p for p in (_image_part(a) for a in request.attachments) if p]
        if request.messages:
            messages = [dict(m) for m in request.messages]
            if images:
                # Onto the last user turn, which is what the images are about.
                for message in reversed(messages):
                    if message.get("role") in (None, "user"):
                        content = message.get("content")
                        parts = (
                            [{"type": "text", "text": content}]
                            if isinstance(content, str)
                            else list(content or [])
                        )
                        message["content"] = parts + images
                        break
                else:
                    messages.append({"role": "user", "content": images})
            return messages
        if images:
            parts: list[dict[str, Any]] = []
            if request.text:
                parts.append({"type": "text", "text": request.text})
            return [{"role": "user", "content": parts + images}]
        if request.text is not None:
            return [{"role": "user", "content": request.text}]
        raise ProviderError("Request has neither `text` nor `messages`")

    @staticmethod
    def _text_of(content: Any) -> str:
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            parts = [
                item["text"].strip()
                for item in content
                if isinstance(item, dict) and isinstance(item.get("text"), str)
                and item["text"].strip()
            ]
            return "\n".join(parts)
        return ""

    # --- cost ---------------------------------------------------------------
    @staticmethod
    def _reported_cost(raw_usage: Any) -> float | None:
        """`usage.cost`, where the server sends one (a gateway does, a
        self-hosted server does not)."""
        if not isinstance(raw_usage, dict):
            return None
        try:
            value = raw_usage.get("cost")
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    def _debit(self, raw_usage: dict[str, Any]) -> dict[str, float]:
        """What the gateway debited, in caps, and what one costs.

        Empty when the connection does not ask for it or the answer does not
        say: the run is then priced as it was before.
        """
        block = raw_usage.get("bothub")
        caps = block.get("caps") if isinstance(block, dict) else None
        if self._caps_price is None or isinstance(caps, bool) or not isinstance(caps, (int, float)):
            return {}
        if not math.isfinite(caps) or caps < 0:
            return {}
        return {
            "provider_charged_units": float(caps),
            "provider_unit_price": self._caps_price / 1e6,
        }

    @staticmethod
    def _booked_cost(
        model: RegistryModel, reported: float | None
    ) -> tuple[float | None, bool]:
        """What goes into the log as the cost, and whether it is an estimate.

        A gateway's `usage.cost` is the upstream list price in dollars, not
        what the gateway debits (BotHub, measured in ADR-0011). It is the only
        number available before the provider's own currency and factors exist,
        so it is booked — marked `estimated`, never `provider`, because nobody
        was charged that sum. A row whose price a human confirmed is priced
        from the registry instead: that number was vouched for, this one was not.
        """
        if reported is None or model.price_is_verified:
            return None, False
        return reported, True

    # --- images -------------------------------------------------------------
    async def _generate_image(
        self, request: RouterRequest, model: RegistryModel
    ) -> RouterResponse:
        fields: dict[str, Any] = dict(model.default_params)
        fields["model"] = model.wire_id
        if request.text:
            fields["prompt"] = request.text
        known = self.SUPPORTED_PARAMS[request.task] + self.PASSTHROUGH_PARAMS[request.task]
        for key in merge_params(known, model):
            if key in request.params:
                fields[key] = request.params[key]
        self._ask_for_debit(fields)

        if request.task is Task.IMAGE_TO_IMAGE:
            data = await self._post_edit(request, fields)
        else:
            data = await self._post_json("/images/generations", fields, timeout=180.0)

        attachments: list[Attachment] = []
        for item in data.get("data") or []:
            if not isinstance(item, dict):
                continue
            mime = str(item.get("media_type") or "image/png")
            b64 = item.get("b64_json")
            if isinstance(b64, str) and b64.strip():
                content = base64.b64decode(b64)
                attachments.append(Attachment(
                    kind="image", mime=picture_mime(content) or mime, data=content,
                ))
            elif isinstance(item.get("url"), str) and item["url"].strip():
                attachments.append(Attachment(kind="image", mime=mime, url=item["url"]))
        if not attachments:
            logger.warning(
                "%s images parse miss model=%s sample=%s", self.name, model.model_id,
                json.dumps(data, ensure_ascii=False)[:600],
            )
            raise EmptyResponse(f"{self.display_name} returned no image")

        raw_usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        usage = Usage(
            # OpenAI's images API has its own names for the two counts.
            prompt_tokens=raw_usage.get("prompt_tokens", raw_usage.get("input_tokens")),
            completion_tokens=raw_usage.get(
                "completion_tokens", raw_usage.get("output_tokens")
            ),
            total_tokens=raw_usage.get("total_tokens"),
            images=len(attachments),
            raw=raw_usage,
        )
        reported = self._reported_cost(raw_usage)
        override, estimate = self._booked_cost(model, reported)
        return RouterResponse(
            task=request.task,
            provider=self.name,
            model_id=model.model_id,
            usage=usage,
            attachments=attachments,
            raw_meta={
                "provider_request_id": data.get("id"),
                "provider_cost_usd": reported,
                **self._debit(raw_usage),
            },
            cost_override_usd=override,
            cost_is_estimate=estimate,
        )

    async def _post_edit(
        self, request: RouterRequest, fields: dict[str, Any]
    ) -> dict[str, Any]:
        """POST /images/edits, which is a form with files and not a JSON body."""
        files: list[tuple[str, tuple[str, bytes, str]]] = []
        pictures = [a for a in request.attachments if a.kind == "image"]
        sources = sum(a.role != "mask" for a in pictures)
        for index, att in enumerate(pictures):
            content = self._bytes_of(att)
            name = "mask" if att.role == "mask" else "image"
            extension = (att.mime.split("/")[-1] or "png").replace("jpeg", "jpg")
            # Several pictures are an array, and OpenAI spells its name so.
            field = "image[]" if name == "image" and sources > 1 else name
            files.append((field, (f"{name}{index}.{extension}", content, att.mime)))
        if not sources:
            raise BadRequest("image-to-image needs an input image")
        form = {
            key: value if isinstance(value, str) else json.dumps(value)
            for key, value in fields.items()
        }
        response = await self._request_with_retry(
            "POST", "/images/edits", data=form, files=files, timeout=180.0,
        )
        return self._parsed(response)

    def _bytes_of(self, att: Attachment) -> bytes:
        if att.data is not None:
            return att.data
        if att.ref and self._load_blob is not None:
            return self._load_blob(att.ref)
        raise BadRequest(
            "An input image must be uploaded with the request; "
            "this provider is not handed links"
        )

    # --- catalog ------------------------------------------------------------
    async def list_catalog(self) -> list[RegistryModel] | None:
        if not self.is_configured():
            return None
        response = await self._request_with_retry("GET", "/models")
        payload = self._parsed(response)
        raw = payload.get("data")
        if not isinstance(raw, list):
            return None
        rows = [m for m in (self._catalog_row(item) for item in raw) if m is not None]
        # Two addresses may differ in the hidden part alone (`gpt://` and
        # `emb://`); an id must mean one model, so those keep the whole name.
        held = Counter(m.model_id for m in rows)
        for row in rows:
            if row.upstream_id and held[row.model_id] > 1:
                row.model_id, row.upstream_id = row.upstream_id, None
        return rows

    def _catalog_row(self, raw: Any) -> RegistryModel | None:
        if not isinstance(raw, dict):
            return None
        model_id = str(raw.get("id") or "").strip()
        if not model_id:
            return None
        model_id, upstream_id = split_address(model_id)
        vendor = str(raw.get("owned_by") or "").strip()
        if not vendor or vendor in ("system", "library", "vllm", "user", "organization-owner"):
            # `owned_by` is filler on most servers; an id such as
            # `openai/gpt-4.1-mini` names its vendor itself.
            # What is left of an address starts with the model, not the vendor.
            named = "/" in model_id and upstream_id is None
            vendor = model_id.split("/", 1)[0] if named else self.name
        tasks = self._tasks_of(raw)
        context = raw.get("context_length") or raw.get("max_model_len") or 0
        try:
            context = int(context)
        except (TypeError, ValueError):
            context = 0
        base = dict(
            service_provider_id=self.name,
            model_provider=vendor,
            model_id=model_id,
            upstream_id=upstream_id,
            display_name=split_address(str(raw.get("name") or model_id))[0],
            tasks=tasks,
            context_length=context,
            source="catalog",
            is_active=True,
        )
        if self.internal:
            # A server inside the perimeter charges nothing per request: its
            # cost is rent, booked elsewhere. The row must read «бесплатно»,
            # not «цены нет», or it stays out of automatic selection and its
            # runs are marked `unpriced`.
            return RegistryModel(
                **base,
                tier="free",
                price_source="served inside the perimeter, no per-request charge",
                price_source_kind="manual",
            )
        return RegistryModel(**base, price_source_kind="unknown")

    @staticmethod
    def _tasks_of(raw: dict[str, Any]) -> tuple[Task, ...]:
        """Text, plus what the catalog says about pictures when it says it,
        and embeddings by the catalog's word or by the model's name.

        Most servers list an id and nothing else, so the honest default is
        chat. A gateway that publishes OpenRouter's `architecture` block is
        read; anything else is for the operator to set on the row.
        """
        arch = raw.get("architecture") if isinstance(raw.get("architecture"), dict) else {}
        inputs = {str(v) for v in (arch.get("input_modalities") or [])}
        outputs = {str(v) for v in (arch.get("output_modalities") or [])}
        if outputs & {"embeddings", "embedding"}:
            return (Task.TEXT_TO_EMBEDDINGS,)
        if not outputs:
            name = str(raw.get("id") or "")
            if _EMBEDS_RE.search(name) and "rerank" not in name.lower():
                return (Task.TEXT_TO_EMBEDDINGS,)
        tasks: list[Task] = []
        if not outputs or "text" in outputs:
            tasks.append(Task.TEXT_TO_TEXT)
            if "image" in inputs:
                tasks.append(Task.IMAGE_TO_TEXT)
        if "image" in outputs:
            tasks.append(Task.TEXT_TO_IMAGE)
            if "image" in inputs:
                tasks.append(Task.IMAGE_TO_IMAGE)
        return tuple(tasks) or (Task.TEXT_TO_TEXT,)

    # --- transport ----------------------------------------------------------
    async def _post_json(
        self, path: str, payload: dict[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"json": payload}
        if timeout is not None:
            kwargs["timeout"] = timeout
        response = await self._request_with_retry("POST", path, **kwargs)
        return self._parsed(response)

    def _parsed(self, response: httpx.Response) -> dict[str, Any]:
        try:
            data = response.json()
        except json.JSONDecodeError as exc:
            raise ProviderUnavailable(f"{self.display_name} returned invalid JSON") from exc
        if not isinstance(data, dict):
            raise ProviderError(f"{self.display_name} returned an unexpected payload")
        error = data.get("error")
        if isinstance(error, dict) and "choices" not in data and "data" not in data:
            # A gateway may report an upstream failure inside a 200 body.
            message = str(error.get("message") or f"{self.display_name} error")
            code = error.get("code")
            if code in (429, 500, 502, 503, 504):
                raise ProviderUnavailable(f"{self.display_name} temporarily unavailable: {message}")
            raise provider_error_for(message, provider_status=code if isinstance(code, int) else None)
        return data
