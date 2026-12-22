"""Requests of a project and the letters that answer them (ADR-0011, wave E).

Through the real app with real tokens: what a project may ask, what only the
operator may decide, and that a decision and the grant it changes are one fact.
"""

from __future__ import annotations

import asyncio
import itertools
from datetime import datetime, timezone

import pytest

from router_mcp.notify.service import Notifier
from router_mcp.projects.letters import Letters
from router_mcp.registry.models import RegistryModel
from router_mcp.domain.task import Task
from router_mcp.runtime import get_core
from router_mcp.storage.database import Database
from tests.test_projects import _mcp

PROVIDER = "reqtest"
_numbers = itertools.count(1)


class Mailbox:
    """An SMTP server that keeps what it was given."""

    def __init__(self, broken: bool = False) -> None:
        self.sent: list[tuple[str, str, str]] = []
        self.broken = broken

    async def send_to(self, to: str, subject: str, lines: list[str]) -> None:
        if self.broken:
            raise OSError("no route to the mail server")
        self.sent.append((to, subject, "\n".join(lines)))


def _pair(model_id: str) -> dict[str, str]:
    return {"provider": PROVIDER, "model_id": model_id}


@pytest.fixture(scope="module")
def models(client):
    core = get_core()

    def call(fn, *args):
        return client.portal.call(lambda: fn(*args))

    call(core.db.upsert_service_provider, PROVIDER, "Req test", PROVIDER, None, True)
    for model_id in ("a", "b", "c"):
        call(core.db.upsert_registry_model, RegistryModel(
            service_provider_id=PROVIDER, model_provider=PROVIDER, model_id=model_id,
            display_name=model_id, tasks=(Task.TEXT_TO_TEXT,), tier="cheap",
            source="manual", price_source_kind="manual",
        ))
    yield

    async def cleanup():
        conn = await core.db._get_conn()
        async with core.db._write_lock:
            await conn.execute("DELETE FROM registry_models WHERE service_provider_id = ?", (PROVIDER,))
            await conn.execute("DELETE FROM service_providers WHERE id = ?", (PROVIDER,))
            await conn.execute("DELETE FROM project_requests")
            await conn.execute("UPDATE projects SET status = 'closed' WHERE id LIKE 'rq-%'")
            await conn.commit()

    client.portal.call(cleanup)


@pytest.fixture
def mailbox(client, monkeypatch):
    box = Mailbox()
    monkeypatch.setattr(get_core().notifier, "_mailer", box)
    return box


def _letters(client, box: Mailbox) -> list[tuple[str, str, str]]:
    async def settle():
        await asyncio.gather(*list(get_core().notifier._tasks))

    client.portal.call(settle)
    return box.sent


@pytest.fixture
def project(client, models):
    """A fresh project holding model `a`, and its token as a header."""
    project_id = f"rq-{next(_numbers)}"
    client.post("/api/v1/projects", json={
        "id": project_id, "name": "Тест", "contact_email": "owner@example.org", "limit_rub": 100,
    })
    client.put(f"/api/v1/projects/{project_id}/models", json={
        "models": [{"service_provider_id": PROVIDER, "model_id": "a"}]})
    token = client.post(f"/api/v1/projects/{project_id}/tokens", json={}).json()["token"]
    return project_id, {"Authorization": f"Bearer {token}"}


def _ask(client, project, **body):
    return client.post("/api/v1/project/requests", headers=project[1], json=body)


def _granted(client, project) -> set[str]:
    answer = client.get("/api/v1/project", headers=project[1]).json()
    return {m["model_id"] for m in answer["models"]}


# --- asking and deciding ------------------------------------------------------


def test_a_request_changes_nothing_until_it_is_approved(client, project, mailbox):
    asked = _ask(client, project, kind="models", models_add=[_pair("b")],
                 models_remove=[_pair("a")], message="для сводок")
    assert asked.status_code == 201, asked.text
    request = asked.json()
    assert (request["status"], request["waiting_for"]) == ("open", "operator")
    assert _granted(client, project) == {"a"}
    me = client.get("/api/v1/project", headers=project[1]).json()
    assert [r["id"] for r in me["open_requests"]] == [request["id"]]

    card = client.post(f"/api/v1/requests/{request['id']}/approve", json={}).json()
    assert card["request"]["status"] == "approved"
    assert _granted(client, project) == {"b"}
    assert client.get("/api/v1/project", headers=project[1]).json()["open_requests"] == []

    subjects = [s for _, s, _ in _letters(client, mailbox)]
    assert any("получена" in s for s in subjects) and any("одобрена" in s for s in subjects)
    assert {to for to, _, _ in mailbox.sent} == {"owner@example.org"}


