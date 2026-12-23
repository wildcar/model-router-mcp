"""The OpenAI-shaped door, `/v1` (ADR-0013).

Driven through the real app against a fake OpenAI-speaking server, because the
promise is about bytes on both sides: what a client of `api.openai.com` sends
must be understood, what the server behind the router is sent must be what the
client meant, and what comes back must parse as OpenAI's own objects.

The adapter's stream handling has unit tests of its own at the end: an
interrupted stream is not something a whole app makes easy to stage.
"""

from __future__ import annotations

import asyncio
import base64
import json

import httpx
import pytest

from router_mcp.adapters.openai_compat import OpenAICompatAdapter, _StreamedChat
from router_mcp.domain import stream
from router_mcp.domain.errors import StreamInterrupted, UnsupportedParameter
from router_mcp.domain.messages import RouterRequest, plain_text_messages
from router_mcp.domain.task import Task
from router_mcp.registry.models import RegistryModel
from router_mcp.routing.router import FALLBACK_TRIGGERS, ModelRouter
from router_mcp.web.openai_api import listed
from router_mcp.runtime import get_core
from tests.test_projects import ScriptedAdapter, _model

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)
USAGE = {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}
TOOL_CALL = {
    "id": "call_1", "type": "function",
    "function": {"name": "get_weather", "arguments": '{"city": "Almaty"}'},
}
TOOLS = [{"type": "function", "function": {"name": "get_weather", "parameters": {}}}]


def _sse(chunks: list[dict], done: bool = True) -> bytes:
    lines = [b"data: " + json.dumps(chunk).encode() + b"\n\n" for chunk in chunks]
    return b"".join(lines) + (b"data: [DONE]\n\n" if done else b"")


def _delta(delta: dict, finish: str | None = None, **extra) -> dict:
    return {
        "id": "up-1", "object": "chat.completion.chunk", "model": "upstream-name",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}], **extra,
    }


class FakeOpenAI:
    """An OpenAI-speaking server in a transport. Says which host answered."""

    def __init__(self) -> None:
        self.bodies: list[dict] = []
        self.tool_answer = False      # answer with a function call
        self.stream_usage = True      # close a stream with a usage chunk
        self.ignore_stream = False    # answer whole to a `stream: true` request
        self.gone: set[str] = set()   # model ids that answer 404
        self.cut_stream = False       # drop the connection after the first text
        self.pause: asyncio.Event | None = None  # hold a stream after its first text

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [
                {"id": "oa-chat"}, {"id": "oa-solo"},
                # A catalog that says the model takes pictures.
                {"id": "oa-eyes", "architecture": {
                    "input_modalities": ["text", "image"], "output_modalities": ["text"]}},
            ]})
        body = json.loads(request.content)
        body["_host"] = request.url.host
        self.bodies.append(body)
        said = f"pong from {request.url.host}"
        if body["model"] in self.gone:
            return httpx.Response(404, json={"error": {"message": "model not found"}})
        if body.get("stream") and (self.cut_stream or self.pause is not None):
            return httpx.Response(
                200, content=self._slowly(), headers={"content-type": "text/event-stream"}
            )
        if body.get("stream") and not self.ignore_stream:
            chunks = [_delta({"role": "assistant", "content": ""})]
            if self.tool_answer:
                call = {"index": 0, **TOOL_CALL}
                head = {**call, "function": {"name": "get_weather", "arguments": '{"city":'}}
                tail = {"index": 0, "function": {"arguments": ' "Almaty"}'}}
                chunks += [_delta({"tool_calls": [head]}), _delta({"tool_calls": [tail]}),
                           _delta({}, "tool_calls")]
            else:
                chunks += [_delta({"content": "pong "}), _delta({"content": f"from {request.url.host}"}),
                           _delta({}, "stop")]
            if self.stream_usage:
                chunks.append({"id": "up-1", "choices": [], "usage": USAGE})
            return httpx.Response(
                200, content=_sse(chunks), headers={"content-type": "text/event-stream"}
            )
        message: dict = {"role": "assistant", "content": said}
        if self.tool_answer:
            message = {"role": "assistant", "content": None, "tool_calls": [TOOL_CALL]}
        return httpx.Response(200, json={
            "id": "up-1",
            "choices": [{"index": 0, "message": message,
                         "finish_reason": "tool_calls" if self.tool_answer else "stop"}],
            "usage": USAGE,
        })

    async def _slowly(self):
        yield _sse([_delta({"role": "assistant", "content": "half "})], done=False)
        if self.cut_stream:
            raise httpx.ReadError("connection reset")
        await self.pause.wait()
        yield _sse([_delta({"content": "and the rest"}), _delta({}, "stop"),
                    {"id": "up-1", "choices": [], "usage": USAGE}])

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def _call(client, fn, *args, **kwargs):
    return client.portal.call(lambda: fn(*args, **kwargs))


