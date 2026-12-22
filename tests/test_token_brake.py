"""Unknown tokens are counted per address, and a counted-out address is not
looked up any more (SPEC, «Who is calling»).

The rule that matters is the exception: a live token still gets through from a
counted-out address. Clients often share one, a host that runs several
projects or an office behind one gateway, and one of them retrying a revoked
token must not take the others down.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient

from router_mcp.app import GateMiddleware
from router_mcp.domain.caller import Caller
from router_mcp.domain.errors import ProjectSuspended, RouterError, Unauthenticated
from router_mcp.web.brake import Brake
from router_mcp.web.views import error_response

GOOD = "mrp_good"
SUSPENDED = "mrp_suspended"


class _Tokens:
    def __init__(self) -> None:
        self.lookups = 0

    async def authenticate(self, token: str) -> Caller:
        self.lookups += 1
        if token == GOOD:
            return Caller(project_id="p", name="P")
        if token == SUSPENDED:
            raise ProjectSuspended("Project 'q' is suspended; ask the operator")
        raise Unauthenticated("Unknown or revoked project token")

    async def is_live(self, token: str) -> bool:
        return token in (GOOD, SUSPENDED)


@pytest.fixture
def gate():
    tokens = _Tokens()
    brake = Brake(max_failures=3, window_s=600)
    app = FastAPI()
    app.add_middleware(
        GateMiddleware, auth=None, authenticate=tokens.authenticate,
        brake=brake, is_live_token=tokens.is_live,
    )

    @app.exception_handler(RouterError)
    async def router_error(request, exc):
        return error_response(exc)

    async def ok():
        return PlainTextResponse("ok")

    for path in ("/mcp/", "/api/v1/project"):
        app.add_api_route(path, ok, methods=["GET", "POST"])
    return TestClient(app), tokens, brake


def _call(client, token: str | None, **headers):
    if token is not None:
        headers["authorization"] = f"Bearer {token}"
    return client.get("/mcp/", headers=headers)


def test_unknown_tokens_from_one_address_stop_being_looked_up(gate):
    client, tokens, brake = gate
    for n in range(3):
        assert _call(client, f"mrp_wrong{n}").status_code == 401
    assert tokens.lookups == 3

    r = _call(client, "mrp_wrong_again")
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "too_many_attempts"
    assert r.json()["error"]["hint"] == {"kind": "project_token", "see": "/llms.txt"}
    # The tries were a moment ago, so the rest of the window is all of it.
    assert r.headers["retry-after"] == str(brake.window_s)
    assert r.json()["error"]["retry_after_s"] == brake.window_s
    # Refused without asking who the token belongs to.
    assert tokens.lookups == 3


def test_the_answer_says_how_much_of_the_window_is_left(gate):
    client, _, brake = gate
    for n in range(3):
        _call(client, f"mrp_wrong{n}")
    # As if the tries were 200 seconds ago.
    brake._failures = {k: [t - 200 for t in v] for k, v in brake._failures.items()}
    r = _call(client, "mrp_wrong_again")
    assert r.status_code == 429
    assert 398 <= int(r.headers["retry-after"]) <= 400
    assert 398 <= r.json()["error"]["retry_after_s"] <= 400


def test_a_live_token_still_gets_through_from_that_address(gate):
    client, tokens, _ = gate
    for n in range(5):
        _call(client, f"mrp_wrong{n}")
    assert _call(client, "mrp_wrong").status_code == 429
    assert _call(client, GOOD).status_code == 200
    assert client.get("/api/v1/project", headers={"authorization": f"Bearer {GOOD}"}).text == "ok"


def test_another_address_is_not_held_back(gate):
    client, _, _ = gate
    for n in range(5):
        _call(client, f"mrp_wrong{n}", **{"x-real-ip": "198.51.100.7"})
    assert _call(client, "mrp_wrong", **{"x-real-ip": "198.51.100.7"}).status_code == 429
    assert _call(client, "mrp_wrong", **{"x-real-ip": "198.51.100.8"}).status_code == 401


def test_a_request_without_a_token_is_not_a_wrong_try(gate):
    client, tokens, _ = gate
    for _ in range(10):
        assert _call(client, None).status_code == 401
    assert tokens.lookups == 0
    assert _call(client, "mrp_wrong").status_code == 401


def test_a_suspended_project_is_not_a_wrong_try(gate):
    client, _, _ = gate
    for _ in range(10):
        assert _call(client, SUSPENDED).status_code == 403
    assert _call(client, "mrp_wrong").status_code == 401


def test_the_window_closes():
    brake = Brake(max_failures=2, window_s=600)
    brake.record("a", now=1000.0)
    brake.record("a", now=1001.0)
    assert brake.blocked("a", now=1002.0)
    assert not brake.blocked("b", now=1002.0)
    assert not brake.blocked("a", now=1601.5)
    # A counter that ran out leaves nothing behind.
    assert "a" not in brake._failures


def test_retry_after_is_the_rest_of_the_window():
    """Not the whole window: the block ends when the oldest try that still
    counts towards the limit ages out."""
    brake = Brake(max_failures=2, window_s=600)
    assert brake.retry_after("a", now=1000.0) == 0
    brake.record("a", now=1000.0)
    assert brake.retry_after("a", now=1050.0) == 0
    brake.record("a", now=1100.0)
    assert brake.retry_after("a", now=1200.0) == 400
    # Tries that slipped in at the same moment move the end: two of the three
    # must age out before fewer than two are left.
    brake.record("a", now=1150.0)
    assert brake.retry_after("a", now=1200.0) == 500
    assert brake.retry_after("a", now=1699.5) == 1
    assert brake.retry_after("a", now=1700.0) == 0
    assert not brake.blocked("a", now=1700.0)


def test_the_brake_does_not_grow_without_bound():
    brake = Brake(max_failures=2, window_s=10)
    for n in range(6000):
        brake.record(f"addr-{n}", now=0.0)
    brake.record("late", now=100.0)
    assert len(brake._failures) < 10


def test_a_flood_of_fresh_addresses_is_not_walked_on_every_try():
    """Nothing in the window can be swept, so the next sweep waits until the
    table has doubled instead of coming with the very next address."""
    brake = Brake(max_failures=2, window_s=600)
    sweeps, before = 0, brake._failures
    for n in range(20_500):
        brake.record(f"addr-{n}", now=1.0)
        if brake._failures is not before:
            sweeps, before = sweeps + 1, brake._failures
    assert sweeps == 3
    # The flood is over: one sweep empties the table and the threshold is back.
    for n in range(20_000):
        brake.record(f"late-{n}", now=1000.0)
    assert not any(key.startswith("addr") for key in brake._failures)


def test_on_the_real_app_issuing_and_revoking_are_seen_at_once(client):
    """The live set is kept in memory: a token just issued must pass a
    counted-out address at once, and a token just revoked must not."""
    brake = client.app.state.token_brake
    kept = brake.max_failures
    brake.max_failures = 3
    address = {"x-real-ip": "203.0.113.50"}
    try:
        for n in range(3):
            assert client.get(
                "/api/v1/project", headers=address | {"authorization": f"Bearer mrp_nope{n}"}
            ).status_code == 401
        assert client.get(
            "/api/v1/project", headers=address | {"authorization": "Bearer mrp_nope"}
        ).status_code == 429

        client.post("/api/v1/projects", json={"id": "brake-check", "name": "Brake"})
        issued = client.post("/api/v1/projects/brake-check/tokens", json={}).json()
        bearer = address | {"authorization": f"Bearer {issued['token']}"}
        assert client.get("/api/v1/project", headers=bearer).status_code == 200

        client.delete(f"/api/v1/projects/brake-check/tokens/{issued['id']}")
        assert client.get("/api/v1/project", headers=bearer).status_code == 429
    finally:
        brake.max_failures = kept
        brake._failures.clear()


def test_the_proxys_refusal_has_the_applications_shape():
    """Over a limit nginx answers by itself, from a string in the template.
    That string must stay the envelope a client already parses."""
    import json
    import re
    from pathlib import Path

    from router_mcp.web.views import error_envelope

    template = Path(__file__).resolve().parent.parent / "deploy" / "nginx-model-router.conf"
    bodies = re.findall(r"return 429 '(.+)';", template.read_text(encoding="utf-8"))
    assert len(bodies) == 1
    # nginx would read `$name` in the string as a variable.
    assert "$" not in bodies[0]
    error = json.loads(bodies[0])["error"]
    assert set(error) == set(error_envelope(RouterError("x"))["error"])
    assert error["code"] == "too_many_requests"
    assert error["retriable"] is True and error["retry_after_s"] == 1
