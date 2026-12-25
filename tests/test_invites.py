"""Invitations (ADR-0011, §7a): a project that does not exist yet gets in by a
one-time link the administrator issued, and by nothing else.

Through the real app, like the HTTP half of tests/test_projects.py: the session
client has no console login, so `/api/v1/invites` is called as the operator,
and the applicant's side is called with the code alone. The gate around both is
checked on a small app with the console login switched on.
"""

from __future__ import annotations

import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient

from router_mcp.app import GateMiddleware
from router_mcp.config import Settings
from router_mcp.domain.errors import RouterError, Unauthenticated
from router_mcp.notify.service import Notifier
from router_mcp.projects import invites as invites_module
from router_mcp.projects.invites import looks_like_code, new_code
from router_mcp.runtime import get_core
from router_mcp.web import invites as web_invites
from router_mcp.web.auth import WebAuth, auth_router
from router_mcp.web.brake import Brake
from router_mcp.web.invites import MAX_BODY_BYTES, mask_code
from router_mcp.web.views import error_response

COMPLETE = {
    "name": "Сводки продаж",
    "contact_email": "ivanov@example.org",
    "purpose": "Короткие сводки по письмам клиентов",
    "tasks": ["text-to-text"],
    "perimeter": "foreign",
}


@pytest.fixture(autouse=True)
def fresh_brake(client):
    """Wrong codes are counted per address, and every test here is one address."""
    client.app.state.invite_brake = Brake()


def _issue(client, **body) -> tuple[int, str]:
    r = client.post("/api/v1/invites", json=body)
    assert r.status_code == 201, r.text
    return r.json()["invite"]["id"], r.json()["code"]


def _api(code: str, tail: str = "") -> str:
    return f"/api/v1/invite/{code}{tail}"


def _slug(prefix: str) -> str:
    return f"{prefix}-{new_code()[4:12].lower().replace('_', 'x').replace('-', 'x')}"


def _registry_pairs(client, count: int = 2) -> list[dict[str, str]]:
    items = client.get("/api/v1/registry/models?state=active").json()["items"]
    assert len(items) >= count
    return [
        {"service_provider_id": m["service_provider"], "model_id": m["model_id"]}
        for m in items[:count]
    ]


# --- issuing ---------------------------------------------------------------


def test_the_code_is_shown_once_and_only_its_fingerprint_is_kept(client, app_db_path):
    invite_id, code = _issue(client, note="Иванов, отдел продаж", days=3)
    assert looks_like_code(code)

    card = client.get(f"/api/v1/invites/{invite_id}").json()
    assert "code" not in card and code not in str(card)
    assert card["invite"]["prefix"] == code[:10]
    assert card["invite"]["note"] == "Иванов, отдел продаж"
    listed = client.get("/api/v1/invites").json()
    assert code not in str(listed)

    with sqlite3.connect(app_db_path) as db:
        rows = db.execute("SELECT code_hash, prefix FROM project_invites").fetchall()
    assert all(code not in str(row) for row in rows)


def test_the_answer_carries_both_addresses(client):
    r = client.post("/api/v1/invites", json={}, headers={"host": "mr.example.org"})
    body = r.json()
    assert body["path"] == f"/invite/{body['code']}"
    assert body["url"] == f"http://mr.example.org/invite/{body['code']}"
    assert body["api_url"] == f"http://mr.example.org/api/v1/invite/{body['code']}"


@pytest.mark.parametrize("days", [0, 91, -1])
def test_the_lifetime_is_bounded(client, days):
    r = client.post("/api/v1/invites", json={"days": days})
    assert r.status_code == 400


# --- what the holder of a link is told ---------------------------------------


