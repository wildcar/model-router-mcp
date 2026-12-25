"""The account's folder is not part of a model's name (SPEC 58)."""

from __future__ import annotations

import json

import aiosqlite
import httpx
import pytest

from router_mcp.adapters.openai_compat import OpenAICompatAdapter
from router_mcp.domain.messages import RouterRequest
from router_mcp.domain.task import Task
from router_mcp.registry.models import split_address
from router_mcp.registry.service import RegistryService
from router_mcp.runtime import get_core
from router_mcp.storage.database import Database

FOLDER = "b1gtestfolder0000000"
CHAT = f"gpt://{FOLDER}/yandexgpt/latest"
VECTORS = f"emb://{FOLDER}/text-embeddings/latest"


class FakeStudio:
    def __init__(self, ids=(CHAT, VECTORS)) -> None:
        self.ids = ids
        self.sent: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [
                {"id": i, "owned_by": "system"} for i in self.ids
            ]})
        self.sent.append(json.loads(request.content)["model"])
        usage = {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3}
        if request.url.path.endswith("/embeddings"):
            return httpx.Response(200, json={
                "data": [{"index": 0, "embedding": [0.1, 0.2]}], "usage": usage,
            })
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "да"}, "finish_reason": "stop"}], "usage": usage,
        })


def _adapter(server: FakeStudio) -> OpenAICompatAdapter:
    return OpenAICompatAdapter(
        "studio", "http://studio.test/v1", api_key="k", transport=httpx.MockTransport(server)
    )


@pytest.mark.parametrize("name", [
    "openai/gpt-4.1-mini", "bge-m3:latest", "gpt://short/yandexgpt", f"gpt://{FOLDER}/",
])
def test_other_names_are_left_alone(name):
    assert split_address(name) == (name, None)


async def test_the_catalog_shows_the_short_name_and_the_request_carries_the_address():
    server = FakeStudio()
    adapter = _adapter(server)
    chat, vectors = await adapter.list_catalog()
    assert (chat.model_id, chat.display_name) == ("yandexgpt/latest",) * 2
    assert chat.model_provider == "studio"
    assert vectors.model_id == "text-embeddings/latest"
    assert vectors.tasks == (Task.TEXT_TO_EMBEDDINGS,)
    answer = await adapter.generate(RouterRequest(external_user_id="u", task=Task.TEXT_TO_TEXT, text="?"), chat)
    assert answer.model_id == "yandexgpt/latest"
    await adapter.generate(RouterRequest(external_user_id="u", task=Task.TEXT_TO_EMBEDDINGS, text="?"), vectors)
    assert server.sent == [CHAT, VECTORS]
    await adapter.close()


async def test_addresses_that_differ_in_the_hidden_part_stay_whole():
    ids = (f"gpt://{FOLDER}/same", f"emb://{FOLDER}/same", CHAT)
    adapter = _adapter(FakeStudio(ids))
    rows = await adapter.list_catalog()
    assert [r.model_id for r in rows] == [ids[0], ids[1], "yandexgpt/latest"]
    assert [r.wire_id for r in rows] == list(ids)
    await adapter.close()


