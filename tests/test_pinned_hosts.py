"""A row pinned to hosts the marketplace no longer has. No network.

The scenario is from the production log. `z-ai/glm-5.3-flash` was pinned to
`gmicloud/fp8`, `novita/fp8`, `morph/fp8` and `phala/fp8`. GMICloud and Phala
answered for the last time on 2026-11-20, Morph on 2026-11-30, and from then on
Novita took every request and refused 245 of 834 with 429. The catalog went on
listing the model, so nothing in the registry changed; the failure alarm was
the first sign. The check here asks who serves the model after every sync and
says so once, in the overview, in the model card and in a message.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from router_mcp.adapters.base import ProviderAdapter
from router_mcp.adapters.openrouter import OpenRouterAdapter
from router_mcp.domain.errors import ProviderUnavailable
from router_mcp.domain.messages import RouterRequest, RouterResponse, Usage
from router_mcp.domain.modality import Modality
from router_mcp.domain.task import Task
from router_mcp.notify.service import PINS_LOST, Notifier
from router_mcp.registry import pins
from router_mcp.registry.models import RegistryModel
from router_mcp.registry.service import RegistryService
from router_mcp.runtime import get_core
from router_mcp.storage.database import Database

PINNED = {"only": ["gmicloud/fp8", "novita/fp8", "morph/fp8", "phala/fp8"]}
# What OpenRouter listed on 2026-12-01, cut to the hosts that matter here.
LIVE = ["relace/fp4", "Relace", "novita/fp8", "Novita", "fireworks", "Fireworks", "z-ai/fp8", "Z.AI"]


# --- the comparison -----------------------------------------------------------


def test_the_incident_one_host_of_four_is_left():
    state = pins.check("openrouter", "z-ai/glm-5.3-flash", PINNED, LIVE, "t")
    assert state.missing == ("gmicloud/fp8", "morph/fp8", "phala/fp8")
    assert state.left == ("novita/fp8",)
    assert state.only_total == 4
    assert state.broken


def test_a_host_is_matched_by_tag_or_by_bare_slug_whatever_the_case():
    routing = {"only": ["Novita", "FIREWORKS", "z-ai/fp8"]}
    state = pins.check("openrouter", "m", routing, LIVE, "t")
    assert state.missing == () and not state.broken
    assert state.left == ("Novita", "FIREWORKS", "z-ai/fp8")


def test_another_variant_of_a_listed_host_is_still_missing():
    # novita/fp8 is served, novita/fp4 is not: the pin names a quantization.
    state = pins.check("openrouter", "m", {"only": ["novita/fp4"]}, LIVE, "t")
    assert state.missing == ("novita/fp4",)
    assert state.left == ()


def test_order_alone_has_no_remaining_count():
    # Without `only` OpenRouter falls through to any host, so «осталось N» would
    # be a number about nothing.
    state = pins.check("openrouter", "m", {"order": ["morph/fp8", "novita/fp8"]}, LIVE, "t")
    assert state.missing == ("morph/fp8",)
    assert state.left is None and state.only_total == 0


def test_ignore_and_the_other_keys_name_no_pinned_host():
    routing = {"ignore": ["morph/fp8"], "quantizations": ["fp8"], "sort": "price"}
    assert pins.pinned_hosts(routing) == ()


# --- the adapter --------------------------------------------------------------

BASE = "https://openrouter.test/api/v1"


def _openrouter(answer: httpx.Response, key: str | None = "sk-test"):
    calls: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return answer

    adapter = OpenRouterAdapter(api_key=key, base_url=BASE, retries=0)
    adapter._client = httpx.AsyncClient(base_url=BASE, transport=httpx.MockTransport(handle))
    return adapter, calls


@pytest.mark.asyncio
async def test_openrouter_lists_tags_and_names_from_the_endpoints_call():
    adapter, calls = _openrouter(httpx.Response(200, json={"data": {
        "id": "z-ai/glm-5.3-flash",
        "endpoints": [
            {"provider_name": "Novita", "tag": "novita/fp8", "status": 0},
            {"provider_name": "Fireworks", "tag": "fireworks", "status": 0},
            "garbage",
        ],
    }}))
    hosts = await adapter.list_model_hosts("z-ai/glm-5.3-flash")
    assert hosts == ["novita/fp8", "Novita", "fireworks", "Fireworks"]
    assert calls[0].url.path == "/api/v1/models/z-ai/glm-5.3-flash/endpoints"


@pytest.mark.asyncio
async def test_an_answer_without_an_endpoint_list_is_not_an_empty_list():
    adapter, _ = _openrouter(httpx.Response(200, json={"data": {"id": "x"}}))
    with pytest.raises(ProviderUnavailable):
        await adapter.list_model_hosts("x/y")


@pytest.mark.asyncio
async def test_without_a_key_openrouter_is_not_asked():
    adapter, calls = _openrouter(httpx.Response(200, json={}), key=None)
    assert await adapter.list_model_hosts("x/y") is None
    assert calls == []


# --- the registry -------------------------------------------------------------


class Market(ProviderAdapter):
    """A marketplace whose catalog and host list the test controls."""

    name = "openrouter"
    supported_tasks = {Task.TEXT_TO_TEXT}

    def __init__(self, hosts: list[str] | None) -> None:
        self.hosts = hosts
        self.fail = False
        self.asked: list[str] = []

    def is_configured(self) -> bool:
        return True

    async def list_catalog(self):
        return None  # the catalog is beside the point: the model is still listed

    async def list_model_hosts(self, model_id: str):
        self.asked.append(model_id)
        if self.fail:
            raise ProviderUnavailable("timeout")
        return self.hosts

    async def generate(self, request: RouterRequest, model: RegistryModel) -> RouterResponse:
        return RouterResponse(
            task=Task.TEXT_TO_TEXT, provider=self.name, model_id=model.model_id, usage=Usage()
        )


def _row(model_id: str = "z-ai/glm-5.3-flash", **kw) -> RegistryModel:
    base = dict(
        service_provider_id="openrouter", model_provider="z-ai", model_id=model_id,
        display_name=model_id, modalities=(Modality.CHAT,), source="manual",
    )
    base.update(kw)
    return RegistryModel(**base)


async def _pin(db: Database, model_id: str, routing: dict) -> None:
    import json

    await db.update_registry_model(
        "openrouter", model_id, {"provider_routing": json.dumps(routing)}
    )


@pytest.fixture
async def setup(tmp_path):
    db = Database(str(tmp_path / "pins.db"))
    await db.init()
    await db.upsert_service_provider("openrouter", "OpenRouter", "openrouter", None, enabled=True)
    await db.upsert_registry_model(_row())
    await db.upsert_registry_model(_row("openai/unpinned"))
    await _pin(db, "z-ai/glm-5.3-flash", PINNED)
    market = Market(["gmicloud/fp8", "novita/fp8", "morph/fp8", "phala/fp8"])
    registry = RegistryService(db, adapters={"openrouter": market})
    told: list[pins.PinState] = []
    registry.on_pins_lost(told.append)
    try:
        yield db, market, registry, told
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_a_sync_asks_only_about_pinned_rows_and_finds_them_whole(setup):
    _db, market, registry, told = setup
    await registry.sync_all(force=True)
    assert market.asked == ["z-ai/glm-5.3-flash"]
    assert registry.broken_pins() == [] and told == []
    assert registry.pin_state("openrouter", "z-ai/glm-5.3-flash").missing == ()
    assert registry.pin_state("openrouter", "openai/unpinned") is None


@pytest.mark.asyncio
async def test_a_lost_host_is_told_once_and_again_only_when_another_goes(setup):
    _db, market, registry, told = setup
    await registry.sync_all(force=True)

    market.hosts = ["novita/fp8", "morph/fp8"]
    await registry.sync_all(force=True)
    assert [s.missing for s in told] == [("gmicloud/fp8", "phala/fp8")]

    # Half an hour later the list is just as short: the same news, no message.
    await registry.sync_all(force=True)
    assert len(told) == 1

    market.hosts = ["novita/fp8"]
    await registry.sync_provider("openrouter")
    assert len(told) == 2
    assert told[1].missing == ("gmicloud/fp8", "morph/fp8", "phala/fp8")
    assert told[1].left == ("novita/fp8",)
    assert [s.model_id for s in registry.broken_pins()] == ["z-ai/glm-5.3-flash"]


@pytest.mark.asyncio
async def test_a_failed_fetch_keeps_the_last_finding(setup):
    _db, market, registry, told = setup
    market.hosts = ["novita/fp8"]
    await registry.sync_all(force=True)
    assert len(told) == 1

    market.fail = True
    await registry.sync_all(force=True)
    assert registry.pin_state("openrouter", "z-ai/glm-5.3-flash").left == ("novita/fp8",)
    assert len(told) == 1


@pytest.mark.asyncio
async def test_a_host_that_came_back_clears_the_line_and_can_be_lost_again(setup):
    _db, market, registry, told = setup
    market.hosts = ["novita/fp8"]
    await registry.sync_all(force=True)
    market.hosts = ["gmicloud/fp8", "novita/fp8", "morph/fp8", "phala/fp8"]
    await registry.sync_all(force=True)
    assert registry.broken_pins() == []
    market.hosts = ["novita/fp8"]
    await registry.sync_all(force=True)
    assert len(told) == 2


@pytest.mark.asyncio
async def test_unpinning_or_retiring_the_row_drops_its_finding(setup):
    db, market, registry, _told = setup
    market.hosts = ["novita/fp8"]
    await registry.sync_all(force=True)
    assert registry.broken_pins()

    await _pin(db, "z-ai/glm-5.3-flash", {})
    await registry.sync_all(force=True)
    assert registry.broken_pins() == []

    await _pin(db, "z-ai/glm-5.3-flash", PINNED)
    await registry.sync_all(force=True)
    assert registry.broken_pins()
    await db.deprecate_registry_model("openrouter", "z-ai/glm-5.3-flash")
    await registry.sync_all(force=True)
    assert registry.broken_pins() == []


@pytest.mark.asyncio
async def test_a_console_edit_is_checked_without_a_message(setup):
    db, market, registry, told = setup
    market.hosts = ["novita/fp8"]
    row = await db.get_registry_model("openrouter", "z-ai/glm-5.3-flash")
    state = await registry.check_pin(row)
    assert state.missing == ("gmicloud/fp8", "morph/fp8", "phala/fp8")
    assert told == []
    # And the sync that follows does not repeat what the console already showed.
    await registry.sync_all(force=True)
    assert told == []


# --- the message --------------------------------------------------------------


class Capture:
    name = "capture"

    def __init__(self) -> None:
        self.sent: list[tuple[str, list[str]]] = []

    def describe(self):
        return {"name": self.name, "targets": 1, "detail": "тест"}

    async def send(self, subject: str, lines: list[str]) -> None:
        self.sent.append((subject, lines))

    async def close(self) -> None:
        return None


async def _flush(notifier: Notifier) -> None:
    if notifier._tasks:
        await asyncio.gather(*list(notifier._tasks))


@pytest.mark.asyncio
async def test_the_message_names_the_model_the_lost_hosts_and_what_is_left():
    cap = Capture()
    notifier = Notifier([cap], base_url="https://mr.test/", service_name="model-router")
    notifier.pins_lost(pins.check("openrouter", "z-ai/glm-5.3-flash", PINNED, LIVE, "t"))
    await _flush(notifier)

    subject, lines = cap.sent[0]
    assert subject == "[model-router] pinned_hosts_gone · openrouter · z-ai/glm-5.3-flash"
    assert lines[0] == "⚠️ model-router: pinned_hosts_gone"
    assert lines[1] == "openrouter · z-ai/glm-5.3-flash"
    assert "gmicloud/fp8, morph/fp8, phala/fp8" in lines[2]
    assert "1 из 4: novita/fp8" in lines[3]
    assert lines[4].endswith("https://mr.test/models")

    recent = notifier.describe()["recent"][0]
    assert (recent["code"], recent["outcome"], recent["log_id"]) == (PINS_LOST, "sent", None)
    assert recent["model_id"] == "z-ai/glm-5.3-flash"


@pytest.mark.asyncio
async def test_no_host_left_says_requests_will_not_pass():
    cap = Capture()
    notifier = Notifier([cap])
    notifier.pins_lost(pins.check("openrouter", "m", {"only": ["morph/fp8"]}, LIVE, "t"))
    await _flush(notifier)
    assert "не осталось ни одного" in cap.sent[0][1][3]


@pytest.mark.asyncio
async def test_the_code_can_be_muted_like_any_other():
    cap = Capture()
    notifier = Notifier([cap], muted_codes={PINS_LOST})
    notifier.pins_lost(pins.check("openrouter", "m", PINNED, LIVE, "t"))
    await _flush(notifier)
    assert cap.sent == []
    assert notifier.describe()["recent"][0]["outcome"] == "muted_code"


# --- the console --------------------------------------------------------------


def test_the_card_and_the_overview_show_a_broken_pin(client, monkeypatch):
    """Saving a list is checked on the spot, so a misspelt tag shows in the card
    that was just saved; the overview carries the same finding as a line of work."""
    adapter = get_core().adapters["openrouter"]

    async def hosts(model_id: str):
        return ["novita/fp8", "Novita"]

    monkeypatch.setattr(adapter, "list_model_hosts", hosts, raising=False)
    client.post(
        "/api/v1/registry/models",
        json={"service_provider_id": "openrouter", "model_id": "demo/lost-hosts",
              "modalities": ["chat"]},
    )
    url = "/api/v1/registry/models/openrouter/demo/lost-hosts"
    try:
        patched = client.patch(url, json={"provider_routing": {
            "only": ["novita/fp8", "morph/fp8"],
        }})
        assert patched.status_code == 200, patched.text
        check = patched.json()["routing_check"]
        assert check["missing"] == ["morph/fp8"]
        assert check["left"] == ["novita/fp8"] and check["only_total"] == 2

        listed = client.get("/api/v1/registry/models?search=lost-hosts").json()["items"]
        assert listed[0]["routing_check"]["missing"] == ["morph/fp8"]

        work = client.get("/api/v1/health/summary").json()["work"]
        line = next(w for w in work if "demo/lost-hosts" in w["text"])
        assert "morph/fp8" in line["text"] and "1 из 2" in line["text"]
        assert line["href"] == "/models"
    finally:
        cleared = client.patch(url, json={"provider_routing": {}})
        assert "routing_check" not in cleared.json()
        work = client.get("/api/v1/health/summary").json()["work"]
        assert not any("demo/lost-hosts" in w["text"] for w in work)