def test_the_link_says_what_to_fill_in_and_what_to_do_next(client):
    _, code = _issue(client)
    r = client.get(_api(code), headers={"host": "mr.example.org"})
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["referrer-policy"] == "no-referrer"
    view = r.json()
    assert view["kind"] == "model-router-invitation"
    assert view["status"] == "open"
    assert set(view["actions"]) == {"save", "submit", "ask"}
    assert view["actions"]["save"]["url"] == f"http://mr.example.org{_api(code)}/application"
    by_name = {f["name"]: f for f in view["fields"]}
    # An agent is told which answers must come from its person.
    assert by_name["purpose"]["source"] == "person" and by_name["purpose"]["required"]
    assert by_name["tasks"]["source"] == "either"
    assert "text-to-text" in by_name["tasks"]["choices"]
    assert "ask them" in view["next"]
    assert set(view["missing"]) >= {"name", "contact_email", "purpose", "tasks"}


def test_the_link_shows_nothing_of_the_installation_but_the_offer(client):
    offered = _registry_pairs(client)
    _, code = _issue(client, offered=offered[:1])
    view = client.get(_api(code)).json()
    assert [m["model_id"] for m in view["offered_models"]] == [offered[0]["model_id"]]
    assert view["offered_models"][0]["perimeter"] in ("internal", "national", "foreign")
    text = str(view)
    # The second registry row was not offered and must not be visible.
    assert offered[1]["model_id"] not in text
    for word in ("version", "note", "prefix", "created_by"):
        assert word not in view


def test_the_administrators_note_never_reaches_the_applicant(client):
    _, code = _issue(client, note="секретная заметка")
    assert "секретная заметка" not in client.get(_api(code)).text
    assert "секретная заметка" not in client.get(f"/invite/{code}").text


# --- filling in --------------------------------------------------------------


def test_a_draft_is_saved_in_parts(client):
    _, code = _issue(client)
    r = client.put(_api(code, "/application"), json={"name": "  Сводки  "})
    assert r.status_code == 200
    assert r.json()["application"]["name"] == "Сводки"
    r = client.put(_api(code, "/application"), json={"purpose": "Письма", "name": None})
    app = r.json()["application"]
    assert app["purpose"] == "Письма" and app["name"] is None
    assert "name" in r.json()["missing"]


@pytest.mark.parametrize(
    "fields, field",
    [
        ({"contact_email": "not an address"}, "contact_email"),
        ({"project_id": "Has Spaces"}, "project_id"),
        ({"tasks": ["mind-reading"]}, "tasks"),
        ({"expires_at": "next week"}, "expires_at"),
        ({"interface": "smoke-signals"}, "interface"),
        ({"perimeter_only": "yes"}, "perimeter_only"),
        ({"perimeter": "moon"}, "perimeter"),
        ({"name": "x" * 201}, "name"),
        ({"is_admin": True}, "is_admin"),
    ],
)
def test_a_bad_field_is_named(client, fields, field):
    _, code = _issue(client)
    r = client.put(_api(code, "/application"), json=fields)
    assert r.status_code == 400
    assert r.json()["error"]["hint"] == {"field": field}


def test_only_an_offered_model_can_be_asked_for(client):
    offered = _registry_pairs(client)
    _, code = _issue(client, offered=offered[:1])
    ok = {"provider": offered[0]["service_provider_id"], "model_id": offered[0]["model_id"]}
    assert client.put(_api(code, "/application"), json={"models": [ok]}).status_code == 200
    other = {"provider": offered[1]["service_provider_id"], "model_id": offered[1]["model_id"]}
    r = client.put(_api(code, "/application"), json={"models": [other]})
    assert r.status_code == 400
    assert r.json()["error"]["hint"] == {"field": "models"}


def test_a_body_too_large_is_refused(client):
    _, code = _issue(client)
    r = client.put(_api(code, "/application"), json={"purpose": "x" * (MAX_BODY_BYTES + 1)})
    assert r.status_code == 400
    assert "larger" in r.json()["error"]["message"]


def test_an_incomplete_application_cannot_be_sent(client):
    _, code = _issue(client)
    client.put(_api(code, "/application"), json={"name": "Сводки"})
    r = client.post(_api(code, "/submit"))
    assert r.status_code == 400
    assert "contact_email" in r.json()["error"]["hint"]["missing"]
    assert client.get(_api(code)).json()["status"] == "open"