async def test_a_stored_row_is_renamed_with_its_price_grant_and_log(tmp_path):
    path = str(tmp_path / "old.db")
    db = Database(path)
    await db.init()
    await db.create_project("app", "app")
    await db.close()
    stamp = "2026-12-23T00:00:00Z"
    async with aiosqlite.connect(path) as conn:
        await conn.execute("ALTER TABLE registry_models DROP COLUMN upstream_id")
        await conn.execute(
            "INSERT INTO service_providers (id, display_name, adapter, base_url, created_at) "
            "VALUES ('studio', 's', 'openai-compat', 'http://studio.test/v1', ?)", (stamp,))
        for model_id in (CHAT, f"gpt://{FOLDER}/same", f"emb://{FOLDER}/same", "a/b"):
            await conn.execute(
                "INSERT INTO registry_models (service_provider_id, model_provider, model_id, "
                "display_name, modality, tasks, prompt_price, price_source_kind, created_at, "
                "updated_at) VALUES ('studio', 'x', ?, ?, 'chat', 'text-to-text', 0.5, "
                "'manual', ?, ?)", (model_id, model_id, stamp, stamp))
        await conn.execute(
            "INSERT INTO project_models (project_id, service_provider_id, model_id, granted_at) "
            "VALUES ('app', 'studio', ?, ?)", (CHAT, stamp))
        await conn.execute(
            "INSERT INTO request_logs (external_user_id, service_provider_id, model_id, "
            "modality, created_at) VALUES ('u', 'studio', ?, 'chat', ?)", (CHAT, stamp))
        await conn.commit()

    db = Database(path)
    await db.init()
    row = await db.get_registry_model("studio", "yandexgpt/latest")
    assert (row.display_name, row.wire_id, row.prompt_price) == ("yandexgpt/latest", CHAT, 0.5)
    assert await db.get_granted_pairs("app") == {("studio", "yandexgpt/latest")}
    assert await db.model_ids_in_logs("studio") == {"yandexgpt/latest"}
    ids = {m.model_id for m in await db.list_registry_models(service_provider_id="studio")}
    assert ids == {"yandexgpt/latest", f"gpt://{FOLDER}/same", f"emb://{FOLDER}/same", "a/b"}

    # The next sync refreshes that row: no second one, and the price holds.
    adapter = _adapter(FakeStudio((CHAT,)))
    report = await RegistryService(db, {"studio": adapter}).sync_provider("studio")
    assert (report.added, report.updated) == (0, 1)
    row = await db.get_registry_model("studio", "yandexgpt/latest")
    assert (row.wire_id, row.prompt_price) == (CHAT, 0.5)
    await adapter.close()
    await db.close()


def test_both_spellings_are_answered_and_one_is_listed(client):
    core = get_core()
    server = FakeStudio()
    saved = core.provider_rows._transport
    core.provider_rows._transport = httpx.MockTransport(server)
    try:
        made = client.post("/api/v1/registry/providers", json={
            "id": "studio", "display_name": "studio",
            "base_url": "http://studio.test/v1", "perimeter": "internal",
        })
        assert made.status_code == 201, made.text
        client.post("/api/v1/projects", json={"id": "studio-app", "name": "studio-app"})
        client.put("/api/v1/projects/studio-app/models", json={"models": [
            {"service_provider_id": "studio", "model_id": "yandexgpt/latest"},
        ]})
        token = client.post(
            "/api/v1/projects/studio-app/tokens", json={"label": "t"}
        ).json()["token"]
        headers = {"Authorization": f"Bearer {token}"}
        listing = client.get("/v1/models", headers=headers)
        assert [m["id"] for m in listing.json()["data"]] == ["yandexgpt/latest"]
        assert FOLDER not in listing.text
        for name in ("yandexgpt/latest", CHAT, "studio/yandexgpt/latest", f"studio/{CHAT}"):
            answer = client.post("/v1/chat/completions", headers=headers, json={
                "model": name, "messages": [{"role": "user", "content": "?"}],
            })
            assert answer.status_code == 200, answer.text
            assert answer.json()["x_router"]["model_id"] == "yandexgpt/latest"
        assert server.sent == [CHAT] * 4

        added = client.post("/api/v1/registry/models", json={
            "service_provider_id": "studio", "model_id": f"gpt://{FOLDER}/other/rc",
            "tasks": ["text-to-text"], "description": "проба",
        })
        assert added.status_code == 200, added.text
        assert (added.json()["model_id"], added.json()["description"]) == ("other/rc", "проба")
    finally:
        client.delete("/api/v1/registry/providers/studio")
        core.provider_rows._transport = saved
        client.patch("/api/v1/projects/studio-app", json={"status": "closed"})
