"""Failures a provider charged for keep their cost: OpenRouter, DeepSeek, Claude.

The real adapters over a scripted transport and through the real router. The
gateway side of the same rule is in `test_caps_debit.py`.
"""

from __future__ import annotations

import httpx
import pytest

from router_mcp.adapters.claude_api import ClaudeApiAdapter
from router_mcp.adapters.deepseek import DeepSeekAdapter
from router_mcp.adapters.openrouter import OpenRouterAdapter
from router_mcp.blobs.store import BlobStore
from router_mcp.domain.errors import ProviderError
from router_mcp.domain.messages import RouterRequest
from router_mcp.domain.task import Task
from router_mcp.registry.models import RegistryModel
from router_mcp.registry.service import RegistryService
from router_mcp.routing.router import ModelRouter
from router_mcp.storage.database import Database


async def _failed_row(tmp_path, adapter, answer: dict, task: Task = Task.TEXT_TO_TEXT, **fields):
    """Dispatch one request answered with `answer`; the error's code and its row."""
    await adapter._client.aclose()
    adapter._client = httpx.AsyncClient(
        base_url="https://p.test",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=answer)),
    )
    db = Database(str(tmp_path / "f.db"))
    await db.init()
    await db.upsert_service_provider(adapter.name, adapter.name, adapter.name, None)
    await db.upsert_registry_model(RegistryModel(
        service_provider_id=adapter.name, model_provider="x", model_id="m", display_name="m",
        tasks=(task,), tier="cheap", prompt_price=0.001, completion_price=0.002,
        image_price=5.0, source="manual", price_source_kind="manual", **fields,
    ))
    router = ModelRouter(
        db, RegistryService(db, adapters={}), {adapter.name: adapter},
        BlobStore(str(tmp_path / "b")),
    )
    with pytest.raises(ProviderError) as failed:
        await router.dispatch(RouterRequest(
            task, "u", text="ping", model_id="m", provider_hint=adapter.name,
        ))
    row = await db.get_request_log((await db.list_request_logs(limit=1))[0]["id"])
    await db.close()
    assert row["status"] == "error"
    return failed.value.code, row


def _openai(finish: str, **usage) -> dict:
    return {
        "id": "g", "choices": [{"message": {"content": ""}, "finish_reason": finish}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, **usage},
    }


@pytest.mark.parametrize("finish, code", [
    ("length", "response_truncated"), ("stop", "empty_response"),
])
async def test_deepseek_is_priced_by_its_tokens(tmp_path, finish, code):
    got, row = await _failed_row(tmp_path, DeepSeekAdapter("k", "https://p.test"), _openai(finish))
    assert got == code and row["finish_reason"] == finish
    assert (row["prompt_tokens"], row["completion_tokens"]) == (10, 5)
    assert row["cost_source"] == "computed" and row["cost_usd"] == pytest.approx(0.02)


@pytest.mark.parametrize("finish, code", [
    ("length", "response_truncated"), ("content_filter", "content_filter"),
    ("stop", "empty_response"),
])
@pytest.mark.parametrize("charged", [0.0123, 0])
async def test_openrouter_books_the_sum_it_charged(tmp_path, finish, code, charged):
    """Not the registry's 0.02: an empty answer it did not charge for is free."""
    got, row = await _failed_row(
        tmp_path, OpenRouterAdapter("k", "https://p.test"), _openai(finish, cost=charged)
    )
    assert got == code
    assert row["cost_source"] == "provider" and row["cost_usd"] == pytest.approx(charged)
    assert row["completion_tokens"] == 5


async def test_openrouter_naming_no_sum_leaves_the_failure_without_a_cost(tmp_path):
    _code, row = await _failed_row(
        tmp_path, OpenRouterAdapter("k", "https://p.test"), _openai("length")
    )
    assert row["cost_usd"] == 0 and row["prompt_tokens"] is None


async def test_an_openrouter_picture_that_did_not_come(tmp_path):
    code, row = await _failed_row(
        tmp_path, OpenRouterAdapter("k", "https://p.test"),
        {"id": "i", "data": [], "usage": {"prompt_tokens": 10, "cost": 0.04}},
        Task.TEXT_TO_IMAGE, capabilities=("images_api",),
    )
    # What was charged, and never the price of a picture nobody got.
    assert code == "empty_response" and row["cost_usd"] == pytest.approx(0.04)


def _claude(stop: str, content: list | None = None, category: str | None = None) -> dict:
    return {
        "content": content or [], "stop_reason": stop,
        "stop_details": {"type": "refusal", "category": category} if stop == "refusal" else None,
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }


@pytest.mark.parametrize("answer, code", [
    (_claude("max_tokens"), "response_truncated"),
    (_claude("end_turn"), "empty_response"),
    (_claude("refusal", category="bio"), "content_filter"),
    (_claude("refusal", [{"type": "thinking", "thinking": "hm"}], "cyber"), "content_filter"),
])
async def test_claude_is_priced_by_its_tokens(tmp_path, answer, code):
    got, row = await _failed_row(tmp_path, ClaudeApiAdapter("k", "https://p.test"), answer)
    assert got == code
    assert row["cost_source"] == "computed" and row["cost_usd"] == pytest.approx(0.02)


@pytest.mark.parametrize("category", ["cyber", None])
async def test_a_claude_refusal_anthropic_does_not_bill_is_free(tmp_path, category):
    code, row = await _failed_row(
        tmp_path, ClaudeApiAdapter("k", "https://p.test"), _claude("refusal", category=category)
    )
    assert code == "content_filter" and row["cost_usd"] == 0 and row["prompt_tokens"] is None