def test_an_edited_approval_is_marked_and_shows_both_sides(client, project):
    request = _ask(client, project, kind="models", models_add=[_pair("b"), _pair("c")]).json()
    client.post(f"/api/v1/requests/{request['id']}/approve",
                json={"models_add": [_pair("c")], "message": "хватит одной"})
    seen = client.get(f"/api/v1/project/requests/{request['id']}", headers=project[1]).json()
    assert seen["status"] == "changed"
    assert len(seen["asked"]["models_add"]) == 2
    assert seen["granted"] == {"models_add": [_pair("c")]}
    assert seen["messages"][-1]["text"] == "хватит одной"
    assert _granted(client, project) == {"a", "c"}


def test_a_model_added_meanwhile_survives_the_approval(client, project):
    request = _ask(client, project, kind="models", models_add=[_pair("b")]).json()
    client.put(f"/api/v1/projects/{project[0]}/models", json={"models": [
        {"service_provider_id": PROVIDER, "model_id": m} for m in ("a", "c")]})
    client.post(f"/api/v1/requests/{request['id']}/approve", json={})
    assert _granted(client, project) == {"a", "b", "c"}


def test_a_limit_is_asked_and_no_limit_is_a_wish_of_its_own(client, project):
    more = _ask(client, project, kind="limit", limit_rub=500).json()
    client.post(f"/api/v1/requests/{more['id']}/approve", json={"limit_rub": 300})
    assert client.get("/api/v1/project", headers=project[1]).json()["limit_rub"] == 300
    none = _ask(client, project, kind="limit").json()
    assert none["asked"] == {"limit_rub": None}
    done = client.post(f"/api/v1/requests/{none['id']}/approve", json={}).json()
    assert done["request"]["status"] == "approved"
    assert client.get("/api/v1/project", headers=project[1]).json()["limit_rub"] is None


def test_a_question_is_answered_in_the_thread_or_with_a_model(client, project, mailbox):
    request = _ask(client, project, kind="message", message="нужна модель для картинок").json()
    path = f"/api/v1/project/requests/{request['id']}"
    waiting = client.get("/api/v1/requests").json()["waiting"]
    client.post(f"/api/v1/requests/{request['id']}/messages", json={"text": "каких именно?"})
    assert client.get("/api/v1/requests").json()["waiting"] == waiting - 1
    assert client.get(path, headers=project[1]).json()["waiting_for"] == "project"
    client.post(f"{path}/messages", headers=project[1], json={"text": "сканов"})
    assert client.get("/api/v1/requests").json()["waiting"] == waiting

    client.post(f"/api/v1/requests/{request['id']}/approve", json={"models_add": [_pair("b")]})
    seen = client.get(path, headers=project[1]).json()
    assert [m["from"] for m in seen["messages"]] == ["project", "operator", "project"]
    assert seen["status"] == "changed" and "b" in _granted(client, project)
    assert any("каких именно?" in body for _, _, body in _letters(client, mailbox))


def test_a_refusal_needs_a_reason_and_applies_nothing(client, project):
    request = _ask(client, project, kind="models", models_add=[_pair("b")]).json()
    path = f"/api/v1/requests/{request['id']}/reject"
    assert client.post(path, json={"message": " "}).status_code == 400
    assert client.post(path, json={"message": "дорого"}).json()["request"]["status"] == "rejected"
    assert _granted(client, project) == {"a"}


def test_a_request_is_decided_once(client, project):
    request = _ask(client, project, kind="models", models_add=[_pair("b")]).json()
    gone = client.post(f"/api/v1/project/requests/{request['id']}/withdraw", headers=project[1])
    assert gone.json()["status"] == "withdrawn"
    for path, body in (("approve", {}), ("reject", {"message": "x"}), ("messages", {"text": "x"})):
        answer = client.post(f"/api/v1/requests/{request['id']}/{path}", json=body)
        assert answer.status_code == 409, path
    late = client.post(f"/api/v1/project/requests/{request['id']}/messages",
                       headers=project[1], json={"text": "x"})
    assert late.status_code == 409
    assert _granted(client, project) == {"a"}