def test_a_sent_application_is_locked_for_the_applicant(client):
    invite_id, code = _issue(client)
    client.put(_api(code, "/application"), json=COMPLETE)
    r = client.post(_api(code, "/submit"))
    assert r.status_code == 200 and r.json()["status"] == "submitted"
    assert set(r.json()["actions"]) == {"ask", "wait"}
    assert client.put(_api(code, "/application"), json={"name": "Другое"}).status_code == 409
    # Sending twice is not an error: an agent that retries gets the same state.
    assert client.post(_api(code, "/submit")).status_code == 200
    row = client.get(f"/api/v1/invites/{invite_id}").json()["invite"]
    assert row["state"] == "submitted" and row["waiting"] is True


# --- the thread ----------------------------------------------------------------


def test_a_question_and_its_answer_are_seen_by_both_sides(client):
    invite_id, code = _issue(client)
    r = client.post(_api(code, "/messages"), json={"text": "Есть ли модель для картинок?"})
    assert r.status_code == 200
    card = client.get(f"/api/v1/invites/{invite_id}").json()
    assert card["invite"]["waiting"] is True and card["invite"]["last_author"] == "applicant"
    assert card["messages"][0]["text"] == "Есть ли модель для картинок?"

    r = client.post(f"/api/v1/invites/{invite_id}/messages", json={"text": "Да, добавлю"})
    assert r.status_code == 201
    assert r.json()["invite"]["waiting"] is False
    thread = client.get(_api(code)).json()["messages"]
    assert [(m["from"], m["text"]) for m in thread] == [
        ("applicant", "Есть ли модель для картинок?"),
        ("administrator", "Да, добавлю"),
    ]


@pytest.mark.parametrize("body", [{}, {"text": ""}, {"text": "   "}, {"text": 5}, []])
def test_an_empty_message_is_refused(client, body):
    _, code = _issue(client)
    assert client.post(_api(code, "/messages"), json=body).status_code == 400


def test_a_link_cannot_be_used_to_fill_the_database(client, monkeypatch):
    monkeypatch.setattr(invites_module, "MAX_APPLICANT_MESSAGES", 2)
    _, code = _issue(client)
    for _ in range(2):
        assert client.post(_api(code, "/messages"), json={"text": "вопрос"}).status_code == 200
    assert client.post(_api(code, "/messages"), json={"text": "вопрос"}).status_code == 409
    long = "x" * (invites_module.MAX_MESSAGE_CHARS + 1)
    assert client.post(_api(code, "/messages"), json={"text": long}).status_code == 400


# --- the decision ---------------------------------------------------------------


def test_approval_creates_the_project_and_the_holder_collects_the_token(client):
    offered = _registry_pairs(client)
    pair = {"provider": offered[0]["service_provider_id"], "model_id": offered[0]["model_id"]}
    invite_id, code = _issue(client, offered=offered[:1])
    slug = _slug("sales")
    client.put(_api(code, "/application"), json=COMPLETE | {"project_id": slug, "models": [pair]})
    client.post(_api(code, "/submit"))

    # A limit that makes no sense stops the approval before a project exists.
    bad = client.post(f"/api/v1/invites/{invite_id}/approve", json={"limit_rub": -5})
    assert bad.status_code == 400 and client.get(f"/api/v1/projects/{slug}").status_code == 404

    r = client.post(
        f"/api/v1/invites/{invite_id}/approve", json={"message": "Готово", "limit_rub": 1500}
    )
    assert r.status_code == 200, r.text
    card = r.json()
    assert card["invite"]["status"] == "approved" and card["invite"]["project_id"] == slug
    assert card["resolution"]["models"] == [pair]
    # The limit is in force before the holder of the link can collect a token.
    assert card["resolution"]["limit_rub"] == 1500
    assert client.get(f"/api/v1/projects/{slug}").json()["project"]["limit_rub"] == 1500
    # The administrator is never shown the token, in this answer or any other.
    assert "mrp_" not in r.text
    project = client.get(f"/api/v1/projects/{slug}").json()
    assert project["project"]["contact_email"] == "ivanov@example.org"
    assert [m["model_id"] for m in project["models"]] == [pair["model_id"]]
    assert project["tokens"] == []

    view = client.get(_api(code), headers={"host": "mr.example.org"}).json()
    assert view["status"] == "approved" and set(view["actions"]) == {"ask", "token"}
    assert view["project"]["project_id"] == slug
    assert view["connect"]["mcp"] == "http://mr.example.org/mcp"

    r = client.post(_api(code, "/token"))
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    token = r.json()["token"]
    assert token.startswith("mrp_") and r.json()["project_id"] == slug
    # In one field only: the rest of the answer is safe to print.
    assert r.text.count(token) == 1
    assert r.json()["connect"]["header"] == "Authorization: Bearer <token>"
    assert "POST /v1/chat/completions" in r.json()["connect"]["openai_paths"]
    own = client.get("/api/v1/project", headers={"authorization": f"Bearer {token}"})
    assert own.status_code == 200 and own.json()["id"] == slug

    # Once: the second request, and every later look at the link, gets no token.
    again = client.post(_api(code, "/token"))
    assert again.status_code == 409 and "mrp_" not in again.text
    spent = client.get(_api(code))
    assert spent.json()["status"] == "claimed" and spent.json()["actions"] == {}
    assert token not in spent.text
    assert client.get(f"/api/v1/invites/{invite_id}").json()["invite"]["claimed_at"]
    tokens = client.get(f"/api/v1/projects/{slug}").json()["tokens"]
    assert len(tokens) == 1 and f"№{invite_id}" in tokens[0]["label"]


