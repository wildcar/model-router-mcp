"""The debit a gateway names in its answer (BotHub's caps, ADR-0011).

The real adapter over a scripted transport, dispatched through the real router:
what is asked for, what is booked, and what happens when caps do not come.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

import httpx
import pytest

from router_mcp.adapters.openai_compat import OpenAICompatAdapter
from router_mcp.blobs.store import BlobStore
from router_mcp.domain import stream
from router_mcp.domain.caller import Caller, reset_caller, set_caller
from router_mcp.domain.errors import LimitExceeded, ProviderError
from router_mcp.domain.messages import Attachment, RouterRequest
from router_mcp.domain.modality import Modality
from router_mcp.domain.task import Task
from router_mcp.registry.models import RegistryModel
from router_mcp.registry.service import RegistryService
from router_mcp.routing.router import ModelRouter
from router_mcp.runtime import get_core
from router_mcp.storage.database import Database

TODAY = datetime.now(timezone.utc).date().isoformat()


def _row(model_id: str, **fields) -> RegistryModel:
    fields.setdefault("price_source_kind", "unknown")
    return RegistryModel(
        service_provider_id="gw", model_provider="gw", model_id=model_id,
        display_name=model_id, modalities=(Modality.CHAT,), tier="cheap",
        source="manual", **fields,
    )


class Gateway:
    """Answers as BotHub does: caps only for a request that asked for them."""

    def __init__(
        self, caps=894, cost: float | None = 0.00165795, *,
        said: str = "pong", finish: str = "stop", metered: bool = True,
    ) -> None:
        self.caps, self.cost = caps, cost
        self.said, self.finish, self.metered = said, finish, metered
        self.sent: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.sent.append(body)
        usage: dict = {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100}
        if self.cost is not None:
            usage["cost"] = self.cost
        if (body.get("bothub") or {}).get("include_usage") and self.caps is not None:
            usage["bothub"] = {"caps": self.caps}
        if not self.metered:
            usage = {}
        if body.get("stream"):
            chunks = [
                {"id": "g", "choices": [{"index": 0, "delta": {"content": self.said}}]},
                {"id": "g", "choices": [{"index": 0, "delta": {}, "finish_reason": self.finish}],
                 "usage": usage},
            ]
            text = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
            return httpx.Response(200, content=text, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={
            "id": "g", "usage": usage,
            "choices": [{"message": {"role": "assistant", "content": self.said},
                         "finish_reason": self.finish}],
        })


async def _installed(tmp_path, gateway: Gateway, *, caps_price: float | None = 216.0):
    db = Database(str(tmp_path / "caps.db"))
    await db.init()
    await db.create_provider_row(
        "gw", "Gateway", "https://g.test/v1", "external", currency="RUB", caps_price=caps_price,
    )
    await db.upsert_registry_model(_row("bare"))
    await db.upsert_registry_model(_row("factored"))
    await db.update_registry_model("gw", "factored", {"cost_factor": 100.0})
    await db.upsert_registry_model(
        _row("priced", price_source_kind="manual", prompt_price=0.0001, completion_price=0.0005)
    )
    await db.put_fx_rate(TODAY, 80.0, "manual")
    adapter = OpenAICompatAdapter(
        "gw", "https://g.test/v1", api_key="k", caps_price=caps_price,
        transport=httpx.MockTransport(gateway),
    )
    router = ModelRouter(
        db, RegistryService(db, adapters={}), {"gw": adapter}, BlobStore(str(tmp_path / "b")),
    )
    return db, router


def _chat(model_id: str, **fields) -> RouterRequest:
    return RouterRequest(Task.TEXT_TO_TEXT, "u", text="ping", model_id=model_id, **fields)


@pytest.mark.parametrize("model_id", ["bare", "factored", "priced"])
async def test_the_debit_outranks_a_factor_and_a_price(tmp_path, model_id):
    gateway = Gateway()
    db, router = await _installed(tmp_path, gateway)
    cost = (await router.dispatch(_chat(model_id))).cost
    assert gateway.sent[0]["bothub"] == {"include_usage": True}
    assert cost.cost_source == "provider" and cost.currency == "RUB"
    assert cost.cost_rub == pytest.approx(894 * 216 / 1e6)
    assert cost.cost_usd == pytest.approx(894 * 216 / 1e6 / 80)
    row = await db.get_request_log((await db.list_request_logs(limit=1))[0]["id"])
    # The upstream figure stays beside, and is not a mismatch to chase.
    assert row["provider_cost_usd"] == 0.00165795
    assert row["pricing_mode"] == "provider_factor"
    assert row["cost_rub"] == pytest.approx(894 * 216 / 1e6)
    await db.close()


@pytest.mark.parametrize("task", [Task.TEXT_TO_IMAGE, Task.IMAGE_TO_IMAGE])
@pytest.mark.parametrize("caps_price", [216.0, None])
async def test_a_picture_is_booked_from_caps_drawn_or_edited(tmp_path, task, caps_price):
    """Measured on BotHub 2026-12-23: gpt-image-1-mini, low, 2105 caps."""
    sent: list[bytes] = []

    def gateway(request: httpx.Request) -> httpx.Response:
        sent.append(request.content)
        usage: dict = {"input_tokens": 26, "output_tokens": 272, "total_tokens": 298}
        if b"include_usage" in request.content:
            usage["bothub"] = {"caps": 2105}
        return httpx.Response(200, json={"data": [{"b64_json": "iVBORw0KGgo="}], "usage": usage})

    db, router = await _installed(tmp_path, gateway, caps_price=caps_price)
    await db.update_registry_model("gw", "bare", {"tasks": task.value, "modality": "image"})
    result = await router.dispatch(RouterRequest(
        task, "u", text="a cactus", model_id="bare",
        attachments=[Attachment(kind="image", mime="image/png", data=b"\x89PNG\r\n\x1a\n")]
        if task is Task.IMAGE_TO_IMAGE else [],
    ))
    if caps_price is None:
        assert b"bothub" not in sent[0] and result.cost.cost_source == "unpriced"
    else:
        assert b"bothub" in sent[0] and b"priority" not in sent[0]
        assert result.cost.cost_source == "provider"
        assert result.cost.cost_rub == pytest.approx(2105 * 216 / 1e6)
    await db.close()


async def test_an_answer_with_no_upstream_sum_is_booked_from_caps(tmp_path):
    """glm-5.3 on BotHub since 2026-12-21: no `usage.cost` for a factor to multiply."""
    db, router = await _installed(tmp_path, Gateway(caps=3284, cost=None))
    cost = (await router.dispatch(_chat("factored"))).cost
    assert cost.cost_source == "provider"
    assert cost.cost_rub == pytest.approx(3284 * 216 / 1e6)
    await db.close()


async def test_a_stream_is_asked_and_booked_the_same_way(tmp_path):
    gateway = Gateway()
    db, router = await _installed(tmp_path, gateway)
    seen: list[dict] = []
    token = stream.set_sink(seen.append)
    try:
        cost = (await router.dispatch(_chat("bare"))).cost
    finally:
        stream.reset_sink(token)
    assert seen and gateway.sent[0]["stream"] is True
    assert gateway.sent[0]["bothub"] == {"include_usage": True}
    assert cost.cost_source == "provider" and cost.cost_rub == pytest.approx(894 * 216 / 1e6)
    await db.close()


@pytest.mark.parametrize("caps", [None, "894", True, -1])
async def test_without_usable_caps_the_old_rules_price_the_run(tmp_path, caps):
    db, router = await _installed(tmp_path, Gateway(caps=caps))
    factored = (await router.dispatch(_chat("factored"))).cost
    assert factored.cost_source == "provider" and factored.cost_rub == pytest.approx(0.165795)
    priced = (await router.dispatch(_chat("priced"))).cost
    assert priced.cost_source == "computed" and priced.cost_rub == pytest.approx(0.15)
    assert (await router.dispatch(_chat("bare"))).cost.cost_source == "unpriced"
    await db.close()


async def _last_row(db: Database) -> dict:
    return await db.get_request_log((await db.list_request_logs(limit=1))[0]["id"])


@pytest.mark.parametrize("streamed", [False, True])
@pytest.mark.parametrize("finish, code", [
    ("length", "response_truncated"), ("content_filter", "content_filter"),
    ("stop", "empty_response"),
])
async def test_a_failure_the_gateway_charged_for_keeps_its_cost(tmp_path, finish, code, streamed):
    db, router = await _installed(tmp_path, Gateway(said="", finish=finish))
    token = stream.set_sink((lambda chunk: None) if streamed else None)
    try:
        with pytest.raises(ProviderError) as failed:
            await router.dispatch(_chat("bare"))
    finally:
        stream.reset_sink(token)
    assert failed.value.code == code
    row = await _last_row(db)
    assert (row["status"], row["error_code"], row["finish_reason"]) == ("error", code, finish)
    assert (row["prompt_tokens"], row["completion_tokens"]) == (1000, 100)
    assert row["cost_source"] == "provider" and row["cost_currency"] == "RUB"
    assert row["cost_rub"] == pytest.approx(894 * 216 / 1e6)
    assert row["cost_usd"] == pytest.approx(894 * 216 / 1e6 / 80)
    await db.close()


async def test_a_failure_nobody_metered_costs_nothing(tmp_path):
    db, router = await _installed(tmp_path, Gateway(said="", finish="length", metered=False))
    with pytest.raises(ProviderError):
        await router.dispatch(_chat("priced"))
    row = await _last_row(db)
    assert row["cost_usd"] == 0 and row["cost_rub"] is None and row["prompt_tokens"] is None
    await db.close()


async def test_answers_cut_short_use_up_a_projects_limit(tmp_path):
    db, router = await _installed(tmp_path, Gateway(said="", finish="length"))
    crossed: list[str] = []

    async def told(project_id: str) -> None:
        crossed.append(project_id)

    router._limits.after_spend = told
    await db.create_project("app", "App", limit_rub=0.1)
    await db.set_project_models("app", [("gw", "bare")])
    marker = set_caller(Caller(project_id="app", name="app", limit_rub=0.1))
    try:
        # 0.193 roubles, over the limit of 0.1 at once.
        with pytest.raises(ProviderError):
            await router.dispatch(_chat("bare", project_id="app"))
        assert crossed == ["app"]
        with pytest.raises(LimitExceeded):
            await router.dispatch(_chat("bare", project_id="app"))
    finally:
        reset_caller(marker)
    await db.close()


async def test_a_connection_without_the_price_is_sent_nothing_extra(tmp_path):
    gateway = Gateway()
    db, router = await _installed(tmp_path, gateway, caps_price=None)
    assert (await router.dispatch(_chat("factored"))).cost.cost_rub == pytest.approx(0.165795)
    assert "bothub" not in gateway.sent[0]
    await db.close()


async def test_the_dry_run_says_the_debit_comes_with_the_answer(tmp_path):
    db, router = await _installed(tmp_path, Gateway())
    bare = (await router.explain(_chat("bare")))["estimate"]
    assert (bare["value"], bare["source"]) == (None, "provider")
    # A price in the registry still gives a figure before the money is spent.
    assert (await router.explain(_chat("priced")))["estimate"]["value"] is not None
    await db.close()


async def test_a_deployed_database_grows_the_column_switched_off(tmp_path):
    path = str(tmp_path / "old.db")
    db = Database(path)
    await db.init()
    await db.create_provider_row("gw", "Gateway", "https://g.test/v1", "external")
    await db.close()
    raw = sqlite3.connect(path)
    raw.execute("ALTER TABLE service_providers DROP COLUMN caps_price")
    raw.commit()
    raw.close()
    db = Database(path)
    await db.init()
    assert (await db.get_service_provider("gw")).caps_price is None
    await db.close()


def test_the_price_is_typed_on_the_connection_and_hidden_from_a_project(client):
    core = get_core()
    saved = core.provider_rows._transport
    core.provider_rows._transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"object": "list", "data": []})
    )
    path = "/api/v1/registry/providers/caps-gw"
    try:
        made = client.post("/api/v1/registry/providers", json={
            "id": "caps-gw", "display_name": "Шлюз", "base_url": "https://gw.test/v1",
            "perimeter": "external", "currency": "RUB", "caps_price": 216,
        })
        assert made.status_code == 201, made.text
        assert made.json()["caps_price"] == 216
        for bad in (0, -1):
            assert client.patch(path, json={"caps_price": bad}).status_code == 400
        # Money only: the model list is not read again, and the live adapter
        # follows the row without a restart.
        cleared = client.patch(path, json={"caps_price": None}).json()
        assert cleared["caps_price"] is None and "sync" not in cleared
        assert core.adapters["caps-gw"]._caps_price is None
        client.patch(path, json={"caps_price": 216})
        assert core.adapters["caps-gw"]._caps_price == 216

        client.portal.call(lambda: core.db.upsert_registry_model(RegistryModel(
            service_provider_id="caps-gw", model_provider="x", model_id="caps-m",
            display_name="m", modalities=(Modality.CHAT,), source="manual",
            price_source_kind="unknown",
        )))
        client.post("/api/v1/projects", json={
            "id": "caps-app", "name": "App", "contact_email": "a@example.org",
        })
        client.put("/api/v1/projects/caps-app/models", json={"models": [
            {"service_provider_id": "caps-gw", "model_id": "caps-m"},
        ]})
        # Its spend reaches the limit, so the card does not warn about it.
        assert client.get("/api/v1/projects/caps-app").json()["unfactored"] == []
        token = client.post(
            "/api/v1/projects/caps-app/tokens", json={"label": "t"}
        ).json()["token"]
        seen = client.get(
            "/api/v1/capabilities", headers={"Authorization": f"Bearer {token}"}
        ).json()["providers"]
        assert seen and all("caps_price" not in p for p in seen)
    finally:
        core.provider_rows._transport = saved
        client.patch("/api/v1/projects/caps-app", json={"status": "closed"})
        client.delete(path)