def test_a_name_the_registry_lacks_is_accepted_but_not_granted(client, project):
    """The project is not told that the model does not exist: that would let a
    token list the registry. The operator is, on the card and on approval."""
    asked = _ask(client, project, kind="models", models_add=[_pair("made-up")])
    assert asked.status_code == 201 and "registry" not in asked.text
    request_id = asked.json()["id"]
    card = client.get(f"/api/v1/requests/{request_id}").json()
    assert card["models_add"][0]["in_registry"] is False
    refused = client.post(f"/api/v1/requests/{request_id}/approve", json={})
    assert refused.status_code == 400 and "made-up" in refused.text
    assert client.get(f"/api/v1/requests/{request_id}").json()["request"]["status"] == "open"


@pytest.mark.parametrize("body", [
    {"kind": "nonsense"},
    {"kind": "message"},
    {"kind": "models"},
    {"kind": "models", "models_add": [{"provider": PROVIDER, "model_id": "a"}]},
    {"kind": "models", "models_remove": [{"provider": PROVIDER, "model_id": "b"}]},
    {"kind": "models", "models_add": [{"model_id": "b"}]},
    {"kind": "limit", "limit_rub": -1},
    {"kind": "limit", "limit_rub": 100},
    {"kind": "message", "message": "x", "limit_rub": 5},
    {"kind": "message", "message": "x" * 4001},
])
def test_what_cannot_be_asked(client, project, body):
    assert _ask(client, project, **body).status_code == 400


def test_a_token_cannot_flood_the_queue(client, project, monkeypatch):
    for _ in range(10):
        assert _ask(client, project, kind="message", message="ещё").status_code == 201
    assert _ask(client, project, kind="message", message="ещё").status_code == 409
    monkeypatch.setattr("router_mcp.projects.requests.MAX_PROJECT_MESSAGES", 2)
    first = client.get("/api/v1/project/requests", headers=project[1]).json()["items"][0]["id"]
    path = f"/api/v1/project/requests/{first}/messages"
    codes = [client.post(path, headers=project[1], json={"text": "x"}).status_code for _ in range(2)]
    assert codes == [201, 409]


# --- who sees what --------------------------------------------------------------


def test_the_queue_is_closed_to_tokens_and_requests_to_other_projects(client, project):
    request = _ask(client, project, kind="message", message="секрет").json()
    assert client.get("/api/v1/requests", headers=project[1]).json()["error"]["code"] == "operator_only"
    approve = client.post(f"/api/v1/requests/{request['id']}/approve", headers=project[1], json={})
    assert approve.status_code == 403

    other = f"rq-{next(_numbers)}"
    client.post("/api/v1/projects", json={"id": other, "name": "Другой"})
    token = client.post(f"/api/v1/projects/{other}/tokens", json={}).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/v1/project/requests", headers=headers).json()["items"] == []
    for method, tail in (("GET", ""), ("POST", "/withdraw")):
        answer = client.request(
            method, f"/api/v1/project/requests/{request['id']}{tail}", headers=headers)
        assert answer.status_code == 404


def test_every_operator_route_is_unmarked():
    from router_mcp.web.requests import requests_router

    for route in requests_router.routes:
        marked = getattr(route.endpoint, "__project_api__", False)
        assert marked == ("/project/" in route.path), route.path


def test_a_change_on_the_card_is_history_and_names_nobody_to_the_project(client, project):
    client.patch(f"/api/v1/projects/{project[0]}", json={"limit_rub": 250})
    client.patch(f"/api/v1/projects/{project[0]}", json={"limit_rub": 250, "name": "Тот же"})
    card = client.get(f"/api/v1/projects/{project[0]}").json()
    own = [r for r in card["requests"] if r["opened_by"] == "admin"]
    # The first grant and one change of the limit; saving the same number
    # again is not a change.
    assert [r["kind"] for r in own] == ["limit", "models"]
    assert own[0]["granted"] == {"limit_rub": 250} and own[0]["resolved_by"] == "console"
    seen = client.get("/api/v1/project/requests", headers=project[1]).json()["items"]
    assert seen[0]["opened_by"] == "operator" and "resolved_by" not in seen[0]