@pytest.fixture(scope="module")
def door(client):
    """Two connections serving one model id, a third provider that is not
    OpenAI-shaped, and a project holding rows on all three."""
    core = get_core()
    server = FakeOpenAI()
    saved = core.provider_rows._transport
    core.provider_rows._transport = server.transport
    try:
        yield from _staged(client, core, server)
    finally:
        core.provider_rows._transport = saved
        core.adapters.pop("oa-plain", None)
        for provider_id in ("oa-one", "oa-two"):
            client.delete(f"/api/v1/registry/providers/{provider_id}")

        async def _cleanup():
            conn = await core.db._get_conn()
            async with core.db._write_lock:
                await conn.execute("DELETE FROM registry_models WHERE service_provider_id = 'oa-plain'")
                await conn.execute("DELETE FROM service_providers WHERE id = 'oa-plain'")
                await conn.execute("UPDATE projects SET status = 'closed' WHERE id = 'oa-app'")
                await conn.commit()

        client.portal.call(_cleanup)


def _staged(client, core, server):
    for provider_id, host in (("oa-one", "one.test"), ("oa-two", "two.test")):
        made = client.post("/api/v1/registry/providers", json={
            "id": provider_id, "display_name": provider_id,
            "base_url": f"http://{host}/v1", "perimeter": "internal",
        })
        assert made.status_code == 201, made.text

    plain = ScriptedAdapter("oa-plain")
    # Declared, like every real adapter: an undeclared one is never said to ignore anything.
    plain.SUPPORTED_PARAMS = {Task.TEXT_TO_TEXT: ("temperature", "max_tokens")}
    core.adapters["oa-plain"] = plain
    _call(client, core.db.upsert_service_provider, "oa-plain", "Plain", "oa-plain", None, True)
    _call(client, core.db.upsert_registry_model, _model("oa-plain-m", 1e-7, "oa-plain"))
    _call(client, core.db.upsert_registry_model, _model("oa-hidden", 1e-7, "oa-plain"))

    assert client.post("/api/v1/projects", json={"id": "oa-app", "name": "oa-app"}).status_code == 201
    client.put("/api/v1/projects/oa-app/models", json={"models": [
        {"service_provider_id": "oa-one", "model_id": "oa-chat"},
        {"service_provider_id": "oa-two", "model_id": "oa-chat"},
        {"service_provider_id": "oa-one", "model_id": "oa-solo"},
        {"service_provider_id": "oa-one", "model_id": "oa-eyes"},
        {"service_provider_id": "oa-plain", "model_id": "oa-plain-m"},
    ]})
    token = client.post("/api/v1/projects/oa-app/tokens", json={"label": "t"}).json()["token"]
    yield {"server": server, "plain": plain, "headers": {"Authorization": f"Bearer {token}"}}


@pytest.fixture(autouse=True)
def _fresh_server(request):
    if "door" in request.fixturenames:
        server = request.getfixturevalue("door")["server"]
        server.tool_answer, server.stream_usage, server.ignore_stream = False, True, False
        server.gone, server.cut_stream, server.pause = set(), False, None


def _chat(client, door, **body):
    body.setdefault("model", "oa-solo")
    body.setdefault("messages", [{"role": "user", "content": "ping"}])
    return client.post("/v1/chat/completions", json=body, headers=door["headers"])


def _events(response) -> list:
    """The `data:` lines of a stream, parsed; the closing `[DONE]` as a string."""
    out = []
    for line in response.text.splitlines():
        if line.startswith("data: "):
            raw = line[6:]
            out.append(raw if raw == "[DONE]" else json.loads(raw))
    return out


