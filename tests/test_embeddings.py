"""Embeddings: the task, the adapter's call and `POST /v1/embeddings` (SPEC 55)."""

from __future__ import annotations

import base64
import json
import struct

import httpx
import pytest

from router_mcp.adapters.openai_compat import OpenAICompatAdapter
from router_mcp.domain.errors import BadRequest, EmptyResponse
from router_mcp.domain.messages import RouterRequest
from router_mcp.domain.task import Task
from router_mcp.registry.models import RegistryModel
from router_mcp.registry.service import RegistryService
from router_mcp.runtime import get_core


class FakeServer:
    """Answers `/embeddings` with `[position, length]` for every input."""

    def __init__(self) -> None:
        self.bodies: list[dict] = []
        self.usage: dict | None = {"prompt_tokens": 7, "total_tokens": 7}
        self.shuffled = self.short = self.packed = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [
                {"id": "bge-m3:latest"}, {"id": "talker"}, {"id": "house-vectors"},
            ]})
        assert request.url.path == "/v1/embeddings"
        body = json.loads(request.content)
        self.bodies.append(body)
        given = body["input"]
        items = [given] if isinstance(given, str) or isinstance(given[0], int) else given
        data = [
            {"object": "embedding", "index": i, "embedding": [float(i), float(len(item)), 0.5]}
            for i, item in enumerate(items)
        ]
        if self.packed:
            for item in data:
                item["embedding"] = base64.b64encode(struct.pack("<3f", *item["embedding"])).decode()
        if self.shuffled:
            data.reverse()
        if self.short:
            data = data[:-1]
        answer: dict = {"object": "list", "data": data, "model": body["model"]}
        if self.usage is not None:
            answer["usage"] = self.usage
        return httpx.Response(200, json=answer)


# --- the door -----------------------------------------------------------------


@pytest.fixture(scope="module")
def door(client):
    core = get_core()
    server = FakeServer()
    saved = core.provider_rows._transport
    core.provider_rows._transport = httpx.MockTransport(server)
    try:
        made = client.post("/api/v1/registry/providers", json={
            "id": "emb-one", "display_name": "emb-one",
            "base_url": "http://emb.test/v1", "perimeter": "internal",
        })
        assert made.status_code == 201, made.text
        client.post("/api/v1/projects", json={"id": "emb-app", "name": "emb-app"})
        client.put("/api/v1/projects/emb-app/models", json={"models": [
            {"service_provider_id": "emb-one", "model_id": "bge-m3:latest"},
            {"service_provider_id": "emb-one", "model_id": "talker"},
        ]})
        token = client.post("/api/v1/projects/emb-app/tokens", json={"label": "t"}).json()["token"]
        yield {"server": server, "headers": {"Authorization": f"Bearer {token}"}}
    finally:
        client.delete("/api/v1/registry/providers/emb-one")
        core.provider_rows._transport = saved
        client.patch("/api/v1/projects/emb-app", json={"status": "closed"})


@pytest.fixture(autouse=True)
def _fresh(request):
    if "door" in request.fixturenames:
        server = request.getfixturevalue("door")["server"]
        server.usage = {"prompt_tokens": 7, "total_tokens": 7}
        server.shuffled = server.short = server.packed = False


def _embed(client, door, **body):
    body.setdefault("model", "bge-m3:latest")
    body.setdefault("input", ["one", "three"])
    return client.post("/v1/embeddings", json=body, headers=door["headers"])


def test_a_batch_comes_back_in_order_and_is_a_row_of_the_project(client, door):
    door["server"].shuffled = True
    answer = _embed(client, door, user="indexer")
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["object"] == "list" and body["model"] == "bge-m3:latest"
    assert [(d["object"], d["index"], d["embedding"]) for d in body["data"]] == [
        ("embedding", 0, [0.0, 3.0, 0.5]), ("embedding", 1, [1.0, 5.0, 0.5]),
    ]
    assert body["usage"] == {"prompt_tokens": 7, "total_tokens": 7}
    row = client.get(f"/api/v1/logs/{body['x_router']['log_id']}").json()
    assert row["task"] == "text-to-embeddings" and row["tool"] == "v1/embeddings"
    assert row["project_id"] == "emb-app" and row["usage"]["prompt"] == 7
    # The row says what came back and holds none of it.
    assert json.loads(row["text"]) == {"vectors": 2, "dimensions": 3}
    assert row["request"]["inputs"] == ["one", "three"] and row["request"]["inputs_count"] == 2
    assert row["cost"]["value"] == 0