def test_the_same_through_mcp(client, project):
    def call(tool, **arguments):
        status, result = _mcp(client, tool, arguments, project[1])
        assert status == 200
        return result

    made = call("request_change", kind="models", models_add=[_pair("b")])["structuredContent"]
    assert call("list_requests")["structuredContent"]["result"][0]["id"] == made["id"]
    call("reply_request", request_id=made["id"], text="срочно")
    seen = call("get_request", request_id=made["id"])["structuredContent"]
    assert seen["messages"][0]["text"] == "срочно"
    assert call("withdraw_request", request_id=made["id"])["structuredContent"]["status"] == "withdrawn"
    assert call("request_change", kind="limit", limit_rub=100)["isError"] is True


def test_the_navigation_counts_what_waits(client, project):
    _ask(client, project, kind="message", message="ау")
    waiting = client.get("/api/v1/requests").json()["waiting"]
    page = client.get("/requests")
    assert page.status_code == 200 and f'class="warn"> {waiting}</b>' in page.text
    work = client.get("/api/v1/health/summary").text
    assert "Заявки проектов ждут ответа" in work


# --- letters ----------------------------------------------------------------------


def test_nothing_a_project_typed_reaches_the_notice(client, project, monkeypatch):
    told: list[str] = []
    monkeypatch.setattr(get_core().requests, "_notify", lambda *args: told.append(args[-1]))
    _ask(client, project, kind="message", message="ТЕКСТ-ПРОЕКТА")
    assert len(told) == 1 and project[0] in told[0] and "ТЕКСТ" not in told[0]


def test_an_applicant_is_written_to_only_when_the_administrator_acts(client, mailbox):
    issued = client.post("/api/v1/invites", json={"note": "x"}).json()
    code, invite_id = issued["code"], issued["invite"]["id"]
    project_id = f"rq-{next(_numbers)}"
    client.put(f"/api/v1/invite/{code}/application", json={
        "name": "N", "project_id": project_id, "contact_email": "ivanov@example.org",
        "purpose": "p", "tasks": ["text-to-text"], "perimeter_only": False})
    client.post(f"/api/v1/invite/{code}/messages", json={"text": "вопрос"})
    client.post(f"/api/v1/invite/{code}/submit")
    # The address is whatever the applicant typed: nothing goes there yet.
    assert _letters(client, mailbox) == []

    client.post(f"/api/v1/invites/{invite_id}/messages", json={"text": "ответ"})
    client.post(f"/api/v1/invites/{invite_id}/approve", json={"message": "готово"})
    claimed = client.post(f"/api/v1/invite/{code}/token").json()
    letters = _letters(client, mailbox)
    assert [to for to, _, _ in letters] == ["ivanov@example.org"] * 2
    assert "ответ" in letters[0][2] and "готово" in letters[1][2]
    everything = "".join(s + b for _, s, b in letters)
    assert code not in everything and claimed["token"] not in everything


def test_a_token_issued_or_revoked_is_told_without_the_token(client, project, mailbox):
    issued = client.post(f"/api/v1/projects/{project[0]}/tokens", json={"label": "второй"}).json()
    client.delete(f"/api/v1/projects/{project[0]}/tokens/{issued['id']}")
    letters = _letters(client, mailbox)
    assert ["выпущен" in letters[0][1], "отозван" in letters[1][1]] == [True, True]
    assert all(issued["prefix"] in b and issued["token"] not in b for _, _, b in letters)


@pytest.mark.asyncio
async def test_the_end_date_is_told_once_a_week_ahead(tmp_path):
    db = Database(str(tmp_path / "l.db"))
    await db.init()
    try:
        await db.create_project("soon", "S", contact_email="a@b.c", expires_at="2026-12-28")
        await db.create_project("later", "L", contact_email="a@b.c", expires_at="2027-03-01")
        await db.create_project("past", "P", contact_email="a@b.c", expires_at="2026-12-20")
        await db.create_project("silent", "N", expires_at="2026-12-28")
        now = datetime(2026, 12, 23, 9, tzinfo=timezone.utc)
        box = Mailbox(broken=True)
        letters = Letters(db, Notifier([], mailer=box))
        assert await letters.remind_expiring(now) == []
        # The mail server was down: the letter is still owed.
        box.broken = False
        assert await letters.remind_expiring(now) == ["soon"]
        assert await letters.remind_expiring(now) == []
        await db.update_project("soon", {"expires_at": "2026-12-30"})
        assert await letters.remind_expiring(now) == ["soon"]
    finally:
        await db.close()