def test_two_requests_at_once_get_one_token_between_them(client):
    invite_id, code = _issue(client, application=COMPLETE | {"project_id": _slug("race")})
    assert client.post(f"/api/v1/invites/{invite_id}/approve", json={}).status_code == 200
    with ThreadPoolExecutor(max_workers=4) as pool:
        answers = list(pool.map(lambda _: client.post(_api(code, "/token")), range(4)))
    assert sorted(a.status_code for a in answers) == [200, 409, 409, 409]
    slug = client.get(f"/api/v1/invites/{invite_id}").json()["invite"]["project_id"]
    assert len(client.get(f"/api/v1/projects/{slug}").json()["tokens"]) == 1


def test_the_administrator_has_the_last_word_on_every_field(client):
    offered = _registry_pairs(client)
    invite_id, code = _issue(client)
    client.put(_api(code, "/application"), json=COMPLETE)
    client.post(_api(code, "/submit"))
    # No identifier in the application: approval says so instead of inventing one.
    r = client.post(f"/api/v1/invites/{invite_id}/approve", json={})
    assert r.status_code == 400

    slug = _slug("edited")
    grant = {"provider": offered[1]["service_provider_id"], "model_id": offered[1]["model_id"]}
    r = client.post(
        f"/api/v1/invites/{invite_id}/approve",
        json={"application": {
            "project_id": slug, "name": "Имя от администратора",
            "perimeter": "national", "models": [grant],
        }},
    )
    assert r.status_code == 200, r.text
    project = client.get(f"/api/v1/projects/{slug}").json()
    assert project["project"]["name"] == "Имя от администратора"
    assert project["project"]["perimeter"] == "national"
    assert [m["model_id"] for m in project["models"]] == [grant["model_id"]]
    # The applicant sees what was granted, which is not what was asked.
    assert client.get(_api(code)).json()["project"]["models"] == [grant]


def test_a_taken_identifier_leaves_the_application_undecided(client):
    slug = _slug("taken")
    assert client.post("/api/v1/projects", json={"id": slug, "name": "Занят"}).status_code == 201
    invite_id, _ = _issue(client, application=COMPLETE | {"project_id": slug})
    r = client.post(f"/api/v1/invites/{invite_id}/approve", json={})
    assert r.status_code == 409
    assert client.get(f"/api/v1/invites/{invite_id}").json()["invite"]["status"] == "open"


