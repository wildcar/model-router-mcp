"""What a caller without credentials is told: /llms.txt, the challenge on a
401, the plain 404 under /.well-known/ and the line on the login page.

A small app with the gate and the open routes, as in tests/test_web_login.py:
a second FastMCP app cannot start.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient

from router_mcp.app import GateMiddleware
from router_mcp.config import Settings
from router_mcp.domain.errors import RouterError, Unauthenticated
from router_mcp.web.auth import WebAuth, auth_router
from router_mcp.web.discovery import discovery_router
from router_mcp.web.views import error_response

# `openssl passwd -apr1 -salt abcdefgh 'пароль test'`
APR1 = "$apr1$abcdefgh$47NGUA/61QV9ff6aXK/Lx/"
HINT = {"kind": "project_token", "see": "/llms.txt"}
CHALLENGE = 'Bearer realm="model-router"'


async def _no_tokens(token: str):
    raise Unauthenticated("Unknown or revoked project token")


@pytest.fixture
def client(tmp_path):
    htpasswd = tmp_path / "users"
    htpasswd.write_text(f"admin:{APR1}\n")
    settings = Settings(
        DB_PATH=str(tmp_path / "router.db"), WEB_AUTH_HTPASSWD=str(htpasswd),
        WEB_AUTH_SECRET=None,
    )
    app = FastAPI()
    app.state.web_auth = WebAuth.from_settings(settings)
    app.add_middleware(GateMiddleware, auth=app.state.web_auth, authenticate=_no_tokens)
    app.include_router(auth_router)
    app.include_router(discovery_router)

    @app.exception_handler(RouterError)
    async def router_error(request, exc):
        return error_response(exc)

    async def ok():
        return PlainTextResponse("ok")

    for path in ("/mcp/", "/api/v1/project"):
        app.add_api_route(path, ok, methods=["GET", "POST"])
    return TestClient(app, follow_redirects=False)


def test_llms_txt_is_open_and_says_how_to_connect(client):
    r = client.get("/llms.txt", headers={"host": "mr.example.org", "x-forwarded-proto": "https"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    text = r.text
    assert "https://mr.example.org/mcp" in text
    assert "https://mr.example.org/api/v1" in text
    assert "Streamable HTTP" in text
    assert "Authorization: Bearer" in text
    assert "no OAuth" in text


def test_llms_txt_says_access_is_by_invitation_and_names_no_contact(client):
    text = client.get(
        "/llms.txt", headers={"host": "mr.example.org", "x-forwarded-proto": "https"}
    ).text
    assert "by invitation from the administrator" in text
    assert "https://mr.example.org/invite/<code>" in text
    assert "https://mr.example.org/api/v1/invite/<code>" in text
    # Who the administrator is, and where to write, is not said here.
    assert "@" not in text
    assert "mailto" not in text and "telegram" not in text.lower()


def test_llms_txt_names_nothing_of_the_installation(client):
    text = client.get("/llms.txt").text.lower()
    for word in ("ollama", "openrouter", "bothub", "version", "qwen"):
        assert word not in text


@pytest.mark.parametrize("host", ['evil"><script>', "a b", "[::1]:8000", "-x.example"])
def test_a_strange_host_is_not_echoed(client, host):
    r = client.get("/llms.txt", headers={"host": host})
    assert r.status_code == 200
    assert host not in r.text
    assert "`/mcp`" in r.text  # relative addresses instead


def test_plain_http_base_without_the_proxy_header(client):
    assert "http://127.0.0.1:8000/mcp" in client.get(
        "/llms.txt", headers={"host": "127.0.0.1:8000"}
    ).text


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_mcp_without_a_token_carries_the_challenge_and_the_hint(client, method):
    r = client.request(method, "/mcp/")
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == CHALLENGE
    assert r.json()["error"]["code"] == "unauthenticated"
    assert r.json()["error"]["hint"] == HINT


def test_an_unknown_token_gets_the_same_answer(client):
    r = client.get("/mcp/", headers={"authorization": "Bearer mrp_nope"})
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == CHALLENGE
    assert r.json()["error"]["hint"] == HINT


def test_api_without_session_or_token_carries_them_too(client):
    r = client.get("/api/v1/project")
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == CHALLENGE
    assert r.json()["error"]["hint"] == HINT


@pytest.mark.parametrize("path", [
    "/.well-known/oauth-protected-resource",
    "/.well-known/oauth-protected-resource/mcp",
    "/.well-known/oauth-authorization-server",
    "/.well-known/openid-configuration",
])
def test_well_known_is_a_json_404_not_the_login_page(client, path):
    r = client.get(path)
    assert r.status_code == 404
    assert "location" not in r.headers
    body = r.json()["error"]
    assert body["code"] == "not_found"
    assert body["hint"] == HINT
    assert "www-authenticate" not in r.headers


def test_other_pages_still_redirect_to_login(client):
    r = client.get("/robots.txt")
    assert r.status_code == 303
    assert r.headers["location"].startswith("/login")


def test_login_page_points_programs_at_llms_txt(client):
    page = client.get("/login").text
    assert 'href="/llms.txt"' in page
    assert "MCP" in page
    assert "по приглашению администратора" in page
    assert "@" not in page


def test_an_explicit_hint_is_kept():
    assert Unauthenticated("x").hint == HINT
    assert Unauthenticated("x", hint={"kind": "other"}).hint == {"kind": "other"}
    # Each error has its own copy: an edit of one does not leak into the next.
    Unauthenticated("x").hint["see"] = "elsewhere"
    assert Unauthenticated("x").hint == HINT
