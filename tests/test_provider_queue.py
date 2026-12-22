"""The owner of a server goes first (ADR-0011, wave F).

The queue alone, where its promises are about counting; the router, where a
busy provider becomes an answer or a substitution; the adapter, where the
server is asked how it is and told who we are; and the row in the console.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from router_mcp.adapters.openai_compat import OpenAICompatAdapter
from router_mcp.blobs.store import BlobStore
from router_mcp.domain.errors import ProviderBusy
from router_mcp.domain.messages import FallbackPolicy, RouterRequest, RouterResponse, Usage
from router_mcp.domain.task import Task
from router_mcp.registry.service import RegistryService
from router_mcp.routing.queue import ProviderQueue
from router_mcp.routing.router import ModelRouter
from router_mcp.runtime import get_core
from router_mcp.storage.database import Database
from tests.test_openai_compat import FakeServer, _chat, _row
from tests.test_projects import ScriptedAdapter, _model


class Server:
    """Says how many of its own requests wait: the next number each time, the
    last one from then on."""

    def __init__(self, *waiting: int | None) -> None:
        self.answers = list(waiting) or [None]
        self.asked = 0

    async def requests_waiting(self) -> int | None:
        self.asked += 1
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


class Runs:
    """Runs that hold their slot until told to finish."""

    def __init__(self, queue: ProviderQueue, server: Server | None = None) -> None:
        self.queue, self.server = queue, server or Server()
        self.entered: list[int] = []
        self.gates: dict[int, asyncio.Event] = {}

    def start(self, number: int) -> asyncio.Task:
        self.gates[number] = asyncio.Event()

        async def run():
            async with self.queue.slot("srv", self.server):
                self.entered.append(number)
                await self.gates[number].wait()

        return asyncio.create_task(run())


# --- counting -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_no_more_than_the_cap_and_in_the_order_they_came():
    queue = ProviderQueue()
    queue.configure("srv", 2)
    runs = Runs(queue)
    tasks = [runs.start(n) for n in range(5)]
    await _settle()
    assert runs.entered == [0, 1] and queue.load("srv") == {"in_flight": 2, "waiting": 3}
    for n in range(5):
        runs.gates[n].set()
        await _settle()
    await asyncio.gather(*tasks)
    assert runs.entered == [0, 1, 2, 3, 4]
    assert queue.load("srv") == {"in_flight": 0, "waiting": 0}


@pytest.mark.asyncio
async def test_a_provider_nobody_capped_never_waits():
    runs = Runs(ProviderQueue())
    tasks = [runs.start(n) for n in range(50)]
    await _settle()
    assert len(runs.entered) == 50
    for gate in runs.gates.values():
        gate.set()
    await asyncio.gather(*tasks)


@pytest.mark.asyncio
async def test_who_did_not_get_a_slot_in_time_is_told_when_to_come_back():
    queue = ProviderQueue()
    queue.configure("srv", 1, 0.02)
    runs = Runs(queue)
    first = runs.start(0)
    await _settle()
    with pytest.raises(ProviderBusy) as busy:
        async with queue.slot("srv", Server()):
            raise AssertionError("there was no slot")
    error = busy.value
    assert (error.code, error.http_status, error.retriable) == ("provider_busy", 503, True)
    assert error.retry_after_s >= 1
    assert queue.load("srv") == {"in_flight": 1, "waiting": 0}
    runs.gates[0].set()
    await first


@pytest.mark.asyncio
async def test_a_cancelled_run_loses_neither_its_slot_nor_its_place():
    """Cancelled in line, cancelled while running, and cancelled in the same
    turn of the loop in which the slot was handed over."""
    queue = ProviderQueue()
    queue.configure("srv", 1)
    runs = Runs(queue)
    tasks = [runs.start(n) for n in range(4)]
    await _settle()
    tasks[1].cancel()                 # in line
    await _settle()
    assert queue.load("srv") == {"in_flight": 1, "waiting": 2}
    tasks[0].cancel()                 # running: 2 takes over
    await _settle()
    assert runs.entered == [0, 2]
    runs.gates[2].set()
    await asyncio.sleep(0)            # 2 leaves and hands its slot to 3 ...
    tasks[3].cancel()                 # ... which is gone before it can use it
    await asyncio.gather(*tasks, return_exceptions=True)
    assert queue.load("srv") == {"in_flight": 0, "waiting": 0}


@pytest.mark.asyncio
async def test_a_raised_cap_moves_the_line_and_a_lowered_one_waits_its_turn():
    queue = ProviderQueue()
    queue.configure("srv", 1)
    runs = Runs(queue)
    tasks = [runs.start(n) for n in range(4)]
    await _settle()
    queue.configure("srv", 3)
    await _settle()
    assert runs.entered == [0, 1, 2]
    queue.configure("srv", 1)
    runs.gates[0].set()
    await _settle()
    assert queue.load("srv") == {"in_flight": 2, "waiting": 1}
    queue.configure("srv")            # the connection was deleted
    await _settle()
    assert runs.entered == [0, 1, 2, 3]
    for gate in runs.gates.values():
        gate.set()
    await asyncio.gather(*tasks)


# --- the owner's own queue --------------------------------------------------------


@pytest.mark.asyncio
async def test_the_router_holds_back_while_the_owner_waits():
    queue = ProviderQueue(probe_every_s=0.001)
    server = Server(3, 1, 0)
    async with queue.slot("srv", server) as waited:
        assert waited is not None
    assert server.asked == 3


@pytest.mark.asyncio
async def test_an_owner_who_stays_busy_makes_the_provider_busy():
    queue = ProviderQueue(probe_every_s=0.001)
    queue.configure("srv", 1, 0.02)
    with pytest.raises(ProviderBusy):
        async with queue.slot("srv", Server(4)):
            raise AssertionError("sent past the owner")
    assert queue.load("srv") == {"in_flight": 0, "waiting": 0}


METRICS = """# HELP vllm:num_requests_waiting Number of requests waiting to be processed.
# TYPE vllm:num_requests_waiting gauge
vllm:num_requests_running{engine="0",model_name="qwen"} 8.0
vllm:num_requests_waiting{engine="0",model_name="qwen"} 2.0
vllm:num_requests_waiting{engine="1",model_name="qwen"} 1.0
vllm:num_requests_waiting_by_reason{engine="0",model_name="qwen",reason="capacity"} 2.0
"""


@pytest.mark.asyncio
async def test_the_probe_reads_vllm_and_a_silent_server_goes_ahead():
    answers = {"text": METRICS, "status": 200}
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if answers["status"] == 0:
            raise httpx.ConnectError("refused")
        return httpx.Response(answers["status"], text=answers["text"])

    adapter = OpenAICompatAdapter(
        "srv", "http://srv.test:8000/v1", perimeter="internal", load_probe="vllm",
        transport=httpx.MockTransport(handler),
    )
    assert await adapter.requests_waiting() == 3
    assert seen == ["http://srv.test:8000/metrics"]
    answers["text"] = METRICS.replace(" 2.0", " 0.0").replace(" 1.0", " 0.0")
    assert await adapter.requests_waiting() == 0
    for broken in ({"text": "nothing here"}, {"status": 404}, {"status": 0},
                   {"status": 200, "text": "vllm:num_requests_waiting NaN"}):
        answers.update(broken)
        assert await adapter.requests_waiting() is None, broken
    adapter.load_probe = "none"
    seen.clear()
    assert await adapter.requests_waiting() is None and seen == []
    await adapter.close()


@pytest.mark.asyncio
async def test_the_priority_is_the_rows_and_no_caller_outranks_it():
    server = FakeServer()
    adapter = OpenAICompatAdapter(
        "srv", "http://srv.test/v1", perimeter="internal", retries=0, priority=10,
        transport=server.transport,
    )
    row = _row(extra_params=("priority",), default_params={"priority": 5})
    await adapter.generate(_chat(params={"priority": -100}), row)
    assert server.bodies[-1]["priority"] == 10
    adapter.priority = None
    await adapter.generate(_chat(), _row())
    assert "priority" not in server.bodies[-1]
    await adapter.close()


# --- through the router --------------------------------------------------------------


class SlowAdapter(ScriptedAdapter):
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.gate = asyncio.Event()
        self.together = self.most = 0

    async def generate(self, request: RouterRequest, model) -> RouterResponse:
        self.together += 1
        self.most = max(self.most, self.together)
        try:
            await self.gate.wait()
            return await super().generate(request, model)
        finally:
            self.together -= 1


async def _stage(tmp_path, timeout_s: float):
    db = Database(str(tmp_path / "q.db"))
    await db.init()
    adapters = {"srv": SlowAdapter("srv"), "other": ScriptedAdapter("other")}
    for provider in adapters:
        await db.upsert_service_provider(provider, provider, provider, None, enabled=True)
    for model in (_model("a", 1e-7, "srv"), _model("b", 1.1e-7, "srv"), _model("c", 4e-7, "other")):
        await db.upsert_registry_model(model)
    queue = ProviderQueue()
    queue.configure("srv", 1, timeout_s)
    router = ModelRouter(
        db, RegistryService(db, adapters={}), dict(adapters), BlobStore(str(tmp_path / "b")),
        queue=queue,
    )
    return db, router, adapters, queue


@pytest.mark.asyncio
async def test_a_wait_is_seen_in_the_steps_and_the_cap_holds(tmp_path):
    db, router, adapters, _queue = await _stage(tmp_path, 10)
    try:
        runs = [asyncio.create_task(router.dispatch(_chat(model_id="a"))) for _ in range(3)]
        while _queue.load("srv")["waiting"] < 2:
            await asyncio.sleep(0.001)
        adapters["srv"].gate.set()
        results = await asyncio.gather(*runs)
        assert adapters["srv"].most == 1
        waited = [r for r in results if any(s["kind"] == "queue" for s in r.steps)]
        assert len(waited) == 2
        assert sum("queued_ms" in s for r in results for s in r.steps) == 2
        assert all(s["queued_ms"] >= 0 for r in waited for s in r.steps if s["kind"] == "attempt")
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_who_waited_uses_the_connection_as_it_is_now(tmp_path):
    """The row was edited while a request stood in line: its adapter was
    replaced, and the one the request was planned with is closed."""
    db, router, adapters, queue = await _stage(tmp_path, 10)
    try:
        first = asyncio.create_task(router.dispatch(_chat(model_id="a")))
        second = asyncio.create_task(router.dispatch(_chat(model_id="a")))
        while queue.load("srv")["waiting"] < 1:
            await asyncio.sleep(0.001)
        router._adapters["srv"] = fresh = ScriptedAdapter("srv")
        adapters["srv"].gate.set()
        await asyncio.gather(first, second)
        assert adapters["srv"].calls == ["a"] and fresh.calls == ["a"]
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_busy_is_a_logged_failure_or_a_substitution_on_another_provider(tmp_path):
    db, router, adapters, queue = await _stage(tmp_path, 0.02)
    try:
        first = asyncio.create_task(router.dispatch(_chat(model_id="a")))
        while not adapters["srv"].together:
            await asyncio.sleep(0.001)
        with pytest.raises(ProviderBusy) as busy:
            await router.dispatch(_chat(model_id="a"))
        row = await db.get_request_log(busy.value.log_id)
        assert (row["status"], row["error_code"], row["cost_usd"]) == ("error", "provider_busy", 0)

        # `b` is nearer in price and stands in the same line: not tried.
        result = await router.dispatch(_chat(
            model_id="a", fallback=FallbackPolicy(policy="same", max_steps=2, scope="any")))
        assert result.response.model_id == "c" and "ProviderBusy" in result.fallback_reason
        assert adapters["srv"].calls == [] and queue.load("srv") == {"in_flight": 1, "waiting": 0}
        adapters["srv"].gate.set()
        await first
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_a_deployed_database_gets_rows_without_a_cap(tmp_path):
    db = Database(str(tmp_path / "old.db"))
    await db.init()
    conn = await db._get_conn()
    for column in ("max_concurrency", "queue_timeout_s", "load_probe", "priority"):
        await conn.execute(f"ALTER TABLE service_providers DROP COLUMN {column}")
    await conn.execute(
        "INSERT INTO service_providers (id, display_name, adapter, created_at) "
        "VALUES ('old', 'Old', 'openai-compat', '2026-01-01')")
    await conn.commit()
    await db.init()
    row = await db.get_service_provider("old")
    assert (row.max_concurrency, row.queue_timeout_s, row.load_probe, row.priority) == (
        None, None, "none", None)
    await db.close()


# --- the row in the console -----------------------------------------------------------


def test_the_settings_are_typed_on_the_connection(client):
    core = get_core()
    server = FakeServer([{"id": "q-model"}])
    saved, core.provider_rows._transport = core.provider_rows._transport, server.transport
    path = "/api/v1/registry/providers/q-srv"
    try:
        made = client.post("/api/v1/registry/providers", json={
            "id": "q-srv", "display_name": "S", "base_url": "http://q.test/v1",
            "perimeter": "internal", "max_concurrency": 2, "load_probe": "vllm", "priority": 10,
        })
        assert made.status_code == 201, made.text
        assert (made.json()["max_concurrency"], made.json()["priority"]) == (2, 10)

        # A cap is changed under load: the adapter that is serving stays.
        adapter = core.adapters["q-srv"]
        patched = client.patch(path, json={
            "max_concurrency": 1, "queue_timeout_s": 0, "load_probe": "none", "priority": None})
        assert patched.status_code == 200 and "sync" not in patched.json()
        assert core.adapters["q-srv"] is adapter
        assert (adapter.load_probe, adapter.priority) == ("none", None)
        assert core.queue._lanes["q-srv"].limit == 1

        for bad in ({"max_concurrency": 0}, {"max_concurrency": 1.5}, {"queue_timeout_s": 999},
                    {"load_probe": "guess"}, {"priority": 2**31}):
            assert client.patch(path, json=bad).status_code in (400, 422), bad

        # Full, and no waiting allowed: the envelope and the header say when.
        core.queue._lanes["q-srv"].in_flight = 1
        body = {"text": "hi", "model_id": "q-model", "external_user_id": "q"}
        busy = client.post("/api/v1/chat", json=body)
        assert busy.status_code == 503 and busy.json()["error"]["code"] == "provider_busy"
        assert int(busy.headers["retry-after"]) >= 1
        shown = client.get("/api/v1/capabilities").json()["providers"]
        row = next(p for p in shown if p["id"] == "q-srv")
        assert row["load"] == {"in_flight": 1, "waiting": 0} and row["max_concurrency"] == 1
        core.queue._lanes["q-srv"].in_flight = 0
        assert client.post("/api/v1/chat", json=body).status_code == 200

        client.post("/api/v1/projects", json={"id": "q-proj", "name": "Q"})
        client.put("/api/v1/projects/q-proj/models", json={
            "models": [{"service_provider_id": "q-srv", "model_id": "q-model"}]})
        token = client.post("/api/v1/projects/q-proj/tokens", json={}).json()["token"]
        seen = client.get("/api/v1/capabilities", headers={"Authorization": f"Bearer {token}"})
        assert not {"load", "max_concurrency", "priority"} & set(seen.json()["providers"][0])
        client.patch("/api/v1/projects/q-proj", json={"status": "closed"})
    finally:
        core.provider_rows._transport = saved
        client.delete(path)