def test_the_administrator_may_fill_in_and_approve_without_a_submission(client):
    invite_id, code = _issue(client)
    slug = _slug("prefilled")
    r = client.patch(
        f"/api/v1/invites/{invite_id}",
        json={"application": COMPLETE | {"project_id": slug}, "note": "заполнено за заявителя"},
    )
    assert r.status_code == 200 and r.json()["missing"] == []
    assert client.get(_api(code)).json()["application"]["project_id"] == slug
    assert client.post(f"/api/v1/invites/{invite_id}/approve", json={}).status_code == 200
    assert client.post(_api(code, "/token")).status_code == 200


def test_rejection_closes_the_link_with_a_reason(client):
    invite_id, code = _issue(client, application=COMPLETE)
    client.post(_api(code, "/submit"))
    r = client.post(f"/api/v1/invites/{invite_id}/reject", json={"message": "Не по адресу"})
    assert r.status_code == 200 and r.json()["invite"]["status"] == "rejected"
    view = client.get(_api(code)).json()
    assert view["status"] == "rejected" and view["actions"] == {}
    assert view["messages"][-1]["text"] == "Не по адресу"
    for method, tail in (("put", "/application"), ("post", "/submit"),
                         ("post", "/messages"), ("post", "/token")):
        r = getattr(client, method)(_api(code, tail), json={"text": "x", "name": "x"})
        assert r.status_code == 409, tail
    assert client.post(f"/api/v1/invites/{invite_id}/approve", json={}).status_code == 409


# --- a link that stops working -----------------------------------------------------


def test_a_revoked_link_answers_like_one_that_never_was(client):
    invite_id, code = _issue(client)
    unknown = client.get(_api(new_code()))
    assert client.delete(f"/api/v1/invites/{invite_id}").status_code == 200
    revoked = client.get(_api(code))
    assert revoked.status_code == unknown.status_code == 404
    assert revoked.json() == unknown.json()
    assert client.get(f"/api/v1/invites/{invite_id}").json()["invite"]["state"] == "revoked"
    assert client.delete(f"/api/v1/invites/{invite_id}").status_code == 409


def test_an_expired_link_says_so_and_a_new_link_revives_it(client, app_db_path):
    invite_id, code = _issue(client, application={"name": "Черновик"})
    with sqlite3.connect(app_db_path) as db:
        db.execute(
            "UPDATE project_invites SET expires_at = '2020-01-01T00:00:00+00:00' WHERE id = ?",
            (invite_id,),
        )
    r = client.get(_api(code))
    assert r.status_code == 410 and r.json()["error"]["code"] == "invite_expired"
    assert client.get(f"/api/v1/invites/{invite_id}").json()["invite"]["state"] == "expired"

    r = client.post(f"/api/v1/invites/{invite_id}/link")
    assert r.status_code == 200
    fresh = r.json()["code"]
    assert fresh != code and r.json()["invite"]["state"] == "open"
    # The old code is dead for good; the draft and the thread moved to the new one.
    assert client.get(_api(code)).status_code == 404
    assert client.get(_api(fresh)).json()["application"]["name"] == "Черновик"


def test_the_deadline_can_be_moved(client):
    invite_id, _ = _issue(client, days=1)
    before = client.get(f"/api/v1/invites/{invite_id}").json()["invite"]["expires_at"]
    after = client.patch(f"/api/v1/invites/{invite_id}", json={"days": 30}).json()
    assert after["invite"]["expires_at"] > before


def test_wrong_codes_from_one_address_stop_being_looked_up(client):
    _, code = _issue(client)
    for _ in range(10):
        assert client.get(_api(new_code())).status_code == 404
    blocked = client.get(_api(code))
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "too_many_attempts"
    assert client.get(f"/invite/{code}").status_code == 429
    # Another address is not held back by this one.
    assert client.get(_api(code), headers={"x-real-ip": "203.0.113.9"}).status_code == 200


def test_a_real_code_is_not_a_wrong_try(client):
    _, code = _issue(client)
    for _ in range(15):
        assert client.get(_api(code)).status_code == 200


@pytest.mark.parametrize("code", ["x", "mri_short", "mrp_" + "a" * 43, "../../etc/passwd"])
def test_what_is_not_a_code_is_not_looked_up(client, code):
    assert client.get(f"/api/v1/invite/{code}").status_code == 404