def _row(client, log_id: int) -> dict:
    return client.get(f"/api/v1/logs/{log_id}").json()


# --- who may come in ----------------------------------------------------------


def test_the_door_takes_a_project_token_and_answers_in_openais_error_shape(client, door):
    # The shared app has no console login, so `/api` is open to it. `/v1` is not.
    refused = client.get("/v1/models")
    assert refused.status_code == 401
    assert refused.headers["www-authenticate"].startswith("Bearer")
    assert refused.headers["x-should-retry"] == "false"
    error = refused.json()["error"]
    assert error["type"] == "authentication_error" and error["code"] == "unauthenticated"
    assert error["message"] and error["param"] is None

    wrong = client.post(
        "/v1/chat/completions", json={"model": "oa-solo", "messages": []},
        headers={"Authorization": "Bearer mrp_nope"},
    )
    assert wrong.status_code == 401 and wrong.json()["error"]["type"] == "authentication_error"


def test_the_rest_of_openais_api_is_a_404_in_the_same_shape(client, door):
    missing = client.post("/v1/audio/speech", json={"model": "x", "input": "y"}, headers=door["headers"])
    assert missing.status_code == 404
    error = missing.json()["error"]
    assert error["type"] == "not_found_error" and "/v1/audio/speech" in error["message"]


# --- models -------------------------------------------------------------------


def test_models_are_the_grant_and_a_shared_id_is_listed_per_connection(client, door):
    listing = client.get("/v1/models", headers=door["headers"]).json()
    assert listing["object"] == "list"
    by_name = {m["id"]: m for m in listing["data"]}
    # `oa-chat` is served by two connections, so each gets a name of its own;
    # `oa-hidden` is in the registry and not in the grant.
    assert set(by_name) == {
        "oa-one/oa-chat", "oa-two/oa-chat", "oa-solo", "oa-eyes", "oa-plain-m",
    }
    solo = by_name["oa-solo"]
    assert solo["object"] == "model" and isinstance(solo["created"], int)
    assert (solo["provider"], solo["model_id"]) == ("oa-one", "oa-solo")

    one = client.get("/v1/models/oa-two/oa-chat", headers=door["headers"])
    assert one.status_code == 200 and one.json()["provider"] == "oa-two"
    hidden = client.get("/v1/models/oa-hidden", headers=door["headers"])
    assert hidden.status_code == 404 and hidden.json()["error"]["type"] == "not_found_error"


# --- a completion -------------------------------------------------------------


def test_a_completion_is_openais_object_and_a_row_of_the_project(client, door):
    answer = _chat(client, door, user="end-user-7", temperature=0.2)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["object"] == "chat.completion" and body["model"] == "oa-solo"
    choice = body["choices"][0]
    assert choice["index"] == 0 and choice["finish_reason"] == "stop"
    assert choice["message"] == {"role": "assistant", "content": "pong from one.test"}
    assert body["usage"] == USAGE

    mine = body["x_router"]
    assert (mine["provider"], mine["model_id"]) == ("oa-one", "oa-solo")
    assert mine["fallback"] is None and mine["ignored_params"] == []
    # The id is the journal row, in the body and where OpenAI's clients look.
    assert body["id"] == f"chatcmpl-mr{mine['log_id']}"
    assert answer.headers["x-request-id"] == f"mr-{mine['log_id']}"

    row = _row(client, mine["log_id"])
    assert row["project_id"] == "oa-app" and row["tool"] == "v1/chat/completions"
    assert row["usage"]["total"] == 15
    # OpenAI's `user` is the router's end-user key.
    listed = client.get("/api/v1/logs", params={"project": "oa-app"}).json()["items"]
    assert next(r for r in listed if r["id"] == mine["log_id"])["external_user_id"] == "end-user-7"

    sent = door["server"].bodies[-1]
    assert sent["model"] == "oa-solo" and sent["temperature"] == 0.2
    assert "user" not in sent and "stream" not in sent


def test_provider_slash_model_picks_the_connection(client, door):
    for name, host in (("oa-one/oa-chat", "one.test"), ("oa-two/oa-chat", "two.test")):
        body = _chat(client, door, model=name).json()
        assert body["choices"][0]["message"]["content"] == f"pong from {host}"
        assert body["model"] == name
        assert door["server"].bodies[-1]["model"] == "oa-chat"  # the server's own id
    # The bare id still answers: the router picks one of the two.
    assert _chat(client, door, model="oa-chat").status_code == 200


