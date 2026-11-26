"""Deepgram: a model the key may not use is replaced by nova-2, and says so.

The replacement predates this test; what it pins is that it is not silent. The
router reads `raw_meta["fallback_reason"]` and carries it into the log and the
reply, the same way it carries a ladder fallback (found in the review of
ADR-0011's wave A: a project granted one model was answered by another with
nothing anywhere saying so).
"""

from __future__ import annotations

import httpx
import pytest

from router_mcp.adapters.deepgram import DeepgramAdapter
from router_mcp.domain.messages import Attachment, RouterRequest
from router_mcp.domain.modality import Modality
from router_mcp.domain.task import Task
from router_mcp.registry.models import RegistryModel

BASE = "https://deepgram.test/v1"
ANSWER = {
    "metadata": {"duration": 2.5},
    "results": {"channels": [{"alternatives": [{"transcript": "привет"}]}]},
}


def _adapter(refuse: set[str]):
    asked: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        model = request.url.params["model"]
        asked.append(model)
        if model in refuse:
            return httpx.Response(200, json={"err_code": "INSUFFICIENT_PERMISSIONS"})
        return httpx.Response(200, json=ANSWER)

    adapter = DeepgramAdapter(api_key="k", base_url=BASE, retries=0)
    adapter._client = httpx.AsyncClient(base_url=BASE, transport=httpx.MockTransport(handle))
    return adapter, asked


def _model(model_id: str) -> RegistryModel:
    return RegistryModel(
        service_provider_id="deepgram",
        model_provider="deepgram",
        model_id=model_id,
        display_name=model_id,
        modalities=(Modality.STT,),
        source="manual",
        price_source_kind="manual",
    )


def _request() -> RouterRequest:
    return RouterRequest(
        Task.SPEECH_TO_TEXT, "u", attachments=[Attachment("audio", "audio/ogg", data=b"x")]
    )


@pytest.mark.asyncio
async def test_a_replaced_model_is_reported():
    adapter, asked = _adapter(refuse={"nova-3"})
    response = await adapter.generate(_request(), _model("nova-3"))
    assert asked == ["nova-3", "nova-2"]
    assert response.text == "привет"
    assert "nova-3" in response.raw_meta["fallback_reason"]
    assert "nova-2" in response.raw_meta["fallback_reason"]


@pytest.mark.asyncio
async def test_a_model_that_answers_reports_nothing():
    adapter, asked = _adapter(refuse=set())
    response = await adapter.generate(_request(), _model("nova-3"))
    assert asked == ["nova-3"]
    assert "fallback_reason" not in response.raw_meta
