"""No model id in the code: the default is the first of the provider's own
catalog (ADR-0014)."""

from __future__ import annotations

import pytest

from router_mcp.blobs.store import BlobStore
from router_mcp.config import Settings
from router_mcp.domain.errors import ModelUnavailable
from router_mcp.domain.messages import RouterRequest
from router_mcp.domain.task import Task
from router_mcp.routing.router import ModelRouter
from tests.test_codex_main_model import (
    NOT_FOUND,
    PROVIDER,
    FakeResponses,
    _image_request,
    _row,
    _setup,
)


def _ranked():
    # Alphabetical order and the provider's order disagree on purpose.
    return [
        _row("gpt-a-old", Task.TEXT_TO_TEXT, catalog_rank=9),
        _row("gpt-m-second", Task.TEXT_TO_TEXT, catalog_rank=2),
        _row("gpt-z-first", Task.TEXT_TO_TEXT, catalog_rank=1),
        _row("gpt-image-2", Task.TEXT_TO_IMAGE),
    ]


def test_the_code_names_no_text_model():
    fields = Settings.model_fields
    assert fields["codex_image_main_model"].default == ""
    assert "--model" not in fields["codex_command"].default


async def test_the_catalog_order_is_read_and_survives_a_sync(tmp_path):
    db, registry, adapter = await _setup(tmp_path, FakeResponses({}), [], main="")

    async def catalog(path, params):
        return {"models": [
            {"slug": "gpt-a-old", "priority": 9},
            {"slug": "gpt-z-first", "priority": catalog.first},
            {"slug": "gpt-unranked"},
        ]}

    catalog.first = 1
    adapter._get_json = catalog
    try:
        await registry.sync_provider(PROVIDER)
        assert (await db.get_registry_model(PROVIDER, "gpt-z-first")).catalog_rank == 1
        assert (await db.get_registry_model(PROVIDER, "gpt-unranked")).catalog_rank is None
        catalog.first = 12
        await registry.sync_provider(PROVIDER)
        assert (await db.get_registry_model(PROVIDER, "gpt-z-first")).catalog_rank == 12
    finally:
        await db.close()


async def test_a_picture_is_led_by_the_first_of_the_catalog(tmp_path):
    backend = FakeResponses({"gpt-z-first": (404, NOT_FOUND)})
    db, _, adapter = await _setup(tmp_path, backend, _ranked(), main="")
    try:
        # An answer from an older model does not outrank the provider's order.
        await db.confirm_registry_model(PROVIDER, "gpt-a-old")
        row = await db.get_registry_model(PROVIDER, "gpt-image-2")
        response = await adapter.generate(_image_request(), row)
        assert backend.models == ["gpt-z-first", "gpt-m-second"]
        assert "gpt-z-first failed" in response.raw_meta["fallback_reason"]

        # Choosing the next live one is the rule, not a fallback.
        response = await adapter.generate(_image_request(), row)
        assert response.raw_meta["main_model"] == "gpt-m-second"
        assert "fallback_reason" not in response.raw_meta
    finally:
        await db.close()


async def test_nobody_to_lead_says_so(tmp_path):
    backend = FakeResponses({})
    db, _, adapter = await _setup(
        tmp_path, backend, [_row("gpt-image-2", Task.TEXT_TO_IMAGE)], main=""
    )
    try:
        row = await db.get_registry_model(PROVIDER, "gpt-image-2")
        with pytest.raises(ModelUnavailable) as info:
            await adapter.generate(_image_request(), row)
        assert info.value.hint["kind"] == "refresh_catalog"
        assert backend.models == []
    finally:
        await db.close()


async def test_a_named_provider_answers_with_its_default(tmp_path):
    db, registry, adapter = await _setup(tmp_path, FakeResponses({}), _ranked(), main="")
    router = ModelRouter(db, registry, {PROVIDER: adapter}, BlobStore(str(tmp_path / "blobs")))

    async def picked(**kw) -> str:
        request = RouterRequest(task=Task.TEXT_TO_TEXT, external_user_id="u", text="hi", **kw)
        return (await router.plan(request, allow_sync=False))[0].model.model_id

    try:
        assert await picked(provider_hint=PROVIDER) == "gpt-z-first"
        # No provider named: ranks do not take part, the choice is as before.
        assert await picked() == "gpt-a-old"
    finally:
        await db.close()