def test_a_model_outside_the_grant_is_a_permission_error(client, door):
    before = len(door["server"].bodies)
    refused = _chat(client, door, model="oa-hidden")
    assert refused.status_code == 403
    error = refused.json()["error"]
    assert error["type"] == "permission_error" and error["code"] == "model_not_allowed"
    assert error["log_id"] and refused.headers["x-should-retry"] == "false"
    assert len(door["server"].bodies) == before


def test_a_malformed_request_names_the_parameter(client, door):
    for body, param in (
        ({"messages": [{"role": "user", "content": "hi"}]}, "model"),
        ({"model": "oa-solo"}, "messages"),
        ({"model": "oa-solo", "messages": [{"role": "user", "content": "hi"}], "n": 2}, "n"),
    ):
        refused = client.post("/v1/chat/completions", json=body, headers=door["headers"])
        assert refused.status_code == 400, body
        error = refused.json()["error"]
        assert error["type"] == "invalid_request_error" and error["param"] == param
    garbage = client.post(
        "/v1/chat/completions", content=b"{not json",
        headers={**door["headers"], "content-type": "application/json"},
    )
    assert garbage.status_code == 400


# --- the rest of the chat schema ----------------------------------------------


def test_openais_parameters_reach_the_server_as_sent(client, door):
    shape = {"type": "json_object"}
    _chat(
        client, door, tools=TOOLS, tool_choice="auto", response_format=shape,
        stop=["\n\n"], seed=7, presence_penalty=0.5, max_completion_tokens=64,
        made_up_knob=1,
    )
    sent = door["server"].bodies[-1]
    assert sent["tools"] == TOOLS and sent["tool_choice"] == "auto"
    assert sent["response_format"] == shape and sent["stop"] == ["\n\n"]
    assert (sent["seed"], sent["presence_penalty"], sent["max_completion_tokens"]) == (7, 0.5, 64)
    assert "made_up_knob" not in sent


