"""Providers as rows (ADR-0011, wave B): `openai-compat`, the perimeter,
`default_params`.

Three layers. The adapter is driven against a fake server through an httpx
transport, because what matters there is the exact request it builds. The
perimeter is driven through `ModelRouter` with a caller set, because that is
where it is enforced. The rows themselves go through the real app: a provider
created over the API has to answer the next request without a restart.
"""

from __future__ import annotations

import base64
import contextlib
import json
import sqlite3

import httpx
import pytest

from router_mcp.adapters.base import ProviderAdapter
from router_mcp.adapters.openai_compat import OpenAICompatAdapter
from router_mcp.blobs.store import BlobStore
from router_mcp.config import Settings, provider_key_env
from router_mcp.domain.caller import Caller, reset_caller, set_caller
from router_mcp.domain.errors import (
    BadRequest,
    ModelUnavailable,
    OutsidePerimeter,
    ProviderError,
)
from router_mcp.domain.messages import (
    Attachment,
    FallbackPolicy,
    RouterRequest,
    RouterResponse,
    Usage,
)
from router_mcp.domain.modality import Modality
from router_mcp.domain.task import Task
from router_mcp.registry.models import RegistryModel
from router_mcp.registry.service import RegistryService
from router_mcp.routing.router import ModelRouter
from router_mcp.runtime import get_core
from router_mcp.storage.database import Database

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


class FakeServer:
    """An OpenAI-speaking server in a transport. Records what it was sent."""

    def __init__(self, models: list[dict] | None = None, usage: dict | None = None):
        self.models = models if models is not None else [{"id": "qwen", "owned_by": "vllm"}]
        self.usage = usage or {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}
        self.requests: list[httpx.Request] = []
        self.bodies: list[dict] = []
        self.answer: dict | None = None
        self.status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path.endswith("/models"):
            return httpx.Response(200, json={"object": "list", "data": self.models})
        if path.endswith("/images/edits"):
            self.bodies.append({"_form": request.content})
            return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]})
        body = json.loads(request.content)
        self.bodies.append(body)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"message": "model not found"}})
        if self.answer is not None:
            return httpx.Response(200, json=self.answer)
        if path.endswith("/images/generations"):
            return httpx.Response(
                200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}], "usage": self.usage}
            )
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-1",
                "choices": [{"message": {"role": "assistant", "content": f"pong from {body['model']}"},
                             "finish_reason": "stop"}],
                "usage": self.usage,
            },
        )

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def _adapter(server: FakeServer, **kwargs) -> OpenAICompatAdapter:
    kwargs.setdefault("perimeter", "internal")
    return OpenAICompatAdapter(
        "srv", "http://srv.test/v1", transport=server.transport, retries=0, **kwargs
    )


def _row(model_id: str = "qwen", provider: str = "srv", **fields) -> RegistryModel:
    fields.setdefault("price_source_kind", "manual")
    return RegistryModel(
        service_provider_id=provider,
        model_provider=provider,
        model_id=model_id,
        display_name=model_id,
        tasks=(Task.TEXT_TO_TEXT,),
        source="manual",
        **{"tier": "free", **fields},
    )


def _chat(**kwargs) -> RouterRequest:
    return RouterRequest(Task.TEXT_TO_TEXT, "u", text="ping", **kwargs)


# --- the adapter ------------------------------------------------------------


@pytest.mark.asyncio
async def test_default_params_go_under_what_the_caller_sent():
    server = FakeServer()
    adapter = _adapter(server)
    model = _row(
        default_params={
            "temperature": 0.1,
            "chat_template_kwargs": {"enable_thinking": False},
        }
    )
    response = await adapter.generate(_chat(params={"temperature": 0.7}), model)
    sent = server.bodies[-1]
    assert sent["chat_template_kwargs"] == {"enable_thinking": False}  # the row's
    assert sent["temperature"] == 0.7                                   # the caller's
    assert sent["model"] == "qwen" and sent["messages"][0]["content"] == "ping"
    assert response.text == "pong from qwen" and response.usage.total_tokens == 15

    # Without the caller's value the row's own stands.
    await adapter.generate(_chat(), model)
    assert server.bodies[-1]["temperature"] == 0.1
    await adapter.close()


