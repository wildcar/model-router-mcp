"""The gate: who is calling, settled once for /mcp, /api and the console.

Tested in isolation against a trivial ASGI app so we don't boot a second FastMCP
instance (its session manager can only run once per process). What a project
token may then do is tests/test_projects.py.
"""

from __future__ import annotations

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from router_mcp.app import GateMiddleware
from router_mcp.config import Settings
from router_mcp.domain.caller import Caller, current_caller
from router_mcp.domain.errors import ProjectSuspended, Unauthenticated
from router_mcp.web.auth import WebAuth

TOKEN = "mrp_good"
BEARER = {"Authorization": f"Bearer {TOKEN}"}


async def _authenticate(token: str) -> Caller:
    if token == TOKEN:
        return Caller(project_id="posinus", name="Posinus")
    if token == "mrp_suspended":
        raise ProjectSuspended("Project 'old' is suspended")
    raise Unauthenticated("Unknown or revoked project token")


def _make_app(auth: WebAuth | None = None) -> Starlette:
    async def who(request):
        caller = current_caller()
        return JSONResponse(
            {"project": caller.project_id, "operator": caller.operator} if caller else None
        )

    paths = ("/mcp", "/health", "/api/v1/x", "/blobs/abc", "/overview")
    app = Starlette(routes=[Route(p, who, methods=["GET", "POST"]) for p in paths])
    app.add_middleware(GateMiddleware, auth=auth, authenticate=_authenticate)
    return app


def _with_login(tmp_path) -> WebAuth:
    htpasswd = tmp_path / "users"
    htpasswd.write_text("admin:$apr1$abcdefgh$47NGUA/61QV9ff6aXK/Lx/\n")
    return WebAuth(Settings(DB_PATH=str(tmp_path / "r.db"), WEB_AUTH_HTPASSWD=str(htpasswd)))


def test_mcp_always_needs_a_project_token():
    """Even where the console has no login: a program is always a project."""
    client = TestClient(_make_app(None))
    refused = client.get("/mcp")
    assert refused.status_code == 401
    assert refused.json()["error"]["code"] == "unauthenticated"
    assert client.get("/mcp", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/mcp", headers={"Authorization": "Basic abc"}).status_code == 401
    ok = client.get("/mcp", headers=BEARER)
    assert ok.status_code == 200
    assert ok.json() == {"project": "posinus", "operator": False}


def test_a_suspended_project_is_told_so():
    client = TestClient(_make_app(None))
    refused = client.get("/mcp", headers={"Authorization": "Bearer mrp_suspended"})
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "project_suspended"


def test_api_takes_the_same_token():
    client = TestClient(_make_app(None))
    for path in ("/api/v1/x", "/blobs/abc"):
        assert client.get(path, headers=BEARER).json()["project"] == "posinus", path
    assert client.get("/api/v1/x", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_console_without_a_login_is_the_operator():
    """Local development: no htpasswd, so whoever reaches the port is the
    operator, booked to the built-in project."""
    client = TestClient(_make_app(None))
    assert client.get("/api/v1/x").json() == {"project": "console", "operator": True}
    assert client.get("/overview").status_code == 200


def test_with_a_login_nothing_passes_without_a_session_or_a_token(tmp_path):
    client = TestClient(_make_app(_with_login(tmp_path)), follow_redirects=False)
    refused = client.get("/api/v1/x")
    assert refused.status_code == 401
    assert refused.json()["error"]["code"] == "unauthenticated"
    assert client.get("/overview").status_code == 303
    assert client.get("/api/v1/x", headers=BEARER).json()["project"] == "posinus"


def test_loopback_is_nobody_special(tmp_path):
    """The exemption that let neighbouring services in without credentials is
    gone: a call from 127.0.0.1 needs a token like any other."""
    app = _make_app(_with_login(tmp_path))
    direct = TestClient(app, client=("127.0.0.1", 50000), follow_redirects=False)
    assert direct.get("/api/v1/x").status_code == 401
    assert direct.get("/api/v1/x", headers=BEARER).status_code == 200


def test_a_token_does_not_open_console_pages(tmp_path):
    client = TestClient(_make_app(_with_login(tmp_path)), follow_redirects=False)
    assert client.get("/overview", headers=BEARER).status_code == 303


def test_health_stays_open(tmp_path):
    client = TestClient(_make_app(_with_login(tmp_path)))
    assert client.get("/health").status_code == 200