def test_a_function_call_is_an_answer(client, door):
    door["server"].tool_answer = True
    history = [
        {"role": "user", "content": "weather?"},
        {"role": "assistant", "content": None, "tool_calls": [TOOL_CALL]},
        {"role": "tool", "tool_call_id": "call_1", "content": "+3"},
        {"role": "user", "content": "and tomorrow?"},
    ]
    answer = _chat(client, door, tools=TOOLS, messages=history)
    assert answer.status_code == 200, answer.text
    choice = answer.json()["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["content"] is None
    assert choice["message"]["tool_calls"] == [TOOL_CALL]
    # A conversation with tool turns in it goes through untouched.
    assert door["server"].bodies[-1]["messages"] == history
    # The journal does not read as an empty answer.
    row = _row(client, answer.json()["x_router"]["log_id"])
    assert "get_weather" in row["text"]


def test_tools_on_a_model_that_would_drop_them_are_refused_before_the_call(client, door):
    before = len(door["plain"].calls)
    refused = _chat(client, door, model="oa-plain-m", tools=TOOLS)
    assert refused.status_code == 400
    error = refused.json()["error"]
    assert error["code"] == "unsupported_parameter" and "tools" in error["message"]
    assert len(door["plain"].calls) == before

    # Without them the same model answers, and what it ignored is named.
    fine = _chat(client, door, model="oa-plain-m", seed=3)
    assert fine.status_code == 200
    assert fine.json()["choices"][0]["message"]["content"] == "answered by oa-plain/oa-plain-m"
    assert fine.json()["x_router"]["ignored_params"] == ["seed"]


def test_a_model_that_reads_plain_text_gets_plain_text_or_a_refusal(client, door):
    # Several client libraries send plain text as a list of parts. An adapter
    # written for strings would skip such a turn without a word.
    parts = [{"type": "text", "text": "first"}, {"type": "text", "text": "second"}]
    answer = _chat(client, door, model="oa-plain-m", messages=[
        {"role": "developer", "content": [{"type": "text", "text": "be brief"}]},
        {"role": "user", "content": parts},
    ])
    assert answer.status_code == 200, answer.text
    assert door["plain"].seen[-1].messages == [
        {"role": "system", "content": "be brief"},
        {"role": "user", "content": "first\nsecond"},
    ]
    # The same list reaches an OpenAI-shaped server as it was written.
    _chat(client, door, messages=[{"role": "user", "content": parts}])
    assert door["server"].bodies[-1]["messages"][0]["content"] == parts

    # A tool turn has no plain-text form, so that model is not handed it.
    before = len(door["plain"].calls)
    history = [
        {"role": "user", "content": "weather?"},
        {"role": "assistant", "content": None, "tool_calls": [TOOL_CALL]},
        {"role": "tool", "tool_call_id": "call_1", "content": "+3"},
    ]
    refused = _chat(client, door, model="oa-plain-m", messages=history)
    assert refused.status_code == 400
    error = refused.json()["error"]
    assert error["code"] == "unsupported_parameter" and error["param"] == "messages"
    assert len(door["plain"].calls) == before
    assert plain_text_messages(history) is None


def test_a_name_that_looks_like_another_rows_pair_does_not_hide_it():
    def row(provider: str, model_id: str) -> RegistryModel:
        return RegistryModel(
            service_provider_id=provider, model_provider=provider, model_id=model_id,
            display_name=model_id, tasks=(Task.TEXT_TO_TEXT,),
        )

    names = listed([
        row("openai", "gpt-4.1-mini"), row("bothub", "gpt-4.1-mini"),
        row("openrouter", "openai/gpt-4.1-mini"), row("bothub", "solo"),
    ])
    pairs = {name: (m.service_provider_id, m.model_id) for name, m in names.items()}
    assert pairs == {
        "openai/gpt-4.1-mini": ("openai", "gpt-4.1-mini"),
        "bothub/gpt-4.1-mini": ("bothub", "gpt-4.1-mini"),
        "openrouter/openai/gpt-4.1-mini": ("openrouter", "openai/gpt-4.1-mini"),
        "solo": ("bothub", "solo"),
    }


def test_stream_must_be_a_boolean(client, door):
    refused = _chat(client, door, stream="false")
    assert refused.status_code == 400 and refused.json()["error"]["param"] == "stream"


def test_a_picture_in_the_messages_is_a_vision_request_and_stays_out_of_the_row(client, door):
    url = "data:image/png;base64," + base64.b64encode(PNG * 40).decode()
    content = [{"type": "text", "text": "what is this"},
               {"type": "image_url", "image_url": {"url": url}}]
    # A row that declares text only is not handed a picture: the caller's
    # mistake, said as one.
    blind = _chat(client, door, messages=[{"role": "user", "content": content}])
    assert blind.status_code == 400 and "image-to-text" in blind.json()["error"]["message"]
    assert blind.json()["error"]["param"] == "model"

    seen = _chat(client, door, model="oa-eyes", messages=[{"role": "user", "content": content}])
    assert seen.status_code == 200, seen.text
    assert door["server"].bodies[-1]["messages"][0]["content"][1]["image_url"]["url"] == url
    row = _row(client, seen.json()["x_router"]["log_id"])
    assert row["task"] == "image-to-text"
    stored = json.dumps(row["request"])
    assert "not stored" in stored and url[-200:] not in stored
    encoded = url.split(",", 1)[1]
    listed_rows = client.get("/api/v1/logs", params={"project": "oa-app"}).json()["items"]
    mine = next(r for r in listed_rows if r["id"] == row["log_id"])
    assert encoded[:80] not in json.dumps(mine) and encoded[:80] not in stored


# --- streams ------------------------------------------------------------------


def test_a_stream_is_relayed_chunk_by_chunk_under_the_routers_names(client, door):
    answer = _chat(client, door, stream=True)
    assert answer.status_code == 200, answer.text
    assert answer.headers["content-type"].startswith("text/event-stream")
    assert answer.headers["x-accel-buffering"] == "no"
    events = _events(answer)
    assert events[-1] == "[DONE]"
    chunks = events[:-1]
    assert all(c["object"] == "chat.completion.chunk" and c["model"] == "oa-solo" for c in chunks)
    assert len({c["id"] for c in chunks}) == 1 and chunks[0]["id"].startswith("chatcmpl-mr")
    assert "".join(c["choices"][0]["delta"].get("content") or "" for c in chunks) == "pong from one.test"
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"
    # Nobody asked for usage, so the provider's closing chunk stays here.
    assert all(c["choices"] and "usage" not in c for c in chunks)

    sent = door["server"].bodies[-1]
    assert sent["stream"] is True and sent["stream_options"] == {"include_usage": True}
    # The run is priced and logged from the stream's own count.
    row = _row(client, int(chunks[0]["id"].removeprefix("chatcmpl-mr")))
    assert row["status"] == "ok" and row["usage"]["total"] == 15
    assert row["text"] == "pong from one.test"


def test_usage_closes_the_stream_when_it_was_asked_for(client, door):
    events = _events(_chat(client, door, stream=True, stream_options={"include_usage": True}))
    assert events[-1] == "[DONE]"
    last = events[-2]
    assert last["choices"] == [] and last["usage"] == USAGE
    assert last["x_router"]["provider"] == "oa-one"
    assert all(c["usage"] is None for c in events[:-2])


def test_a_streamed_function_call_is_relayed_and_logged_whole(client, door):
    door["server"].tool_answer = True
    events = _events(_chat(client, door, stream=True, tools=TOOLS))
    chunks = events[:-1]
    pieces = [
        call for c in chunks for call in c["choices"][0]["delta"].get("tool_calls") or []
    ]
    assert "".join(p["function"]["arguments"] for p in pieces) == '{"city": "Almaty"}'
    assert chunks[-1]["choices"][0]["finish_reason"] == "tool_calls"
    row = _row(client, int(chunks[0]["id"].removeprefix("chatcmpl-mr")))
    assert json.loads(row["text"]) == [TOOL_CALL]


def test_a_model_that_cannot_stream_answers_in_one_piece(client, door):
    events = _events(_chat(client, door, model="oa-plain-m", stream=True))
    assert events[-1] == "[DONE]" and len(events) == 3
    first, last = events[0], events[1]
    assert first["choices"][0]["delta"] == {
        "role": "assistant", "content": "answered by oa-plain/oa-plain-m",
    }
    assert last["choices"][0] == {"index": 0, "delta": {}, "finish_reason": "stop"}


def test_a_server_that_ignores_stream_is_answered_the_same_way(client, door):
    door["server"].ignore_stream = True
    events = _events(_chat(client, door, stream=True))
    assert events[-1] == "[DONE]"
    assert events[0]["choices"][0]["delta"]["content"] == "pong from one.test"


def test_a_refusal_before_the_first_chunk_keeps_its_status(client, door):
    refused = _chat(client, door, model="oa-hidden", stream=True)
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "model_not_allowed"


def test_a_stream_without_usage_is_booked_by_an_estimate(client, door):
    door["server"].stream_usage = False
    events = _events(_chat(client, door, stream=True, stream_options={"include_usage": True}))
    usage = events[-2]["usage"]
    assert usage["prompt_tokens"] >= 1 and usage["completion_tokens"] >= 1
    assert events[-2]["x_router"]["cost_source"] == "estimated"
    row = _row(client, events[-2]["x_router"]["log_id"])
    assert row["usage"]["raw"]["estimated_by_router"] is True
    assert row["cost"]["source"] == "estimated"
    assert any("usage" in step.get("title", "") for step in row["steps"])


def test_a_substitute_writes_the_stream_under_its_own_name(client, door):
    door["server"].gone = {"oa-solo"}
    events = _events(_chat(
        client, door, stream=True, fallback={"policy": "same", "max_steps": 3},
        stream_options={"include_usage": True},
    ))
    assert events[-1] == "[DONE]"
    writer = events[-2]["x_router"]["model_id"]
    assert writer != "oa-solo" and events[-2]["x_router"]["fallback"]["requested"] == "oa-solo"
    assert {c["model"] for c in events[:-1]} == {writer}


def test_a_failure_after_the_first_chunk_is_an_error_event(client, door):
    door["server"].cut_stream = True
    answer = _chat(client, door, stream=True, fallback="same")
    assert answer.status_code == 200  # the status had gone out with the first chunk
    events = _events(answer)
    assert events[0]["choices"][0]["delta"]["content"] == "half "
    error = events[-1]["error"]
    assert error["code"] == "stream_interrupted" and "[DONE]" not in events
    # No second model began an answer in the middle of the first one's.
    assert len([e for e in events if "choices" in e]) == 1
    row = _row(client, error["log_id"])
    assert row["status"] == "error" and row["cost"]["source"] == "cost_unknown"


def test_a_reader_that_leaves_does_not_leave_the_run_unbooked(client, door):
    """The provider bills what it wrote whether or not anyone read it. A run
    cancelled on disconnect had no usage and no cost, so a client that hung
    up before the last line got its text past the project's limit."""
    body = json.dumps({"model": "oa-solo", "stream": True,
                       "messages": [{"role": "user", "content": "ping"}]}).encode()
    sent: list[dict] = []

    async def drive() -> None:
        door["server"].pause = asyncio.Event()
        got_first = asyncio.Event()
        delivered = False

        async def receive():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            await got_first.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)
            if message["type"] == "http.response.body" and message.get("body"):
                got_first.set()

        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": "POST", "path": "/v1/chat/completions",
            "raw_path": b"/v1/chat/completions", "query_string": b"", "root_path": "",
            "scheme": "http", "server": ("testserver", 80), "client": ("testclient", 5000),
            "headers": [(b"host", b"testserver"), (b"content-type", b"application/json"),
                        (b"authorization", door["headers"]["Authorization"].encode())],
        }
        await asyncio.wait_for(client.app(scope, receive, send), 10)
        # The reader is gone; only now does the provider finish its answer.
        door["server"].pause.set()
        for _ in range(100):
            await asyncio.sleep(0.02)
            from router_mcp.web.openai_api import _draining
            if not _draining:
                return
        raise AssertionError("the run did not finish after its reader left")

    client.portal.call(drive)
    start = next(m for m in sent if m["type"] == "http.response.start")
    row = _row(client, int(dict(start["headers"])[b"x-router-log-id"]))
    assert row["status"] == "ok" and row["usage"]["total"] == 15
    assert row["text"] == "half and the rest"