def test_the_models_list_names_it_and_the_project_card_keeps_the_two_apart(client, door):
    listed = client.get("/v1/models", headers=door["headers"]).json()["data"]
    assert {m["id"]: m["tasks"] for m in listed} == {
        "bge-m3:latest": ["text-to-embeddings"], "talker": ["text-to-text"],
    }
    card = client.get("/api/v1/projects/emb-app").json()
    assert card["openai_models"] == ["talker"]
    assert card["openai_embedding_models"] == ["bge-m3:latest"]


@pytest.mark.parametrize("packed_upstream", [False, True])
def test_base64_is_packed_here_whatever_the_server_sends(client, door, packed_upstream):
    door["server"].packed = packed_upstream
    data = _embed(client, door, input="four", encoding_format="base64").json()["data"]
    assert struct.unpack("<3f", base64.b64decode(data[0]["embedding"])) == (0.0, 4.0, 0.5)
    assert door["server"].bodies[-1]["encoding_format"] == "float"


@pytest.mark.parametrize("given, vectors", [
    ("text", 1), (["a"], 1), ([1, 2, 3], 1), ([[1, 2], [3]], 2),
])
def test_every_shape_of_input_is_forwarded_as_sent(client, door, given, vectors):
    answer = _embed(client, door, input=given, dimensions=3)
    assert len(answer.json()["data"]) == vectors, answer.text
    assert door["server"].bodies[-1]["input"] == given
    assert door["server"].bodies[-1]["dimensions"] == 3


@pytest.mark.parametrize("body, param", [
    ({"input": None}, "input"), ({"input": ""}, "input"), ({"input": []}, "input"),
    ({"input": ["a", 1]}, "input"), ({"input": [[]]}, "input"), ({"input": [True]}, "input"),
    ({"input": ["a"] * 2049}, "input"), ({"model": ""}, "model"),
    ({"encoding_format": "hex"}, "encoding_format"), ({"user": 5}, "user"),
    ({"fallback": "same"}, "fallback"),
])
def test_a_malformed_request_names_the_field_and_reaches_nobody(client, door, body, param):
    before = len(door["server"].bodies)
    answer = _embed(client, door, **body)
    assert answer.status_code == 400 and answer.json()["error"]["param"] == param, answer.text
    assert len(door["server"].bodies) == before


def test_chat_and_embedding_models_do_not_stand_in_for_each_other(client, door):
    assert _embed(client, door, model="talker").status_code == 400
    chat = client.post("/v1/chat/completions", headers=door["headers"], json={
        "model": "bge-m3:latest", "messages": [{"role": "user", "content": "hi"}],
    })
    assert chat.status_code == 400
    assert _embed(client, door, model="house-vectors").status_code == 403


def test_a_missing_vector_is_an_error_and_not_a_shifted_index(client, door):
    door["server"].short = True
    answer = _embed(client, door)
    assert answer.status_code >= 500 and answer.json()["error"]["code"] == "empty_response"


def test_a_server_that_does_not_meter_is_booked_by_length(client, door):
    door["server"].usage = None
    body = _embed(client, door, input=["abcdef", "abc"]).json()
    assert body["usage"] == {"prompt_tokens": 3, "total_tokens": 3}


def test_a_big_batch_leaves_a_small_row(client, door):
    log_id = _embed(client, door, input=["слово " * 200] * 300).json()["x_router"]["log_id"]
    row = client.get(f"/api/v1/logs/{log_id}").json()
    assert row["request"]["inputs_count"] == 300
    assert len(json.dumps(row["request"]["inputs"], ensure_ascii=False)) < 15_000


def test_a_run_from_the_console_shows_the_size_and_needs_a_model(client, door):
    made = client.post("/api/v1/plan", json={"task": "text-to-embeddings", "text": "x"}).json()
    assert "by name" in made["blocked"]
    made = client.post("/api/v1/plan", json={
        "task": "text-to-embeddings", "text": "x", "provider": "emb-one",
        "model_id": "bge-m3:latest",
    }).json()
    assert made["blocked"] is None and "ответ" not in (made["estimate"]["assumption"] or "")


def test_tasks_set_by_hand_survive_a_sync_and_can_be_given_back(client, door):
    url = "/api/v1/registry/models/emb-one/house-vectors"
    refresh = "/api/v1/registry/refresh?provider=emb-one"
    assert client.patch(url, json={"tasks": ["text-to-speech"]}).status_code == 400
    assert client.patch(url, json={"tasks": ["nonsense"]}).status_code == 400
    row = client.patch(url, json={"tasks": ["text-to-embeddings"]}).json()
    assert row["tasks"] == ["text-to-embeddings"] and row["tasks_by_hand"] is True

    def tasks() -> list[str]:
        models = client.get("/api/v1/registry/models?provider=emb-one").json()["items"]
        return next(m["tasks"] for m in models if m["model_id"] == "house-vectors")

    assert client.post(refresh).status_code == 200
    assert tasks() == ["text-to-embeddings"]
    assert client.patch(url, json={"tasks": []}).json()["tasks_by_hand"] is False
    client.post(refresh)
    assert tasks() == ["text-to-text"]


