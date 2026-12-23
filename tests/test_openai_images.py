"""Pictures on `/v1`: `POST /v1/images/generations` and `/edits` (SPEC 56)."""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from router_mcp.adapters.openai_compat import OpenAICompatAdapter
from router_mcp.domain.pictures import picture_mime
from router_mcp.domain.task import Task
from router_mcp.runtime import get_core

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)
JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 20
USAGE = {"input_tokens": 9, "output_tokens": 200, "total_tokens": 209,
         "input_tokens_details": {"text_tokens": 9, "image_tokens": 0}}


class FakeServer:
    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.picture: dict = {"b64_json": base64.b64encode(PNG).decode()}
        self.usage: dict | None = USAGE

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [
                {"id": "talker"},
                {"id": "painter", "architecture": {
                    "input_modalities": ["text", "image"], "output_modalities": ["image"]}},
            ]})
        self.calls.append(request)
        count = 1
        if request.url.path == "/v1/images/generations":
            count = json.loads(request.content).get("n", 1)
        answer: dict = {"created": 1, "data": [self.picture] * count}
        if self.usage:
            answer["usage"] = self.usage
        return httpx.Response(200, json=answer)


@pytest.fixture(scope="module")
def shared(client):
    core = get_core()
    server = FakeServer()
    saved = core.provider_rows._transport
    core.provider_rows._transport = httpx.MockTransport(server)
    try:
        made = client.post("/api/v1/registry/providers", json={
            "id": "img-one", "display_name": "img-one",
            "base_url": "http://img.test/v1", "perimeter": "internal",
        })
        assert made.status_code == 201, made.text
        client.post("/api/v1/projects", json={"id": "img-app", "name": "img-app"})
        client.put("/api/v1/projects/img-app/models", json={"models": [
            {"service_provider_id": "img-one", "model_id": "painter"},
            {"service_provider_id": "img-one", "model_id": "talker"},
        ]})
        token = client.post("/api/v1/projects/img-app/tokens", json={"label": "t"}).json()["token"]
        yield server, {"Authorization": f"Bearer {token}"}
    finally:
        client.delete("/api/v1/registry/providers/img-one")
        core.provider_rows._transport = saved
        client.patch("/api/v1/projects/img-app", json={"status": "closed"})


@pytest.fixture
def server(shared):
    server = shared[0]
    server.calls.clear()
    server.picture = {"b64_json": base64.b64encode(PNG).decode()}
    server.usage = USAGE
    return server


@pytest.fixture
def draw(client, shared, server):
    def call(**body):
        body = {"model": "painter", "prompt": "a cat", **body}
        return client.post("/v1/images/generations", json=body, headers=shared[1])
    return call


@pytest.fixture
def edit(client, shared, server):
    def call(files=(("image", ("a.bin", PNG, "application/octet-stream")),), **fields):
        fields = {"model": "painter", "prompt": "at night", **fields}
        return client.post("/v1/images/edits", data=fields, files=list(files), headers=shared[1])
    return call


@pytest.fixture
def links(monkeypatch):
    settings = get_core().settings
    monkeypatch.setattr(settings, "public_blob_base_url", "https://router.test")
    monkeypatch.setattr(settings, "public_blob_signing_key", "k" * 32)


@pytest.fixture
def no_links(monkeypatch):
    monkeypatch.setattr(get_core().settings, "public_blob_signing_key", None)


def _param(answer) -> str:
    assert answer.status_code == 400, answer.text
    return answer.json()["error"]["param"]


def test_a_picture_comes_back_inline_and_is_a_row_of_the_project(client, server, draw):
    answer = draw(size="1024x1024", background="transparent", user="painter-7", madeup=1)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert base64.b64decode(body["data"][0]["b64_json"]) == PNG and len(body["data"]) == 1
    assert body["usage"] == USAGE and isinstance(body["created"], int)
    assert body["x_router"]["ignored_params"] == ["madeup"]
    assert json.loads(server.calls[-1].content) == {
        "model": "painter", "prompt": "a cat", "size": "1024x1024", "background": "transparent",
    }
    row = client.get(f"/api/v1/logs/{body['x_router']['log_id']}").json()
    assert row["task"] == "text-to-image" and row["tool"] == "v1/images/generations"
    assert row["project_id"] == "img-app"
    found = client.get("/api/v1/logs", params={"user": "painter-7"}).json()["items"]
    assert [r["id"] for r in found] == [body["x_router"]["log_id"]]


def test_the_response_format_is_the_routers_and_a_link_opens(client, server, draw, links):
    answer = draw(response_format="url")
    item = answer.json()["data"][0]
    assert set(item) == {"url"} and item["url"].startswith("https://router.test/public/blobs/")
    assert "response_format" not in json.loads(server.calls[-1].content)
    opened = client.get(item["url"].removeprefix("https://router.test"))
    assert opened.status_code == 200 and opened.content == PNG