# --- the adapter's side of a stream --------------------------------------------


def _adapter(handler) -> OpenAICompatAdapter:
    return OpenAICompatAdapter(
        "srv", "http://srv.test/v1", transport=httpx.MockTransport(handler),
        retries=0, perimeter="internal",
    )


def _registry_row() -> RegistryModel:
    return RegistryModel(
        service_provider_id="srv", model_provider="srv", model_id="m", display_name="m",
        tasks=(Task.TEXT_TO_TEXT,), price_source_kind="manual",
    )


def _ask() -> RouterRequest:
    return RouterRequest(Task.TEXT_TO_TEXT, "u", messages=[{"role": "user", "content": "hi"}])


async def _streaming(adapter: OpenAICompatAdapter) -> tuple[list[dict], object]:
    relayed: list[dict] = []
    marker = stream.set_sink(relayed.append)
    try:
        try:
            return relayed, await adapter.generate(_ask(), _registry_row())
        except Exception as exc:  # the caller asserts on it
            return relayed, exc
    finally:
        stream.reset_sink(marker)
        await adapter.close()


async def test_a_stream_cut_after_the_first_chunk_is_not_something_to_retry():
    async def cut():
        yield _sse([_delta({"content": "half an ans"})], done=False)
        raise httpx.ReadError("connection reset")

    relayed, outcome = await _streaming(_adapter(
        lambda request: httpx.Response(
            200, content=cut(), headers={"content-type": "text/event-stream"}
        )
    ))
    assert len(relayed) == 1
    assert isinstance(outcome, StreamInterrupted)
    # A second model would start its own answer in the middle of this one.
    assert not isinstance(outcome, FALLBACK_TRIGGERS)