# --- which model is one -------------------------------------------------------


@pytest.mark.parametrize("model_id", [
    "bge-m3:latest", "text-embedding-3-small", "nomic-embed-text", "all-minilm-l6-v2",
    "multilingual-e5-large", "voyage-multimodal-3.5", "gte-base", "qwen3-embedding-8b", "Qwen/Qwen3-Embedding-0.6B",
    "embed-5-pro", "deepvk/USER-bge-m3",
])
def test_an_embeddings_model_is_known_by_its_id(model_id):
    assert OpenAICompatAdapter._tasks_of({"id": model_id}) == (Task.TEXT_TO_EMBEDDINGS,)


@pytest.mark.parametrize("model_id", [
    "bge-reranker-v2-m3", "qwen3.5:9b-q4_K_M", "gemma4:e4b", "phi-e50", "gpt-4.1-mini", "embers-7b",
])
def test_other_ids_are_not_taken_for_one(model_id):
    assert OpenAICompatAdapter._tasks_of({"id": model_id}) == (Task.TEXT_TO_TEXT,)


def test_a_catalog_that_names_its_outputs_is_believed_over_the_id():
    says = {"architecture": {"input_modalities": ["text"], "output_modalities": ["embeddings"]}}
    assert OpenAICompatAdapter._tasks_of({"id": "plain", **says}) == (Task.TEXT_TO_EMBEDDINGS,)
    says = {"architecture": {"input_modalities": ["text"], "output_modalities": ["text"]}}
    assert OpenAICompatAdapter._tasks_of({"id": "embed-chat", **says}) == (Task.TEXT_TO_TEXT,)


def test_a_sync_moves_an_old_chat_row_to_embeddings():
    def row(task):
        return RegistryModel("p", "v", "bge-m3", "bge-m3", tasks=(task,))

    merged = RegistryService._merge(row(Task.TEXT_TO_TEXT), row(Task.TEXT_TO_EMBEDDINGS), "now")
    assert merged.tasks == (Task.TEXT_TO_EMBEDDINGS,)


# --- the adapter --------------------------------------------------------------


async def test_a_gateway_is_asked_for_its_debit_and_an_owner_goes_first():
    seen: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={
            "data": [{"index": 0, "embedding": [1, 2]}],
            "usage": {"prompt_tokens": 4, "total_tokens": 4, "bothub": {"caps": 12.5}},
        })

    adapter = OpenAICompatAdapter(
        "gate", "http://gate.test/v1", api_key="k", caps_price=216.0, priority=10,
        transport=httpx.MockTransport(answer),
    )
    model = RegistryModel("gate", "v", "bge-m3", "bge-m3", tasks=(Task.TEXT_TO_EMBEDDINGS,))
    response = await adapter.generate(
        RouterRequest(Task.TEXT_TO_EMBEDDINGS, "u", model_id="bge-m3", text="hi"), model
    )
    assert seen[0]["bothub"] == {"include_usage": True} and seen[0]["priority"] == 10
    assert response.raw_meta["provider_charged_units"] == 12.5
    assert response.embeddings == [[1, 2]]


async def test_a_vector_of_something_else_is_refused_and_still_billed():
    adapter = OpenAICompatAdapter(
        "gate", "http://gate.test/v1", api_key="k",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={
            "data": [{"index": 0, "embedding": [None, 1]}], "usage": {"prompt_tokens": 4},
        })),
    )
    model = RegistryModel("gate", "v", "bge-m3", "bge-m3", tasks=(Task.TEXT_TO_EMBEDDINGS,))
    with pytest.raises(EmptyResponse) as caught:
        await adapter.generate(RouterRequest(Task.TEXT_TO_EMBEDDINGS, "u", text="hi"), model)
    assert caught.value.spent.usage.prompt_tokens == 4


def test_no_entry_point_may_ask_for_a_substitute():
    from router_mcp.domain.messages import FallbackPolicy
    from router_mcp.routing.router import ModelRouter

    request = RouterRequest(Task.TEXT_TO_EMBEDDINGS, "u", model_id="m", text="x")
    ModelRouter._one_embedder(request, FallbackPolicy())
    with pytest.raises(BadRequest):
        ModelRouter._one_embedder(request, FallbackPolicy("cheaper"))