@pytest.mark.asyncio
async def test_a_rows_own_knob_passes_and_an_undeclared_one_does_not():
    server = FakeServer()
    adapter = _adapter(server)
    await adapter.generate(
        _chat(params={"seed": 7, "junk": 1}), _row(extra_params=("seed",))
    )
    assert server.bodies[-1]["seed"] == 7 and "junk" not in server.bodies[-1]
    await adapter.close()


@pytest.mark.asyncio
async def test_an_inside_server_needs_no_key_and_is_never_proxied(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:1")
    server = FakeServer()
    inside = _adapter(server)
    assert inside.is_configured() and inside._client.trust_env is False
    await inside.generate(_chat(), _row())
    assert "authorization" not in server.requests[-1].headers

    # A hosted service without a key cannot answer, and says which variable.
    outside = _adapter(server, perimeter="external")
    assert not outside.is_configured() and outside._client.trust_env is True
    assert outside.env_var == "PROVIDER_SRV_API_KEY" == provider_key_env("srv")

    keyed = _adapter(server, perimeter="external", api_key="k-1")
    assert keyed.is_configured()
    await keyed.generate(_chat(), _row())
    assert server.requests[-1].headers["authorization"] == "Bearer k-1"
    for adapter in (inside, outside, keyed):
        await adapter.close()


@pytest.mark.asyncio
async def test_the_catalog_of_an_inside_server_is_free_and_an_outside_one_unpriced():
    models = [
        {"id": "qwen", "owned_by": "vllm", "max_model_len": 32768},
        {"id": "openai/gpt-4.1-mini", "owned_by": "system",
         "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]}},
        {"id": "draw", "architecture": {"input_modalities": ["text"], "output_modalities": ["image"]}},
        {"no": "id"},
    ]
    server = FakeServer(models)
    inside = _adapter(server)
    rows = {m.model_id: m for m in await inside.list_catalog()}
    assert set(rows) == {"qwen", "openai/gpt-4.1-mini", "draw"}
    assert rows["qwen"].is_free and not rows["qwen"].price_is_unknown
    assert rows["qwen"].context_length == 32768 and rows["qwen"].model_provider == "srv"
    assert rows["openai/gpt-4.1-mini"].model_provider == "openai"
    assert rows["openai/gpt-4.1-mini"].tasks == (Task.TEXT_TO_TEXT, Task.IMAGE_TO_TEXT)
    assert rows["draw"].tasks == (Task.TEXT_TO_IMAGE,)

    outside = _adapter(server, perimeter="external", api_key="k", catalog_scope="browse")
    listed = await outside.list_catalog()
    assert all(m.price_is_unknown for m in listed) and outside.catalog_scope == "browse"
    for adapter in (inside, outside):
        await adapter.close()


@pytest.mark.asyncio
async def test_a_gateways_cost_is_booked_as_an_estimate_unless_the_row_is_priced():
    server = FakeServer(usage={"prompt_tokens": 176, "completion_tokens": 17,
                               "total_tokens": 193, "cost": 0.0000976})
    adapter = _adapter(server, perimeter="external", api_key="k")
    unpriced = await adapter.generate(_chat(), _row(price_source_kind="unknown"))
    assert unpriced.cost_override_usd == pytest.approx(0.0000976)
    assert unpriced.cost_is_estimate is True
    assert unpriced.raw_meta["provider_cost_usd"] == pytest.approx(0.0000976)

    # A price a human confirmed is the better number: the registry prices the
    # run, the gateway's figure stays beside it for comparison.
    priced = await adapter.generate(_chat(), _row(prompt_price=1e-6, completion_price=2e-6))
    assert priced.cost_override_usd is None and priced.cost_is_estimate is False
    assert priced.raw_meta["provider_cost_usd"] == pytest.approx(0.0000976)
    await adapter.close()


@pytest.mark.asyncio
async def test_pictures_generated_and_edited():
    server = FakeServer()
    adapter = _adapter(server)
    made = await adapter.generate(
        RouterRequest(Task.TEXT_TO_IMAGE, "u", text="a cat", params={"size": "1024x1024"}),
        _row("draw"),
    )
    assert server.requests[-1].url.path == "/v1/images/generations"
    assert server.bodies[-1] == {"model": "draw", "prompt": "a cat", "size": "1024x1024"}
    assert made.attachments[0].data == PNG and made.usage.images == 1

    edited = await adapter.generate(
        RouterRequest(
            Task.IMAGE_TO_IMAGE, "u", text="make it night",
            attachments=[
                Attachment(kind="image", mime="image/png", data=PNG),
                Attachment(kind="image", mime="image/png", data=PNG, role="mask"),
            ],
        ),
        _row("draw"),
    )
    request = server.requests[-1]
    assert request.url.path == "/v1/images/edits"
    assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
    form = request.content
    assert b'name="image"' in form and b'name="mask"' in form and b"make it night" in form
    assert edited.attachments[0].data == PNG

    with pytest.raises(BadRequest):
        await adapter.generate(
            RouterRequest(Task.IMAGE_TO_IMAGE, "u", text="no picture"), _row("draw")
        )
    await adapter.close()


@pytest.mark.asyncio
async def test_a_picture_in_a_chat_travels_inline():
    server = FakeServer()
    adapter = _adapter(server)
    await adapter.generate(
        RouterRequest(
            Task.IMAGE_TO_TEXT, "u", text="what is this",
            attachments=[Attachment(kind="image", mime="image/png", data=PNG)],
        ),
        _row(),
    )
    content = server.bodies[-1]["messages"][0]["content"]
    assert content[0] == {"type": "text", "text": "what is this"}
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    await adapter.close()


@pytest.mark.asyncio
async def test_refusals_keep_their_meaning():
    server = FakeServer()
    adapter = _adapter(server)
    server.status = 404
    with pytest.raises(ModelUnavailable):
        await adapter.generate(_chat(), _row())
    server.status = 200
    server.answer = {"error": {"message": "upstream said no", "code": 400}}
    with pytest.raises(ProviderError):
        await adapter.generate(_chat(), _row())
    await adapter.close()


def test_a_free_row_is_computed_even_when_the_server_reports_cached_tokens():
    """Seen live on an Ollama: `cached_tokens` in the usage block, no cache
    rate on a free row, and every run read «оценка» of exactly zero."""
    from router_mcp.accounting.cost import compute_cost

    usage = Usage(prompt_tokens=19, completion_tokens=4, total_tokens=23, cache_read_tokens=15)
    free = compute_cost(_row(), Modality.CHAT, usage)
    assert free.cost_usd == 0 and free.cost_source == "computed"
    # A priced row with a guessed cache rate is still an estimate.
    priced = compute_cost(
        _row(prompt_price=1e-6, completion_price=2e-6, tier="cheap"), Modality.CHAT, usage
    )
    assert priced.cost_source == "estimated"


# --- settings ---------------------------------------------------------------


def test_a_provider_key_in_env_no_longer_stops_the_start(tmp_path):
    env = tmp_path / ".env"
    env.write_text("PROVIDER_BOTHUB_API_KEY=k-bothub\nPROVIDER_VLLM_1_API_KEY='k v'\n")
    settings = Settings(_env_file=str(env))
    assert settings.provider_api_key("bothub") == "k-bothub"
    assert settings.provider_api_key("vllm-1") == "k v"
    assert settings.provider_api_key("ollama") is None


def test_any_other_unknown_key_still_does(tmp_path):
    env = tmp_path / ".env"
    env.write_text("OPENROUTER_API_KEI=typo\n")
    with pytest.raises(Exception) as caught:
        Settings(_env_file=str(env))
    assert "OPENROUTER_API_KEI" in str(caught.value)


def test_the_environment_wins_over_the_file(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("PROVIDER_BOTHUB_API_KEY=from-file\n")
    monkeypatch.setenv("PROVIDER_BOTHUB_API_KEY", "from-env")
    assert Settings(_env_file=str(env)).provider_api_key("bothub") == "from-env"


# --- the perimeter, where it is enforced ------------------------------------


class Scripted(ProviderAdapter):
    supported_tasks = {Task.TEXT_TO_TEXT}

    def __init__(self, name: str, broken: dict[str, Exception] | None = None):
        self.name = name
        self.broken = broken or {}
        self.calls: list[str] = []

    def is_configured(self) -> bool:
        return True

    async def generate(self, request: RouterRequest, model: RegistryModel) -> RouterResponse:
        self.calls.append(model.model_id)
        if model.model_id in self.broken:
            raise self.broken[model.model_id]
        return RouterResponse(
            task=Task.TEXT_TO_TEXT, provider=self.name, model_id=model.model_id,
            usage=Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            text=f"answered by {self.name}/{model.model_id}",
        )


def _priced(model_id: str, price: float, provider: str) -> RegistryModel:
    return RegistryModel(
        service_provider_id=provider, model_provider=provider, model_id=model_id,
        display_name=model_id, modalities=(Modality.CHAT,), tier="cheap",
        prompt_price=price, completion_price=price, source="manual",
        price_source_kind="manual",
    )


async def _router(tmp_path, models: list[RegistryModel]):
    """`inside` is a server of ours, `gateway` is a hosted one."""
    db = Database(str(tmp_path / "p.db"))
    await db.init()
    adapters = {"inside": Scripted("inside"), "gateway": Scripted("gateway")}
    await db.upsert_service_provider("inside", "Inside", "x", None, perimeter="internal")
    await db.upsert_service_provider("gateway", "Gateway", "x", None)
    for model in models:
        await db.upsert_registry_model(model)
    router = ModelRouter(
        db, RegistryService(db, adapters={}), adapters, BlobStore(str(tmp_path / "b"))
    )
    return db, router, adapters


async def _project(db: Database, project_id: str, pairs, confined: bool | str = True) -> Caller:
    border = confined if isinstance(confined, str) else "internal" if confined else "foreign"
    await db.create_project(project_id, project_id, perimeter=border)
    await db.set_project_models(project_id, pairs)
    return Caller(project_id=project_id, name=project_id, perimeter=border)


@contextlib.contextmanager
def calling_as(caller: Caller | None):
    marker = set_caller(caller)
    try:
        yield
    finally:
        reset_caller(marker)


@pytest.mark.asyncio
async def test_a_granted_outside_model_is_refused_before_any_call(tmp_path):
    db, router, adapters = await _router(
        tmp_path, [_priced("local-q", 1e-7, "inside"), _priced("gpt", 2e-7, "gateway")]
    )
    confined = await _project(db, "confined", [("inside", "local-q"), ("gateway", "gpt")])
    with calling_as(confined):
        with pytest.raises(OutsidePerimeter) as caught:
            await router.dispatch(_chat(model_id="gpt"))
        ok = await router.dispatch(_chat(model_id="local-q"))
    assert caught.value.code == "outside_perimeter" and caught.value.http_status == 403
    assert adapters["gateway"].calls == [] and ok.response.provider == "inside"

    # The same grant without the flag reaches both.
    free = await _project(db, "free", [("inside", "local-q"), ("gateway", "gpt")], False)
    with calling_as(free):
        assert (await router.dispatch(_chat(model_id="gpt"))).response.provider == "gateway"
    await db.close()


@pytest.mark.asyncio
async def test_a_fallback_policy_does_not_buy_a_way_out_of_the_perimeter(tmp_path):
    db, router, adapters = await _router(
        tmp_path, [_priced("local-q", 1e-7, "inside"), _priced("gpt", 2e-7, "gateway")]
    )
    confined = await _project(db, "confined", [("inside", "local-q"), ("gateway", "gpt")])
    with calling_as(confined):
        with pytest.raises(OutsidePerimeter):
            await router.dispatch(
                _chat(model_id="gpt", fallback=FallbackPolicy(policy="cheaper", scope="any"))
            )
    assert adapters["gateway"].calls == adapters["inside"].calls == []
    await db.close()


@pytest.mark.asyncio
async def test_an_unpinned_request_stays_inside_even_when_outside_is_cheaper(tmp_path):
    db, router, adapters = await _router(
        tmp_path, [_priced("local-q", 5e-7, "inside"), _priced("gpt", 1e-7, "gateway")]
    )
    confined = await _project(db, "confined", [("inside", "local-q"), ("gateway", "gpt")])
    with calling_as(confined):
        result = await router.dispatch(_chat())
    assert result.response.model_id == "local-q" and adapters["gateway"].calls == []
    await db.close()


@pytest.mark.asyncio
async def test_the_ladder_never_steps_outside(tmp_path):
    broken = ModelUnavailable("gone")
    db, router, adapters = await _router(
        tmp_path,
        [_priced("local-a", 3e-7, "inside"), _priced("local-b", 2e-7, "inside"),
         _priced("gpt", 1e-7, "gateway")],
    )
    adapters["inside"].broken = {"local-a": broken}
    confined = await _project(
        db, "confined", [("inside", "local-a"), ("inside", "local-b"), ("gateway", "gpt")]
    )
    with calling_as(confined):
        result = await router.dispatch(
            _chat(model_id="local-a",
                  fallback=FallbackPolicy(policy="cheaper", scope="any", max_steps=3))
        )
    assert result.response.model_id == "local-b" and adapters["gateway"].calls == []
    await db.close()


@pytest.mark.asyncio
async def test_holding_only_outside_models_for_a_task_is_named_as_such(tmp_path):
    db, router, _ = await _router(tmp_path, [_priced("gpt", 1e-7, "gateway")])
    confined = await _project(db, "confined", [("gateway", "gpt")])
    with calling_as(confined):
        with pytest.raises(OutsidePerimeter):
            await router.dispatch(_chat())
        with pytest.raises(OutsidePerimeter):
            await router.dispatch(_chat(provider_hint="gateway"))
    await db.close()


@pytest.mark.asyncio
async def test_one_id_served_from_both_sides_resolves_to_the_inside_row(tmp_path):
    db, router, adapters = await _router(
        tmp_path, [_priced("qwen", 1e-7, "gateway"), _priced("qwen", 2e-7, "inside")]
    )
    confined = await _project(db, "confined", [("gateway", "qwen"), ("inside", "qwen")])
    with calling_as(confined):
        result = await router.dispatch(_chat(model_id="qwen"))
    assert result.response.provider == "inside" and adapters["gateway"].calls == []
    await db.close()


@pytest.mark.asyncio
async def test_the_dry_run_says_why_and_lists_only_inside_rows(tmp_path):
    db, router, _ = await _router(
        tmp_path, [_priced("local-q", 1e-7, "inside"), _priced("gpt", 2e-7, "gateway")]
    )
    confined = await _project(db, "confined", [("inside", "local-q"), ("gateway", "gpt")])
    with calling_as(confined):
        plan = await router.explain(_chat(model_id="gpt"))
        assert "за периметром" in plan["problem"] and plan["will_call"] is None
        assert plan["considered"] == 1
        free_plan = await router.explain(_chat())
        assert free_plan["will_call"]["model_id"] == "local-q"
    await db.close()


@pytest.mark.asyncio
async def test_a_deployed_database_grows_the_columns_with_safe_defaults(tmp_path):
    path = str(tmp_path / "old.db")
    db = Database(path)
    await db.init()
    await db.upsert_service_provider("openrouter", "OpenRouter", "openrouter", None)
    await db.create_project("old", "Old")
    await db.close()
    raw = sqlite3.connect(path)
    raw.execute("ALTER TABLE service_providers DROP COLUMN perimeter")
    raw.execute("ALTER TABLE service_providers DROP COLUMN catalog_scope")
    raw.execute("ALTER TABLE projects DROP COLUMN perimeter_only")
    raw.execute("ALTER TABLE projects DROP COLUMN perimeter")
    raw.execute("ALTER TABLE registry_models DROP COLUMN default_params")
    raw.commit()
    raw.close()

    db = Database(path)
    await db.init()
    provider = await db.get_service_provider("openrouter")
    assert provider.perimeter == "foreign" and provider.catalog_scope == "full"
    assert (await db.get_project("old")).perimeter == "foreign"
    assert await db.get_external_provider_ids() == {"openrouter"}
    await db.close()


# --- rows, through the real app ---------------------------------------------


def _call(client, fn, *args, **kwargs):
    return client.portal.call(lambda: fn(*args, **kwargs))


@pytest.fixture(scope="module")
def rows(client):
    """Two connections made over the API against one fake server, and a
    perimeter-only project holding a model on each."""
    core = get_core()
    server = FakeServer([{"id": "wb-qwen"}, {"id": "wb-other"}])
    saved = core.provider_rows._transport
    core.provider_rows._transport = server.transport

    inside = client.post("/api/v1/registry/providers", json={
        "id": "wb-inside", "display_name": "Наш сервер",
        "base_url": "http://inside.test/v1/", "perimeter": "internal",
    })
    assert inside.status_code == 201, inside.text
    yield {"server": server, "inside": inside.json()}

    core.provider_rows._transport = saved
    for provider_id in ("wb-inside", "wb-gateway"):
        client.delete(f"/api/v1/registry/providers/{provider_id}")

    async def _cleanup():
        conn = await core.db._get_conn()
        async with core.db._write_lock:
            await conn.execute("UPDATE projects SET status = 'closed' WHERE id LIKE 'wb-%'")
            await conn.commit()

    client.portal.call(_cleanup)


def test_a_row_made_in_the_console_answers_without_a_restart(client, rows):
    card = rows["inside"]
    assert card["adapter"] == "openai-compat" and card["editable"] is True
    assert card["base_url"] == "http://inside.test/v1" and card["perimeter"] == "internal"
    assert card["catalog_scope"] == "full" and card["configured"] is True
    assert card["env_var"] == "PROVIDER_WB_INSIDE_API_KEY"
    # The list was read once on creation: an inside server is mirrored.
    assert card["sync"]["added"] == 2

    listed = client.get("/api/v1/registry/models", params={"provider": "wb-inside"}).json()
    assert {m["model_id"] for m in listed["items"]} == {"wb-qwen", "wb-other"}
    assert all(m["price_is_unknown"] is False for m in listed["items"])

    answer = client.post(
        "/api/v1/chat", json={"text": "hi", "model_id": "wb-qwen", "external_user_id": "wb"}
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["text"] == "pong from wb-qwen"
    assert answer.json()["cost"]["value"] == 0 and answer.json()["cost"]["source"] == "computed"


def test_default_params_are_typed_on_the_row_and_reach_the_server(client, rows):
    refused = client.patch(
        "/api/v1/registry/models/wb-inside/wb-qwen",
        json={"default_params": {"model": "something-else"}},
    )
    assert refused.status_code == 400
    saved = client.patch(
        "/api/v1/registry/models/wb-inside/wb-qwen",
        json={"default_params": {"chat_template_kwargs": {"enable_thinking": False}}},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["default_params"] == {"chat_template_kwargs": {"enable_thinking": False}}

    client.post("/api/v1/chat", json={"text": "hi", "model_id": "wb-qwen", "external_user_id": "wb"})
    assert rows["server"].bodies[-1]["chat_template_kwargs"] == {"enable_thinking": False}

    # A catalog sync must not erase what an operator typed.
    client.post("/api/v1/registry/refresh", params={"provider": "wb-inside"})
    row = client.get("/api/v1/registry/models", params={"provider": "wb-inside"}).json()
    kept = next(m for m in row["items"] if m["model_id"] == "wb-qwen")
    assert kept["default_params"] == {"chat_template_kwargs": {"enable_thinking": False}}


def test_a_model_retired_by_hand_stays_retired_in_a_mirrored_catalog(client, rows):
    """An inside server is mirrored, and it lists every model it holds. The
    one an operator took out (embeddings beside chat) used to come back at the
    next sync."""
    pair = [{"service_provider_id": "wb-inside", "model_id": "wb-other"}]

    def row():
        listed = client.get("/api/v1/registry/models", params={"provider": "wb-inside"}).json()
        return next(m for m in listed["items"] if m["model_id"] == "wb-other")

    retired = client.post("/api/v1/registry/models/bulk", json={"action": "deprecate", "models": pair})
    assert retired.status_code == 200, retired.text
    synced = client.post("/api/v1/registry/refresh", params={"provider": "wb-inside"}).json()
    assert synced["providers"][0]["kept_retired"] == 1
    assert row()["is_active"] is False and row()["retired_by"] == "operator"

    # The way back is the operator's own, and after it the row is the catalog's again.
    client.post("/api/v1/registry/models/bulk", json={"action": "restore", "models": pair})
    synced = client.post("/api/v1/registry/refresh", params={"provider": "wb-inside"}).json()
    assert synced["providers"][0]["kept_retired"] == 0
    assert row()["is_active"] is True and row()["retired_by"] is None


def test_a_gateway_row_waits_for_its_key_and_is_browsed_not_mirrored(client, rows):
    made = client.post("/api/v1/registry/providers", json={
        "id": "wb-gateway", "display_name": "Шлюз",
        "base_url": "https://gateway.test/api/v1", "perimeter": "external",
    })
    assert made.status_code == 201, made.text
    card = made.json()
    assert card["catalog_scope"] == "browse" and card["configured"] is False
    assert card["env_var"] == "PROVIDER_WB_GATEWAY_API_KEY"
    assert card["sync"]["skipped"] == "not configured"

    assert client.post("/api/v1/registry/providers", json={
        "id": "wb-gateway", "display_name": "x", "base_url": "https://a.test", "perimeter": "external",
    }).status_code == 409
    for bad in (
        {"id": "Bad Id", "display_name": "x", "base_url": "https://a.test", "perimeter": "external"},
        {"id": "wb-x", "display_name": "x", "base_url": "ftp://a.test", "perimeter": "external"},
        {"id": "wb-x", "display_name": "x", "base_url": "https://a.test", "perimeter": "dmz"},
        {"id": "openrouter", "display_name": "x", "base_url": "https://a.test", "perimeter": "external"},
    ):
        assert client.post("/api/v1/registry/providers", json=bad).status_code in (400, 409), bad


def test_the_perimeter_holds_over_http_and_in_every_list(client, rows):
    core = get_core()
    # Give the gateway a working adapter, as a key in the environment would.
    core.adapters["wb-gateway"]._api_key = "k"
    _call(client, core.db.upsert_registry_model, _priced("wb-gpt", 1e-7, "wb-gateway"))

    assert client.post("/api/v1/projects", json={
        "id": "wb-confined", "name": "Confined", "perimeter_only": True,
    }).status_code == 201
    client.put("/api/v1/projects/wb-confined/models", json={"models": [
        {"service_provider_id": "wb-inside", "model_id": "wb-qwen"},
        {"service_provider_id": "wb-gateway", "model_id": "wb-gpt"},
    ]})
    token = client.post("/api/v1/projects/wb-confined/tokens", json={"label": "t"}).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    card = client.get("/api/v1/projects/wb-confined").json()
    assert card["project"]["perimeter_only"] is True
    assert "wb-gateway" in card["outside_providers"] and "wb-inside" not in card["outside_providers"]

    refused = client.post(
        "/api/v1/chat", json={"text": "hi", "model_id": "wb-gpt", "external_user_id": "wb"},
        headers=headers,
    )
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "outside_perimeter"
    allowed = client.post(
        "/api/v1/chat", json={"text": "hi", "model_id": "wb-qwen", "external_user_id": "wb"},
        headers=headers,
    )
    assert allowed.status_code == 200, allowed.text

    for path in ("/api/v1/registry/models", "/api/v1/models"):
        seen = client.get(path, headers=headers).json()["items"]
        assert {m["model_id"] for m in seen} == {"wb-qwen"}, path
    assert [p["id"] for p in client.get("/api/v1/capabilities", headers=headers).json()["providers"]] == ["wb-inside"]
    me = client.get("/api/v1/project", headers=headers).json()
    assert me["perimeter_only"] is True
    assert [m["model_id"] for m in me["models"]] == ["wb-qwen"]

    # Lifting the flag is all it takes; the grant was never the obstacle.
    client.patch("/api/v1/projects/wb-confined", json={"perimeter_only": False})
    again = client.post(
        "/api/v1/chat", json={"text": "hi", "model_id": "wb-gpt", "external_user_id": "wb"},
        headers=headers,
    )
    assert again.status_code == 200, again.text

    # The console's own project is the operator: the flag is not for it.
    assert client.patch("/api/v1/projects/console", json={"perimeter_only": True}).status_code == 400


def test_a_row_is_edited_in_place_and_a_built_in_is_not(client, rows):
    core = get_core()
    before = core.adapters["wb-inside"]
    moved = client.patch(
        "/api/v1/registry/providers/wb-inside",
        json={"base_url": "http://inside-2.test/v1", "display_name": "Наш сервер 2"},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["base_url"] == "http://inside-2.test/v1"
    after = core.adapters["wb-inside"]
    assert after is not before and after.base_url == "http://inside-2.test/v1"
    client.post("/api/v1/chat", json={"text": "hi", "model_id": "wb-qwen", "external_user_id": "wb"})
    assert rows["server"].requests[-1].url.host == "inside-2.test"

    # The switch every provider has still answers the way it did.
    off = client.patch("/api/v1/registry/providers/wb-inside", json={"enabled": False})
    assert off.json() == {"id": "wb-inside", "enabled": False}
    client.patch("/api/v1/registry/providers/wb-inside", json={"enabled": True})

    assert client.patch(
        "/api/v1/registry/providers/openrouter", json={"perimeter": "internal"}
    ).status_code == 400
    assert client.delete("/api/v1/registry/providers/openrouter").status_code == 400
    listed = {p["id"]: p for p in client.get("/api/v1/registry/providers").json()["items"]}
    assert listed["local"]["perimeter"] == "internal" and listed["local"]["editable"] is False
    assert listed["openrouter"]["perimeter"] == "foreign"
    assert listed["yandex"]["perimeter"] == "national"


def test_deleting_a_row_takes_its_models_and_grants_with_it(client, rows):
    core = get_core()
    assert client.delete("/api/v1/registry/providers/wb-gateway").status_code == 200
    assert "wb-gateway" not in core.adapters
    assert client.get("/api/v1/registry/models", params={"provider": "wb-gateway"}).json()["items"] == []
    granted = client.get("/api/v1/projects/wb-confined").json()["models"]
    assert {m["service_provider_id"] for m in granted} == {"wb-inside"}
    assert client.delete("/api/v1/registry/providers/wb-gateway").status_code == 404