async def test_a_stream_that_ends_without_saying_so_is_half_an_answer():
    body = _sse([_delta({"content": "half an ans"})], done=False)
    relayed, outcome = await _streaming(_adapter(
        lambda request: httpx.Response(
            200, content=body, headers={"content-type": "text/event-stream"}
        )
    ))
    assert len(relayed) == 1 and isinstance(outcome, StreamInterrupted)


def test_no_shape_of_a_file_reaches_the_log_row():
    """Binary payloads do not go into SQLite. The bound is on size, because a
    list of field names is always one short."""
    blob = base64.b64encode(PNG * 4000).decode()  # ~360 KB, no spaces
    url = "data:image/png;base64," + blob
    request = RouterRequest(
        Task.IMAGE_TO_TEXT, "u",
        params={"made_up": blob, "tools": [{"schema": "x" * 50_000}]},
        messages=[
            {"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": url}},
                {"type": "video_url", "video_url": {"url": url}},
                {"type": "input_audio", "input_audio": {"data": blob, "format": "wav"}},
                {"type": "image_url", "image_url": {"url": blob}},
                {"deep": {"er": [url]}},
                blob,
            ], "images": [blob]},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c", "type": "function", "function": {"name": "f", "arguments": blob}},
            ]},
            {"role": "user", "content": [{"type": "text", "text": "word " * 2000}] * 400},
            {"role": "user", "content": "the question"},
        ],
    )
    snapshot = ModelRouter._request_snapshot(request, None)
    stored = json.dumps(snapshot, ensure_ascii=False)
    text = ModelRouter._truncate_request_text(request, snapshot)
    assert len(stored) < 150_000 and len(text) <= 4000
    assert blob[:200] not in stored and blob[:200] not in text
    assert "not stored" in stored
    # What is small and readable is still there.
    assert snapshot["messages"][0]["content"][0]["type"] == "image_url"
    assert snapshot["messages"][0]["content"][2]["input_audio"]["format"] == "wav"


