"""Rent: a provider paid by the month, divided over projects (ADR-0011, wave G)."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest

from router_mcp.accounting.cost import CostResult, rented
from router_mcp.accounting.fx import FxRates
from router_mcp.accounting.rent import RentService, divide
from router_mcp.adapters.base import ProviderAdapter
from router_mcp.blobs.store import BlobStore
from router_mcp.domain.errors import BadRequest, NotFound
from router_mcp.domain.messages import RouterRequest, RouterResponse, Usage
from router_mcp.domain.task import Task
from router_mcp.registry.models import RegistryModel
from router_mcp.registry.service import RegistryService
from router_mcp.routing.router import ModelRouter
from router_mcp.storage.database import Database, RequestLogRecord

NOV = datetime(2026, 11, 20, tzinfo=timezone.utc)
DEC = datetime(2026, 12, 23, tzinfo=timezone.utc)


def _units(**units) -> list[dict]:
    return [{"project_id": k, "requests": 1, "units": v} for k, v in units.items()]


@pytest.fixture
async def db(tmp_path):
    db = Database(str(tmp_path / "rent.db"))
    await db.init()
    await db.create_provider_row("gpt", "GPT", "https://g.test/v1", "external")
    await db.put_fx_rate("2026-11-30", 80.0, "manual")
    await db.put_fx_rate("2026-12-20", 90.0, "manual")
    yield db
    await db.close()


async def _ran(db, project, day, *, tokens=None, ms=1000, status="ok", provider="gpt"):
    log_id = await db.log_request(RequestLogRecord(
        external_user_id="u", modality="chat", service_provider_id=provider, model_id="m",
        project_id=project, total_tokens=tokens, latency_ms=ms, status=status,
    ))
    conn = await db._get_conn()
    await conn.execute("UPDATE request_logs SET created_at = ? WHERE id = ?",
                       (f"{day}T12:00:00+00:00", log_id))
    await conn.commit()


def _service(db) -> RentService:
    return RentService(db, FxRates(db, source="off"))


PAY = {"provider_id": "gpt", "name": "ChatGPT", "monthly_cost": 20.0}


# --- the arithmetic -----------------------------------------------------------


def test_the_parts_add_up_to_the_kopeck():
    parts = divide(100.0, _units(a=1, b=1, c=1))
    assert sorted(p["amount_rub"] for p in parts) == [33.33, 33.33, 33.34]
    parts = divide(1600.01, _units(a=7, b=11, c=0, d=13))
    assert sum(round(p["amount_rub"] * 100) for p in parts) == 160001
    assert next(p for p in parts if p["project_id"] == "c")["amount_rub"] == 0
    assert divide(None, _units(a=1))[0]["amount_rub"] is None
    assert divide(50.0, _units(a=0))[0]["amount_rub"] == 0


@pytest.mark.parametrize("cost, source, after", [
    (0.0, "unpriced", "rent"), (0.0, "computed", "rent"), (0.5, "computed", "computed"),
    (0.0, "provider", "provider"), (0.4, "provider_notional", "provider_notional"),
])
def test_only_a_run_nobody_charged_becomes_rent(cost, source, after):
    assert rented(CostResult(cost, source, "per_request")).cost_source == after


# --- a month --------------------------------------------------------------------


async def test_an_open_month_is_divided_by_what_each_took(db):
    rent = _service(db)
    await rent.add(PAY | {"router_share": 0.5, "first_month": "2026-12"}, now=DEC)
    await _ran(db, "one", "2026-12-05", tokens=300)
    await _ran(db, "two", "2026-12-06", tokens=100)
    await _ran(db, None, "2026-12-06", tokens=100)
    await _ran(db, "one", "2026-12-07", tokens=900, status="error")
    await _ran(db, "one", "2026-11-30", tokens=900)
    await _ran(db, "one", "2026-12-07", tokens=900, provider="other")
    month = await rent.describe(now=DEC)
    assert month["month"] == "2026-12" and month["current"]
    (item,) = month["items"]
    assert item["closed_at"] is None and item["amount_rub"] == 900.0 and item["fx_rate"] == 90.0
    assert {p["project_id"]: (p["share"], p["amount_rub"]) for p in item["projects"]} == {
        "one": (0.6, 540.0), "two": (0.2, 180.0), "": (0.2, 180.0),
    }
    assert item["unallocated_rub"] == 0


async def test_pictures_have_no_tokens_and_the_screen_is_told(db):
    rent = _service(db)
    card = await rent.add(PAY, now=DEC)
    await _ran(db, "writer", "2026-12-05", tokens=100, ms=1000)
    await _ran(db, "painter", "2026-12-05", tokens=None, ms=3000)
    (item,) = (await rent.describe(now=DEC))["items"]
    assert item["requests_without_units"] == 1
    assert {p["project_id"]: p["share"] for p in item["projects"]} == {"writer": 1, "painter": 0}
    await rent.change(card["id"], {"basis": "seconds"})
    (item,) = (await rent.describe(now=DEC))["items"]
    assert item["requests_without_units"] == 0
    assert {p["project_id"]: p["share"] for p in item["projects"]} == {"writer": .25, "painter": .75}


async def test_a_month_nobody_used_stays_with_the_owner(db):
    rent = _service(db)
    await rent.add(PAY | {"currency": "RUB", "monthly_cost": 5000}, now=DEC)
    (item,) = (await rent.describe(now=DEC))["items"]
    assert item["projects"] == [] and item["unallocated_rub"] == 5000
    assert item["fx_rate"] is None


# --- the close --------------------------------------------------------------------


async def test_a_finished_month_is_closed_once_and_does_not_move(db):
    rent = _service(db)
    card = await rent.add(PAY | {"first_month": "2026-10"}, now=NOV)
    await _ran(db, "one", "2026-11-10", tokens=100)
    assert await rent.close_due(datetime(2026, 12, 1, 2, tzinfo=timezone.utc)) == [
        (card["id"], "2026-10")
    ]
    assert await rent.close_due(DEC) == [(card["id"], "2026-11")]
    assert await rent.close_due(DEC) == []
    # The price, the use and even the payment's own months change afterwards.
    await rent.change(card["id"], {"monthly_cost": 30.0, "last_month": "2026-11"})
    await _ran(db, "two", "2026-11-11", tokens=100)
    month = await rent.describe("2026-11", now=DEC)
    (item,) = month["items"]
    assert item["closed_at"] and item["monthly_cost"] == 20 and item["amount_rub"] == 1600.0
    assert [(p["project_id"], p["amount_rub"]) for p in item["projects"]] == [("one", 1600.0)]
    assert month["months"] == ["2026-12", "2026-11", "2026-10"]
    assert (await rent.describe(now=DEC))["items"] == []
    # Until the operator asks for it.
    again = await rent.close_again(card["id"], "2026-11", "admin", now=DEC)
    assert again["items"][0]["amount_rub"] == 2400.0
    assert [p["amount_rub"] for p in again["items"][0]["projects"]] == [1200.0, 1200.0]
    with pytest.raises(BadRequest):
        await rent.close_again(card["id"], "2026-12", "admin", now=DEC)
    with pytest.raises(BadRequest):
        await rent.delete(card["id"])


async def test_without_a_dollar_rate_the_month_waits(tmp_path):
    db = Database(str(tmp_path / "norate.db"))
    await db.init()
    await db.create_provider_row("gpt", "GPT", "https://g.test/v1", "external")
    rent = _service(db)
    await rent.add(PAY | {"first_month": "2026-11"}, now=NOV)
    await _ran(db, "one", "2026-11-10", tokens=100)
    assert await rent.close_due(DEC) == []
    (item,) = (await rent.describe("2026-11", now=DEC))["items"]
    assert item["amount_rub"] is None and item["projects"][0]["amount_rub"] is None
    await db.put_fx_rate("2026-12-01", 80.0, "manual")
    assert len(await rent.close_due(DEC)) == 1
    await db.close()


@pytest.mark.parametrize("change, param", [
    ({"provider_id": "nope"}, "provider_id"), ({"name": " "}, "name"),
    ({"monthly_cost": 0}, "monthly_cost"), ({"monthly_cost": float("nan")}, "monthly_cost"),
    ({"currency": "EUR"}, "currency"), ({"basis": "mood"}, "basis"),
    ({"router_share": 0}, "router_share"), ({"router_share": 1.5}, "router_share"),
    ({"first_month": "2026-13"}, "first_month"), ({"last_month": "2020-01"}, "last_month"),
])
async def test_a_payment_is_checked(db, change, param):
    with pytest.raises(BadRequest) as caught:
        await _service(db).add(PAY | change, now=DEC)
    assert caught.value.hint["param"] == param


async def test_a_payment_that_is_not_there(db):
    with pytest.raises(NotFound):
        await _service(db).change(99, {"name": "x"})


# --- the request ---------------------------------------------------------------------


class _Adapter(ProviderAdapter):
    name = "gpt"
    supported_tasks = {Task.TEXT_TO_TEXT}
    on_subscription = True

    def is_configured(self) -> bool:
        return True

    async def generate(self, request, model):
        return RouterResponse(
            task=request.task, provider="gpt", model_id=model.model_id, text="ok",
            usage=Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )


async def test_a_request_to_a_rented_provider_costs_nothing_and_says_why(db, tmp_path):
    await db.upsert_registry_model(RegistryModel(
        service_provider_id="gpt", model_provider="gpt", model_id="m", display_name="m",
        tasks=(Task.TEXT_TO_TEXT,), price_source_kind="unknown",
    ))
    router = ModelRouter(
        db, RegistryService(db, adapters={}), {"gpt": _Adapter()}, BlobStore(str(tmp_path / "b")),
    )
    ask = RouterRequest(Task.TEXT_TO_TEXT, "u", text="hi", model_id="m")
    assert (await router.dispatch(ask)).cost.cost_source == "unpriced"
    rent = _service(db)
    card = await rent.add(PAY)
    cost = (await router.dispatch(ask)).cost
    assert cost.cost_source == "rent" and cost.cost_usd == 0 and cost.cost_rub == 0
    _, totals = await db.get_spend(group_by="model")
    assert totals["rent_requests"] == 1 and totals["unpriced_requests"] == 1
    # A payment that has ended prices nothing.
    await rent.change(card["id"], {"first_month": "2026-01", "last_month": "2026-02"})
    assert (await router.dispatch(ask)).cost.cost_source == "unpriced"


# --- the API and an older database ------------------------------------------------------


def test_the_operator_runs_it_and_a_project_does_not_see_it(client):
    body = {"provider_id": "codex-oauth", "name": "ChatGPT", "monthly_cost": 1500,
            "currency": "RUB", "basis": "seconds"}
    made = client.post("/api/v1/rent/payments", json=body)
    assert made.status_code == 201, made.text
    path = f"/api/v1/rent/payments/{made.json()['id']}"
    try:
        assert made.json()["router_share"] == 1 and made.json()["last_month"] is None
        month = client.get("/api/v1/rent").json()
        assert [i["name"] for i in month["items"]] == ["ChatGPT"]
        assert client.patch(path, json={"router_share": 0.3}).json()["router_share"] == 0.3
        assert client.patch(path, json={}).status_code == 400
        assert client.get("/api/v1/rent?month=soon").status_code == 400
        assert client.post(f"{path}/months/{month['month']}/close").status_code == 400
        plan = client.post("/api/v1/plan", json={
            "task": "text-to-image", "model_id": "gpt-image-2", "provider": "codex-oauth",
            "text": "x",
        })
        assert plan.status_code == 200, plan.text
        client.post("/api/v1/projects", json={"id": "rent-app", "name": "rent-app"})
        token = client.post("/api/v1/projects/rent-app/tokens", json={"label": "t"}).json()["token"]
        headers = {"Authorization": f"Bearer {token}"}
        assert client.get("/api/v1/rent", headers=headers).status_code == 403
    finally:
        assert client.delete(path).status_code == 200
        client.patch("/api/v1/projects/rent-app", json={"status": "closed"})
    assert client.get("/api/v1/rent").json()["items"] == []


async def test_an_older_database_gets_the_columns(tmp_path):
    path = tmp_path / "old.db"
    db = Database(str(path))
    await db.init()
    await db.close()
    raw = sqlite3.connect(path)
    for column in ("period_end", "currency", "allocation_basis", "router_share"):
        raw.execute(f"ALTER TABLE subscriptions DROP COLUMN {column}")
    raw.execute("DROP TABLE rent_closings")
    raw.commit()
    raw.close()
    db = Database(str(path))
    await db.init()
    await db.create_provider_row("gpt", "GPT", "https://g.test/v1", "external")
    assert (await _service(db).add(PAY))["currency"] == "USD"
    await db.close()