def test_a_link_nobody_can_give_is_refused_before_the_run(server, draw, no_links):
    assert _param(draw(response_format="url")) == "response_format"
    assert server.calls == []


def test_a_picture_left_on_the_providers_host_is_returned_as_its_link(server, draw):
    server.picture = {"url": "https://cdn.test/x.png"}
    assert draw().json()["data"] == [{"url": "https://cdn.test/x.png"}]


def test_no_usage_from_the_provider_is_no_usage_in_the_answer(server, draw):
    server.usage = None
    assert "usage" not in draw().json()


def test_n_is_served_or_refused_never_quietly_cut(server, draw, monkeypatch):
    assert len(draw(n=3).json()["data"]) == 3
    server.calls.clear()
    # An adapter that draws one picture at a time, as the Codex one does.
    monkeypatch.setitem(OpenAICompatAdapter.SUPPORTED_PARAMS, Task.TEXT_TO_IMAGE, ("size",))
    assert draw(n=1).status_code == 200
    refused = draw(n=2)
    assert refused.status_code == 400, refused.text
    assert refused.json()["error"]["code"] == "unsupported_parameter"
    assert len(server.calls) == 1


@pytest.mark.parametrize("body, param", [
    ({"model": None}, "model"), ({"prompt": " "}, "prompt"), ({"prompt": 5}, "prompt"),
    ({"n": 0}, "n"), ({"n": 11}, "n"), ({"n": True}, "n"), ({"stream": True}, "stream"),
    ({"response_format": "png"}, "response_format"), ({"user": 1}, "user"),
])
def test_a_malformed_request_names_its_field_and_costs_nothing(server, draw, body, param):
    assert _param(draw(**body)) == param
    assert server.calls == []


def test_a_model_that_does_not_draw_is_refused(server, draw):
    assert draw(model="talker").status_code == 400
    assert server.calls == []


def test_an_edit_carries_its_picture_and_mask(client, server, edit):
    answer = edit(files=[("image", ("a.bin", PNG, "application/octet-stream")),
                         ("mask", ("m.png", PNG, "image/png"))], n="1", size="512x512")
    assert answer.status_code == 200, answer.text
    sent = server.calls[-1]
    assert sent.url.path == "/v1/images/edits"
    assert b'name="image"; filename="image0.png"' in sent.content
    assert b'name="mask"' in sent.content and b"512x512" in sent.content
    row = client.get(f"/api/v1/logs/{answer.json()['x_router']['log_id']}").json()
    assert row["task"] == "image-to-image" and row["tool"] == "v1/images/edits"
    assert [a["role"] for a in row["request"]["attachments"]] == [None, "mask"]


def test_several_pictures_are_an_array_on_both_sides(server, edit):
    answer = edit(files=[("image[]", ("a.png", PNG, "image/png")),
                         ("image[]", ("b.jpg", JPEG, "image/jpeg"))])
    assert answer.status_code == 200, answer.text
    assert server.calls[-1].content.count(b'name="image[]"') == 2
    assert b'filename="image1.jpg"' in server.calls[-1].content


def test_an_edit_reads_the_form_strictly(client, shared, server, edit):
    assert _param(edit(files=[("image", ("a.png", b"<svg/>", "image/png"))])) == "image"
    assert _param(edit(files=[("mask", ("a.png", PNG, "image/png"))])) == "image"
    assert _param(edit(fallback="{broken")) == "fallback"
    assert _param(edit(n="many")) == "n"
    as_json = client.post("/v1/images/edits", json={"model": "painter"}, headers=shared[1])
    assert _param(as_json) == "image"
    assert server.calls == []


def test_the_model_list_and_the_project_card_name_the_painters(client, shared):
    listed = client.get("/v1/models", headers=shared[1]).json()["data"]
    tasks = {m["id"]: m["tasks"] for m in listed}
    assert set(tasks["painter"]) == {"text-to-image", "image-to-image"}
    card = client.get("/api/v1/projects/img-app").json()
    assert "painter" in card["openai_image_models"] and "talker" not in card["openai_image_models"]
    assert card["openai_models"] == ["talker"]


def test_without_a_token_nothing_is_drawn(client, server):
    answer = client.post("/v1/images/generations", json={"model": "painter", "prompt": "x"},
                         headers={"Authorization": "Bearer nope"})
    assert answer.status_code == 401 and server.calls == []


def test_the_bytes_say_what_a_picture_is():
    assert picture_mime(PNG) == "image/png" and picture_mime(JPEG) == "image/jpeg"
    assert picture_mime(b"RIFF0000WEBPVP8 ") == "image/webp"
    assert picture_mime(b"GIF89a..") == "image/gif"
    assert picture_mime(b"") is None and picture_mime(b"<svg/>") is None