async def test_a_stream_that_never_starts_is_an_ordinary_outage():
    async def dead():
        raise httpx.ReadError("connection reset")
        yield b""  # pragma: no cover

    relayed, outcome = await _streaming(_adapter(
        lambda request: httpx.Response(
            200, content=dead(), headers={"content-type": "text/event-stream"}
        )
    ))
    assert relayed == [] and isinstance(outcome, FALLBACK_TRIGGERS)


async def test_an_error_object_inside_a_stream_is_read():
    body = _sse([{"error": {"message": "insufficient balance", "code": 402}}], done=False)
    relayed, outcome = await _streaming(_adapter(
        lambda request: httpx.Response(
            200, content=body, headers={"content-type": "text/event-stream"}
        )
    ))
    assert relayed == [] and getattr(outcome, "code", None) == "insufficient_credits"


async def test_without_a_listener_nothing_is_streamed():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "whole"}, "finish_reason": "stop"}],
            "usage": USAGE,
        })

    adapter = _adapter(handler)
    answer = await adapter.generate(_ask(), _registry_row())
    await adapter.close()
    assert answer.text == "whole" and "stream" not in seen[0]


def test_tool_call_pieces_fold_into_whole_calls():
    folded = _StreamedChat()
    for delta in (
        {"role": "assistant"},
        {"tool_calls": [{"index": 0, "id": "a", "type": "function",
                         "function": {"name": "one", "arguments": '{"x"'}}]},
        {"tool_calls": [{"index": 1, "id": "b", "type": "function",
                         "function": {"name": "two", "arguments": ""}}]},
        {"tool_calls": [{"index": 0, "function": {"arguments": ": 1}"}}]},
    ):
        folded.add(_delta(delta))
    folded.add(_delta({}, "tool_calls"))
    message = folded.body()["choices"][0]["message"]
    assert message["content"] is None
    assert [c["function"] for c in message["tool_calls"]] == [
        {"name": "one", "arguments": '{"x": 1}'}, {"name": "two", "arguments": ""},
    ]


def test_a_substitute_that_would_drop_a_required_parameter_leaves_the_ladder():
    from router_mcp.routing.router import Attempt, ModelRouter

    able = _adapter(lambda request: httpx.Response(500))
    unable = ScriptedAdapter("plain")
    request = RouterRequest(
        Task.TEXT_TO_TEXT, "u", text="hi", params={"tools": TOOLS}, required_params=("tools",)
    )
    row = _registry_row()
    kept = ModelRouter._honouring(request, [Attempt(able, row), Attempt(unable, row)])
    assert [a.adapter for a in kept] == [able]
    with pytest.raises(UnsupportedParameter):
        ModelRouter._honouring(request, [Attempt(unable, row), Attempt(able, row)])