def test_the_code_stays_out_of_the_log():
    code = new_code()
    assert mask_code(f"/api/v1/invite/{code}/token") == "/api/v1/invite/…/token"
    assert mask_code(f"/invite/{code}") == "/invite/…"
    assert mask_code("/api/v1/invites/7") == "/api/v1/invites/7"


# --- the page for a person -----------------------------------------------------------


def test_the_page_is_a_form_and_points_a_program_at_the_json(client):
    offered = _registry_pairs(client)
    _, code = _issue(client, offered=offered[:1])
    r = client.get(f"/invite/{code}", headers={"host": "mr.example.org"})
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["referrer-policy"] == "no-referrer"
    page = r.text
    assert f'action="/invite/{code}"' in page
    assert f"http://mr.example.org/api/v1/invite/{code}" in page
    assert offered[0]["model_id"] in page
    assert "<script" not in page
    assert "default-src 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"


def test_the_form_saves_sends_and_keeps_what_was_typed_on_a_refusal(client):
    invite_id, code = _issue(client)
    r = client.post(
        f"/invite/{code}", data={"name": "Сводки", "do": "submit"}, follow_redirects=False
    )
    assert r.status_code == 400
    assert "Не хватает" in r.text and "«Почта для связи»" in r.text
    assert 'value="Сводки"' in r.text

    form = {
        "name": "Сводки", "contact_email": "ivanov@example.org", "purpose": "Письма",
        "tasks": ["text-to-text", "image-to-text"], "perimeter": "national", "do": "submit",
    }
    r = client.post(f"/invite/{code}", data=form, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/invite/{code}"
    card = client.get(f"/api/v1/invites/{invite_id}").json()
    assert card["invite"]["status"] == "submitted"
    assert card["application"]["tasks"] == ["text-to-text", "image-to-text"]
    assert card["application"]["perimeter"] == "national"
    assert "disabled" in client.get(f"/invite/{code}").text


def test_the_page_carries_the_thread_as_text(client):
    invite_id, code = _issue(client)
    r = client.post(
        f"/invite/{code}/message", data={"text": "<b>жирный</b> вопрос"}, follow_redirects=False
    )
    assert r.status_code == 303
    client.post(f"/api/v1/invites/{invite_id}/messages", json={"text": "<i>ответ</i>"})
    page = client.get(f"/invite/{code}").text
    assert "&lt;b&gt;жирный&lt;/b&gt; вопрос" in page and "<b>жирный" not in page
    assert "&lt;i&gt;ответ&lt;/i&gt;" in page
    r = client.post(f"/invite/{code}/message", data={"text": "  "}, follow_redirects=False)
    assert r.status_code == 400 and "Напишите сообщение" in r.text


def test_the_page_shows_the_token_once(client):
    slug = _slug("page")
    invite_id, code = _issue(client, application=COMPLETE | {"project_id": slug})
    client.post(f"/api/v1/invites/{invite_id}/approve", json={})
    assert "Получить токен" in client.get(f"/invite/{code}").text

    r = client.post(f"/invite/{code}/token", headers={"host": "mr.example.org"})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    token = r.text.split('value="mrp_')[1].split('"')[0]
    assert "показан один раз" in r.text
    assert f'"url": "http://mr.example.org/mcp"' in r.text
    own = client.get("/api/v1/project", headers={"authorization": f"Bearer mrp_{token}"})
    assert own.status_code == 200 and own.json()["id"] == slug

    again = client.post(f"/invite/{code}/token")
    assert again.status_code == 409 and "mrp_" not in again.text
    later = client.get(f"/invite/{code}")
    assert "Приглашение использовано" in later.text and "mrp_" not in later.text


def test_a_wrong_link_is_a_plain_page_that_says_nothing_else(client):
    r = client.get(f"/invite/{new_code()}")
    assert r.status_code == 404
    assert "Приглашение не найдено" in r.text
    assert "<form" not in r.text


# --- the gate around both sides ----------------------------------------------------


def test_a_project_token_cannot_administer_invitations(client):
    slug = _slug("outsider")
    client.post("/api/v1/projects", json={"id": slug, "name": "Чужой"})
    token = client.post(f"/api/v1/projects/{slug}/tokens", json={}).json()["token"]
    bearer = {"authorization": f"Bearer {token}"}
    for method, path in (
        ("get", "/api/v1/invites"), ("post", "/api/v1/invites"),
        ("get", "/api/v1/invites/1"), ("post", "/api/v1/invites/1/approve"),
        ("post", "/api/v1/invites/1/link"), ("delete", "/api/v1/invites/1"),
    ):
        r = getattr(client, method)(path, headers=bearer)
        assert r.status_code == 403 and r.json()["error"]["code"] == "operator_only", path


# `openssl passwd -apr1 -salt abcdefgh 'пароль test'`
APR1 = "$apr1$abcdefgh$47NGUA/61QV9ff6aXK/Lx/"


def test_with_a_console_login_only_the_links_are_open(tmp_path):
    htpasswd = tmp_path / "users"
    htpasswd.write_text(f"admin:{APR1}\n")
    settings = Settings(
        DB_PATH=str(tmp_path / "router.db"), WEB_AUTH_HTPASSWD=str(htpasswd),
        WEB_AUTH_SECRET=None,
    )

    async def no_tokens(token: str):
        raise Unauthenticated("Unknown or revoked project token")

    app = FastAPI()
    app.state.web_auth = WebAuth.from_settings(settings)
    app.add_middleware(GateMiddleware, auth=app.state.web_auth, authenticate=no_tokens)
    app.include_router(auth_router)

    @app.exception_handler(RouterError)
    async def router_error(request, exc):
        return error_response(exc)

    async def reached():
        return PlainTextResponse("reached")

    for path in ("/api/v1/invites", "/api/v1/invites/1/approve", "/invites",
                 "/invite/mri_x", "/api/v1/invite/mri_x", "/api/v1/invite/mri_x/token"):
        app.add_api_route(path, reached, methods=["GET", "POST"])
    c = TestClient(app, follow_redirects=False)

    assert c.get("/api/v1/invites").status_code == 401
    assert c.post("/api/v1/invites/1/approve").status_code == 401
    assert c.get("/invites").status_code == 303
    assert c.get("/invite/mri_x").text == "reached"
    assert c.get("/api/v1/invite/mri_x").text == "reached"
    assert c.post("/api/v1/invite/mri_x/token").text == "reached"


# --- word to the administrator ------------------------------------------------------


def test_the_overview_lists_invitations_that_wait(client):
    def lines() -> list[dict]:
        work = client.get("/api/v1/health/summary").json()["work"]
        return [w for w in work if w["href"] == "/invites"]

    invite_id, code = _issue(client)
    client.post(_api(code, "/messages"), json={"text": "вопрос"})
    assert lines() and "ждут ответа" in lines()[0]["text"]
    for row in client.get("/api/v1/invites").json()["items"]:
        if row["waiting"]:
            client.delete(f"/api/v1/invites/{row['id']}")
    assert lines() == []


class _Channel:
    name = "test"

    def __init__(self) -> None:
        self.sent: list[tuple[str, list[str]]] = []

    def describe(self):
        return {"name": self.name, "targets": 1, "detail": "test"}

    async def send(self, subject, lines):
        self.sent.append((subject, lines))

    async def aclose(self):
        pass


@pytest.mark.asyncio
async def test_the_notice_is_throttled_and_carries_the_console_link():
    channel = _Channel()
    notifier = Notifier([channel], base_url="https://mr.example.org", cooldown_seconds=600)
    for _ in range(5):
        notifier.invite_event(7, "message", "Приглашение №7 (Иванов): новое сообщение от заявителя")
    notifier.invite_event(7, "submitted", "Приглашение №7 (Иванов): заявка подана и ждёт решения")
    await notifier.aclose()
    assert len(channel.sent) == 2
    subject, lines = channel.sent[0]
    assert "№7" in subject
    assert any("https://mr.example.org/invites?invite=7" in line for line in lines)
    assert notifier.describe()["counts"]["throttled"] == 4


def test_nothing_the_applicant_typed_reaches_the_notice(client):
    told: list[str] = []
    invites = get_core().invites
    original = invites._notify
    invites._notify = lambda invite_id, event, words: told.append(words)
    try:
        _, code = _issue(client, note="Иванов")
        client.put(_api(code, "/application"), json=COMPLETE | {"name": "ИМЯ-ОТ-ЗАЯВИТЕЛЯ"})
        client.post(_api(code, "/messages"), json={"text": "ТЕКСТ-ОТ-ЗАЯВИТЕЛЯ"})
        client.post(_api(code, "/submit"))
    finally:
        invites._notify = original
    assert len(told) == 2 and all("Иванов" in words for words in told)
    assert not any("ОТ-ЗАЯВИТЕЛЯ" in words for words in told)


# --- waiting for news ---------------------------------------------------------


def _submitted(client) -> tuple[int, str]:
    invite_id, code = _issue(client)
    client.put(_api(code, "/application"), json=COMPLETE | {"project_id": _slug("wait")})
    assert client.post(_api(code, "/submit")).status_code == 200
    return invite_id, code


def _hold(client, code: str, act) -> tuple[dict, float]:
    """GET with `?wait`, and `act` done while it is held."""
    with ThreadPoolExecutor(1) as pool:
        started = time.monotonic()
        held = pool.submit(client.get, _api(code, "?wait=20"))
        time.sleep(0.3)
        assert not held.done()
        act()
        r = held.result(timeout=15)
    return r, time.monotonic() - started


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(web_invites, "WAIT_STEP_S", 0.05)


def test_a_held_request_answers_on_the_decision(client, quick):
    invite_id, code = _submitted(client)
    r, took = _hold(client, code, lambda: client.post(f"/api/v1/invites/{invite_id}/approve", json={}))
    assert r.json()["status"] == "approved" and took < 10


def test_a_held_request_answers_on_a_message(client, quick):
    invite_id, code = _submitted(client)
    r, took = _hold(
        client, code,
        lambda: client.post(f"/api/v1/invites/{invite_id}/messages", json={"text": "Какой объём?"}),
    )
    assert r.json()["status"] == "submitted" and took < 10
    assert r.json()["messages"][-1]["text"] == "Какой объём?"


def test_a_held_request_stops_when_the_link_is_revoked(client, quick):
    invite_id, code = _submitted(client)
    r, _ = _hold(client, code, lambda: client.delete(f"/api/v1/invites/{invite_id}"))
    assert r.status_code == 404


def test_waiting_is_bounded(client, quick, monkeypatch):
    _, code = _submitted(client)
    monkeypatch.setattr(web_invites, "MAX_WAIT_S", 0.2)
    r = client.get(_api(code, "?wait=999999999"))
    assert r.status_code == 200 and r.json()["status"] == "submitted"
    monkeypatch.setattr(web_invites, "MAX_WAIT_S", 50)
    monkeypatch.setattr(web_invites, "MAX_HELD", 0)
    started = time.monotonic()
    assert client.get(_api(code, "?wait=50")).status_code == 200
    assert time.monotonic() - started < 5
    assert client.app.state.invite_waits == 0
    for bad in ("-1", "x", "1.5"):
        assert client.get(_api(code, f"?wait={bad}")).status_code == 400


def test_the_link_says_how_to_wait_and_what_to_show_the_person(client, monkeypatch):
    _, code = _issue(client)
    host = {"host": "mr.example.org"}
    view = client.get(_api(code), headers=host).json()
    assert view["page_url"] == f"http://mr.example.org/invite/{code}"
    assert "page_url" in view["next"] and "decision_usually" not in view
    monkeypatch.setattr(get_core().invites, "decision_usually", "в течение дня")
    assert client.get(_api(code)).json()["decision_usually"] == "в течение дня"

    _, code = _submitted(client)
    view = client.get(_api(code), headers=host).json()
    assert view["actions"]["wait"]["url"] == f"http://mr.example.org{_api(code)}?wait=50"
    assert "в течение дня" in client.get(f"/invite/{code}").text
