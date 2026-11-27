"""A provider that is a row: any server speaking the OpenAI HTTP API.

One instance per `service_providers` row with `adapter = 'openai-compat'`
(ADR-0011): a self-hosted vLLM, an Ollama through its `/v1` path, a gateway
such as BotHub. Nothing here is specific to one of them — the row carries the
address, the perimeter and the catalog scope, the environment carries the key.

What the class cannot declare, the instance does: `name`, `env_var`,
`perimeter` and `catalog_scope` are set per row, because the same code serves
a market of three hundred ids and a server with one model.
"""

from __future__ import annotations

import base64
import json
import logging
from typing import Any, Callable

import httpx

from router_mcp.adapters.base import (
    ProviderAdapter,
    RetryClientMixin,
    merge_params,
    openai_shaped_usage,
    provider_error_for,
    truncated_error,
)
from router_mcp.config import provider_key_env
from router_mcp.domain.errors import (
    BadRequest,
    ContentFiltered,
    EmptyResponse,
    ProviderError,
    ProviderUnavailable,
)
from router_mcp.domain.messages import Attachment, RouterRequest, RouterResponse, Usage
from router_mcp.domain.task import Task
from router_mcp.registry.models import RegistryModel

logger = logging.getLogger(__name__)

IMAGE_TASKS = (Task.TEXT_TO_IMAGE, Task.IMAGE_TO_IMAGE)

