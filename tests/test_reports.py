"""The daily and weekly summary a project's contact gets by mail (55)."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone

import pytest

from router_mcp.notify.email import EmailChannel
from router_mcp.notify.service import Notifier
from router_mcp.projects.limits import LimitWatch
from router_mcp.projects.reports import MAX_ATTEMPTS, ReportService, last_period
from router_mcp.storage.database import Database
from tests.test_limits import Mailbox

# A Tuesday, after the hour letters go out.
NOW = datetime(2026, 12, 22, 7, 0, tzinfo=timezone.utc)


def test_the_period_is_the_last_finished_one_and_waits_for_the_morning():
    day = last_period("day", NOW)
    assert (day.first_day, day.last_day) == (date(2026, 12, 21), date(2026, 12, 21))
    assert (day.start, day.end) == ("2026-12-21T00:00:00+00:00", "2026-12-22T00:00:00+00:00")
    # Before 06:00 UTC yesterday's letter is not due yet.
    assert last_period("day", NOW.replace(hour=5)).first_day == date(2026, 12, 20)

    week = last_period("week", NOW)
    assert (week.first_day, week.last_day) == (date(2026, 12, 14), date(2026, 12, 20))
    monday = datetime(2026, 12, 21, 5, 59, tzinfo=timezone.utc)
    assert last_period("week", monday).first_day == date(2026, 12, 7)
    assert last_period("week", monday + timedelta(minutes=1)).first_day == date(2026, 12, 14)


class Failing(Mailbox):
    def factory(self, host, port, timeout=None):
        raise OSError("no route")


async def _service(tmp_path, box, rows=(), **fields):
    path = str(tmp_path / "reports.db")
    db = Database(path)
    await db.init()
    fields.setdefault("report_every", "day")
    fields.setdefault("contact_email", "team@example.org")
    await db.create_project("digest", "Сводки", **fields)
    raw = sqlite3.connect(path)
    with raw:
        raw.execute("UPDATE projects SET created_at = '2026-12-01T00:00:00+00:00'")
        for created, model, status, source, rub, tokens, code in rows:
            raw.execute(
                "INSERT INTO request_logs (external_user_id, modality, status, cost_usd, "
                "cost_rub, cost_source, total_tokens, model_id, error_code, project_id, "
                "created_at) VALUES ('u', 'chat', ?, 0, ?, ?, ?, ?, ?, 'digest', ?)",
                (status, rub, source, tokens, model, code, created),
            )
    raw.close()
    mailer = EmailChannel([], host="smtp.example.org", starttls=False, smtp_factory=box.factory)
    notifier = Notifier([], mailer=mailer, service_name="router", base_url="https://r.test")
    return db, ReportService(db, LimitWatch(db, notifier), notifier)


ROWS = (
    ("2026-12-20T23:59:59+00:00", "early", "ok", "computed", 900.0, 1, None),
    ("2026-12-21T00:00:00+00:00", "big", "ok", "computed", 10.0, 1000, None),
    ("2026-12-21T12:00:00+00:00", "big", "ok", "provider", 2.5, 500, None),
    # An answer cut short was still paid for.
    ("2026-12-21T12:00:00+00:00", "big", "error", "provider", 1.0, 50, "response_truncated"),
    ("2026-12-21T13:00:00+00:00", "gpt", "ok", "unpriced", None, 70, None),
    # What a subscription run would have cost is not money.
    ("2026-12-21T13:00:00+00:00", "claude", "ok", "provider_notional", 777.0, 5, None),
    ("2026-12-21T14:00:00+00:00", None, "error", "computed", None, None, "limit_exceeded"),
    ("2026-12-21T15:00:00+00:00", "big", "running", "computed", 0.0, None, None),
    ("2026-12-22T00:00:00+00:00", "late", "ok", "computed", 900.0, 1, None),
)


@pytest.mark.asyncio
async def test_the_letter_counts_the_day_and_goes_once(tmp_path):
    box = Mailbox()
    db, reports = await _service(tmp_path, box, ROWS, limit_rub=5000.0)
    assert await reports.send_due(NOW) == ["digest"]
    ((to, subject, body),) = box.sent
    assert to == "team@example.org" and "21.12.2026" in subject
    assert "Запросов: 6, из них с ошибкой: 2." in body
    assert "Токенов: 1 625." in body and "Расход: 13,50 ₽" in body
    assert "Без стоимости: 2." in body
    assert "- big: запросов: 3, ошибок: 1, токенов: 1 550, 13,50 ₽" in body
    assert "модель не выбрана" in body and "- limit_exceeded: 1" in body
    assert "early" not in body and "late" not in body and "777" not in body
    assert "из 5 000,00 ₽" in body
    assert "r.test" not in body
    # The timer comes back every ten minutes, and after a restart too.
    assert await reports.send_due(NOW + timedelta(minutes=10)) == []
    assert await reports.send_due(NOW + timedelta(days=1)) == ["digest"]
    await db.close()


@pytest.mark.asyncio
async def test_a_letter_that_did_not_go_is_retried_and_then_left(tmp_path):
    db, reports = await _service(tmp_path, Failing(), ROWS)
    for hour in range(8):
        assert await reports.send_due(NOW + timedelta(hours=hour)) == []
    last = await db.last_project_report("digest")
    assert last["attempts"] == MAX_ATTEMPTS and last["sent_at"] is None
    assert "no route" in last["error"]
    # Not before an hour has passed.
    assert await reports.send_due(NOW + timedelta(days=1)) == []
    assert await reports.send_due(NOW + timedelta(days=1, minutes=10)) == []
    assert (await db.last_project_report("digest"))["attempts"] == 1
    await db.close()


@pytest.mark.asyncio
async def test_silence_is_reported_for_a_live_project_only(tmp_path):
    box = Mailbox()
    db, reports = await _service(tmp_path, box, report_every="week")
    assert await reports.send_due(NOW) == ["digest"]
    assert "Запросов не было." in box.sent[0][2] and "14.12.2026–20.12.2026" in box.sent[0][1]
    await db.update_project("digest", {"status": "suspended"})
    assert await reports.send_due(NOW + timedelta(days=7)) == []
    await db.close()


@pytest.mark.asyncio
async def test_nobody_gets_a_letter_they_did_not_ask_for(tmp_path):
    box = Mailbox()
    db, reports = await _service(tmp_path, box, ROWS, report_every="")
    assert await reports.send_due(NOW) == []
    await db.update_project("digest", {"report_every": "day", "contact_email": None})
    assert await reports.send_due(NOW) == []
    # A project younger than the period has nothing to be told about it.
    await db.create_project("new", "N", contact_email="n@example.org", report_every="day")
    assert await reports.send_due(datetime(2026, 1, 2, 7, tzinfo=timezone.utc)) == []
    assert box.sent == []
    await db.close()


def test_the_card_takes_the_pace_and_names_the_models_of_v1(client):
    made = client.post("/api/v1/projects", json={"id": "paced", "name": "P"}).json()
    assert made["project"]["report_every"] is None and made["openai_models"] == []
    assert made["report"] == {"letters": False, "last": None}
    url = "/api/v1/projects/paced"
    card = client.patch(url, json={"report_every": "week"}).json()
    assert card["project"]["report_every"] == "week"
    assert client.patch(url, json={"report_every": "hour"}).status_code == 400
    assert client.patch(url, json={"report_every": None}).json()["project"]["report_every"] is None

    models = client.get("/api/v1/registry/models?state=active").json()["items"]
    chat = next(m for m in models if "text-to-text" in m["tasks"])
    pair = {"service_provider_id": chat["service_provider"], "model_id": chat["model_id"]}
    card = client.put(f"{url}/models", json={"models": [pair]}).json()
    token = client.post(f"{url}/tokens", json={}).json()["token"]
    listed = client.get("/v1/models", headers={"Authorization": f"Bearer {token}"}).json()
    assert card["openai_models"] == [m["id"] for m in listed["data"]] == [chat["model_id"]]