# An answer may take minutes when the server has to load the model first (an
# Ollama holding one model in memory) or simply generates a long text on a
# shared GPU. The chat default of 60 seconds cut such requests off while the
# server kept working; nginx in front of the router already waits longer.
READ_TIMEOUT_SECONDS = 300.0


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
    }
    _CHAT_PARAMS = ("temperature", "max_tokens", "top_p")
    _IMAGE_PARAMS = ("size", "quality", "n")
    # The common denominator. A server's own knobs (`response_format`, `seed`,
    # `chat_template_kwargs`) are let through per model with `extra_params`,
    # and what a model must always be sent goes into its `default_params`.
    SUPPORTED_PARAMS = {
        Task.TEXT_TO_TEXT: _CHAT_PARAMS,
        Task.IMAGE_TO_TEXT: _CHAT_PARAMS,
        Task.TEXT_TO_IMAGE: _IMAGE_PARAMS,
        Task.IMAGE_TO_IMAGE: _IMAGE_PARAMS,
    }

    def __init__(
        self,
        provider_id: str,
        base_url: str | None,
        *,
        display_name: str | None = None,
        api_key: str | None = None,
        perimeter: str = "external",
        catalog_scope: str = "full",
        timeout_seconds: float = 60.0,
        retries: int = 2,
        # For an attachment that arrives as a blob ref without its bytes.
        load_blob: Callable[[str], bytes] | None = None,
        # Tests hand in a transport; production leaves it alone.
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.name = provider_id
        self.display_name = display_name or provider_id
        self.env_var = provider_key_env(provider_id)
        self.perimeter = perimeter if perimeter == "internal" else "external"
        self.catalog_scope = "browse" if catalog_scope == "browse" else "full"
        self.base_url = (base_url or "").strip().rstrip("/")
        self._api_key = api_key
        self._retries = retries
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
            trust_env=self.perimeter != "internal",
            transport=transport,
        )

    @property
    def internal(self) -> bool:
        return self.perimeter == "internal"

    def is_configured(self) -> bool:
        """An address, and a key unless the server is ours.

        A self-hosted server is commonly started without a key and works
        without one. A hosted service without a key is not a configuration
        that can answer, so it reads «не настроен» and names the variable.
        """
        return bool(self.base_url) and (self.internal or bool(self._api_key))

    # --- chat ---------------------------------------------------------------
    async def generate(self, request: RouterRequest, model: RegistryModel) -> RouterResponse:
        if request.task in IMAGE_TASKS:
            return await self._generate_image(request, model)
        # The row's defaults first, so anything the caller sent lands on top.
        payload: dict[str, Any] = dict(model.default_params)
        payload["model"] = model.model_id
        payload["messages"] = self._build_messages(request)
        for key in merge_params(self.SUPPORTED_PARAMS[request.task], model):
            if key in request.params:
                payload[key] = request.params[key]

        data = await self._post_json("/chat/completions", payload)
        choices = data.get("choices") or []
        choice0 = choices[0] if choices and isinstance(choices[0], dict) else {}
        message = choice0.get("message") if isinstance(choice0.get("message"), dict) else {}
        text = self._text_of(message.get("content"))
        raw_usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        finish = choice0.get("finish_reason")
        if not text:
            if finish == "length":
                raise truncated_error(
                    f"{self.display_name} model {model.model_id}",
                    max_tokens=payload.get("max_tokens"),
                    completion_tokens=raw_usage.get("completion_tokens"),
                )
            if finish == "content_filter":
                raise ContentFiltered(
                    f"{self.display_name} model {model.model_id} withheld the answer "
                    "(finish_reason=content_filter)"
                )
            logger.warning(
                "%s parse miss model=%s sample=%s", self.name, model.model_id,
                json.dumps(choice0 or data, ensure_ascii=False)[:600],
            )
            raise EmptyResponse(f"{self.display_name} returned an empty response")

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
        return RouterResponse(
            task=request.task,
            provider=self.name,
            model_id=model.model_id,
            usage=usage,
            text=text,
            raw_meta={
                "finish_reason": finish,
                "provider_request_id": data.get("id"),
                "provider_cost_usd": reported,
            },
            cost_override_usd=override,
            cost_is_estimate=estimate,
        )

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
        fields["model"] = model.model_id
        if request.text:
            fields["prompt"] = request.text
        for key in merge_params(self.SUPPORTED_PARAMS[request.task], model):
            if key in request.params:
                fields[key] = request.params[key]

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
                attachments.append(
                    Attachment(kind="image", mime=mime, data=base64.b64decode(b64))
                )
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
            prompt_tokens=raw_usage.get("prompt_tokens"),
            completion_tokens=raw_usage.get("completion_tokens"),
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
            raw_meta={"provider_request_id": data.get("id"), "provider_cost_usd": reported},
            cost_override_usd=override,
            cost_is_estimate=estimate,
        )

    async def _post_edit(
        self, request: RouterRequest, fields: dict[str, Any]
    ) -> dict[str, Any]:
        """POST /images/edits, which is a form with files and not a JSON body."""
        files: list[tuple[str, tuple[str, bytes, str]]] = []
        for index, att in enumerate(a for a in request.attachments if a.kind == "image"):
            content = self._bytes_of(att)
            name = "mask" if att.role == "mask" else "image"
            extension = (att.mime.split("/")[-1] or "png").replace("jpeg", "jpg")
            files.append((name, (f"{name}{index}.{extension}", content, att.mime)))
        if not any(name == "image" for name, _ in files):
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
        return [m for m in (self._catalog_row(item) for item in raw) if m is not None]

    def _catalog_row(self, raw: Any) -> RegistryModel | None:
        if not isinstance(raw, dict):
            return None
        model_id = str(raw.get("id") or "").strip()
        if not model_id:
            return None
        vendor = str(raw.get("owned_by") or "").strip()
        if not vendor or vendor in ("system", "library", "vllm", "user", "organization-owner"):
            # `owned_by` is filler on most servers; an id such as
            # `openai/gpt-4.1-mini` names its vendor itself.
            vendor = model_id.split("/", 1)[0] if "/" in model_id else self.name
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
            display_name=str(raw.get("name") or model_id),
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
        """Text, plus what the catalog says about pictures when it says it.

        Most servers list an id and nothing else, so the honest default is
        chat. A gateway that publishes OpenRouter's `architecture` block is
        read; anything else is for the operator to set on the row.
        """
        arch = raw.get("architecture") if isinstance(raw.get("architecture"), dict) else {}
        inputs = {str(v) for v in (arch.get("input_modalities") or [])}
        outputs = {str(v) for v in (arch.get("output_modalities") or [])}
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
