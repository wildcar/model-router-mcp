"""Projects (ADR-0011, wave A): a token is who you are, a grant is what you get.

Two layers. The router tests drive `ModelRouter` directly with a caller set,
because the grant is enforced there and nowhere else: the pinned pair, the
unhinted scan, the fallback ladder and the dry run. The HTTP tests go through
the real app — `/api/v1` and the real `/mcp` transport — with real tokens,
because the property that matters is that no way in forgets to ask.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import time
from types import SimpleNamespace

import pytest

from router_mcp.adapters.base import ProviderAdapter
from router_mcp.blobs.store import BlobStore
from router_mcp.domain.caller import Caller, reset_caller, set_caller
from router_mcp.domain.errors import (
    ModelNotAllowed,
    ModelUnavailable,
    UnknownModel,
)
from router_mcp.domain.messages import FallbackPolicy, RouterRequest, RouterResponse, Usage
from router_mcp.domain.modality import Modality
from router_mcp.domain.task import Task
from router_mcp.projects import hash_token
from router_mcp.projects.service import _queue_of
from router_mcp.registry.models import RegistryModel
from router_mcp.registry.service import RegistryService
from router_mcp.routing.router import ModelRouter
from router_mcp.runtime import get_core
from router_mcp.storage.database import Database


class ScriptedAdapter(ProviderAdapter):
    """Answers with the model's own id unless the id is listed in `broken`."""

    supported_tasks = {Task.TEXT_TO_TEXT}

    def __init__(self, name: str = "vendor", broken: dict[str, Exception] | None = None):
        self.name = name
        self.broken = broken or {}
        self.calls: list[str] = []
        self.seen: list[RouterRequest] = []

    def is_configured(self) -> bool:
        return True

    async def generate(self, request: RouterRequest, model: RegistryModel) -> RouterResponse:
        self.calls.append(model.model_id)
        self.seen.append(request)
        if model.model_id in self.broken:
            raise self.broken[model.model_id]
        return RouterResponse(
            task=Task.TEXT_TO_TEXT,
            provider=self.name,
            model_id=model.model_id,
            usage=Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            text=f"answered by {self.name}/{model.model_id}",
        )


def _model(model_id: str, price: float, provider: str = "vendor") -> RegistryModel:
    return RegistryModel(
        service_provider_id=provider,
        model_provider=provider,
        model_id=model_id,
        display_name=model_id,
        modalities=(Modality.CHAT,),
        tier="cheap",
        prompt_price=price,
        completion_price=price,
        source="manual",
        price_source_kind="manual",
    )


# 1x, 2x, 4x, 8x — the ladder most tests walk.
LADDER = [("flash", 1e-7), ("mid", 2e-7), ("pro", 4e-7), ("max", 8e-7)]


_OPENED: list[Database] = []


@pytest.fixture(autouse=True)
async def _closing_what_a_test_opened():
    """`_router` opens a database per test. One left to the garbage collector
    is stopped on whichever loop is current at that moment, often a closed
    one, and the suite then reports a thread that died in an unrelated test."""
    yield
    while _OPENED:
        await _OPENED.pop().close()


async def _router(tmp_path, adapters: dict[str, ScriptedAdapter], models: list[RegistryModel]):
    db = Database(str(tmp_path / "p.db"))
    await db.init()
    _OPENED.append(db)
    for provider in adapters:
        await db.upsert_service_provider(provider, provider, provider, None, enabled=True)
    for model in models:
        await db.upsert_registry_model(model)
    registry = RegistryService(db, adapters={})
    return db, ModelRouter(db, registry, dict(adapters), BlobStore(str(tmp_path / "b")))


async def _project(db: Database, project_id: str, pairs: list[tuple[str, str]], **fields):
    await db.create_project(project_id, project_id.title(), **fields)
    await db.set_project_models(project_id, pairs)
    return Caller(
        project_id=project_id,
        name=project_id.title(),
        app_url=fields.get("app_url"),
        app_name=fields.get("app_name"),
    )


@contextlib.contextmanager
def calling_as(caller: Caller | None):
    marker = set_caller(caller)
    try:
        yield
    finally:
        reset_caller(marker)


def _chat(**kwargs) -> RouterRequest:
    return RouterRequest(Task.TEXT_TO_TEXT, "u", text="ping", **kwargs)


# --- the grant, where it is enforced ---------------------------------------


@pytest.mark.asyncio
async def test_a_granted_model_runs_and_the_row_is_booked_to_the_project(tmp_path):
    adapter = ScriptedAdapter()
    db, router = await _router(tmp_path, {"vendor": adapter}, [_model(*m) for m in LADDER])
    caller = await _project(db, "alpha", [("vendor", "pro")])
    with calling_as(caller):
        result = await router.dispatch(_chat(model_id="pro"))
    assert result.response.text == "answered by vendor/pro"
    row = await db.get_request_log(result.log_id)
    assert row["project_id"] == "alpha"


@pytest.mark.asyncio
async def test_a_model_outside_the_grant_is_refused_before_any_call(tmp_path):
    adapter = ScriptedAdapter()
    db, router = await _router(tmp_path, {"vendor": adapter}, [_model(*m) for m in LADDER])
    caller = await _project(db, "alpha", [("vendor", "flash")])
    with calling_as(caller), pytest.raises(ModelNotAllowed) as caught:
        await router.dispatch(_chat(model_id="max"))
    assert adapter.calls == []
    assert caught.value.code == "model_not_allowed"
    assert caught.value.http_status == 403
    assert caught.value.hint["project"] == "alpha"
    # The refusal is a row of the project too: the operator has to be able to
    # see what a project keeps asking for.
    row = await db.get_request_log(caught.value.log_id)
    assert row["project_id"] == "alpha" and row["error_code"] == "model_not_allowed"


@pytest.mark.asyncio
async def test_a_fallback_policy_does_not_buy_a_way_around_the_grant(tmp_path):
    """Pinning something you were not given and asking for «the nearest one»
    must not answer with a neighbour: that is a mistake to report, not a dead
    model to step around."""
    adapter = ScriptedAdapter()
    db, router = await _router(tmp_path, {"vendor": adapter}, [_model(*m) for m in LADDER])
    caller = await _project(db, "alpha", [("vendor", "flash")])
    request = _chat(model_id="max", fallback=FallbackPolicy(policy="cheaper", scope="any"))
    with calling_as(caller), pytest.raises(ModelNotAllowed):
        await router.dispatch(request)
    assert adapter.calls == []


@pytest.mark.asyncio
async def test_an_unknown_id_and_an_ungranted_one_look_the_same_to_a_project(tmp_path):
    """To a project the registry is its grant. Telling «нет такой» from «не
    выдана» would let a token enumerate rows it was never given."""
    db, router = await _router(
        tmp_path, {"vendor": ScriptedAdapter()}, [_model(*m) for m in LADDER]
    )
    caller = await _project(db, "alpha", [("vendor", "flash")])
    with calling_as(caller), pytest.raises(ModelNotAllowed):
        await router.dispatch(_chat(model_id="no-such-model"))
    # The same request with no caller is this process itself, and gets the
    # registry's own answer.
    with pytest.raises(UnknownModel):
        await router.dispatch(_chat(model_id="no-such-model"))


@pytest.mark.asyncio
async def test_an_unpinned_request_is_routed_inside_the_grant(tmp_path):
    """«The cheapest model» means the cheapest one this project may use."""
    adapter = ScriptedAdapter()
    db, router = await _router(tmp_path, {"vendor": adapter}, [_model(*m) for m in LADDER])
    caller = await _project(db, "alpha", [("vendor", "pro"), ("vendor", "max")])
    with calling_as(caller):
        result = await router.dispatch(_chat())
    assert result.response.model_id == "pro"  # flash and mid are cheaper, and not theirs


@pytest.mark.asyncio
async def test_the_configured_default_is_not_a_way_out_either(tmp_path):
    adapter = ScriptedAdapter()
    db, _ = await _router(tmp_path, {"vendor": adapter}, [_model(*m) for m in LADDER])
    registry = RegistryService(db, adapters={})
    router = ModelRouter(
        db, registry, {"vendor": adapter}, BlobStore(str(tmp_path / "b2")),
        defaults={Modality.CHAT: "flash"},
    )
    caller = await _project(db, "alpha", [("vendor", "max")])
    with calling_as(caller):
        result = await router.dispatch(_chat())
    assert result.response.model_id == "max"


@pytest.mark.asyncio
async def test_the_fallback_ladder_never_leaves_the_grant(tmp_path):
    """The leak the grant exists to prevent: `pro` is down, the nearest cheaper
    row is `mid`, and `mid` is not this project's. The ladder steps to `flash`."""
    adapter = ScriptedAdapter(broken={"pro": ModelUnavailable("gone")})
    db, router = await _router(tmp_path, {"vendor": adapter}, [_model(*m) for m in LADDER])
    caller = await _project(db, "alpha", [("vendor", "pro"), ("vendor", "flash")])
    request = _chat(
        model_id="pro", fallback=FallbackPolicy(policy="cheaper", scope="any", max_steps=3)
    )
    with calling_as(caller):
        result = await router.dispatch(request)
    assert adapter.calls == ["pro", "flash"]
    assert result.response.model_id == "flash"
    assert result.requested_model_id == "pro"


@pytest.mark.asyncio
async def test_a_grant_with_nothing_for_the_task_says_so(tmp_path):
    db, router = await _router(
        tmp_path, {"vendor": ScriptedAdapter()}, [_model(*m) for m in LADDER]
    )
    caller = await _project(db, "empty", [])
    with calling_as(caller), pytest.raises(ModelNotAllowed) as caught:
        await router.dispatch(_chat())
    assert "no model granted for task text-to-text" in str(caught.value)


@pytest.mark.asyncio
async def test_a_hint_at_a_provider_the_project_holds_nothing_on_is_refused(tmp_path):
    """`run_cli` is this case: the engine is a provider hint, and a project
    without that engine must hear «not granted», not a vague routing failure."""
    first, second = ScriptedAdapter("aaa"), ScriptedAdapter("zzz")
    db, router = await _router(
        tmp_path,
        {"aaa": first, "zzz": second},
        [_model("a-model", 1e-7, "aaa"), _model("z-model", 1e-7, "zzz")],
    )
    caller = await _project(db, "alpha", [("aaa", "a-model")])
    with calling_as(caller), pytest.raises(ModelNotAllowed) as caught:
        await router.dispatch(_chat(provider_hint="zzz"))
    assert "on provider 'zzz'" in str(caught.value)
    assert second.calls == []
    with calling_as(caller):
        result = await router.dispatch(_chat(provider_hint="aaa"))
    assert result.response.model_id == "a-model"


@pytest.mark.asyncio
async def test_the_same_id_on_two_providers_resolves_to_the_granted_pair(tmp_path):
    first, second = ScriptedAdapter("aaa"), ScriptedAdapter("zzz")
    db, router = await _router(
        tmp_path,
        {"aaa": first, "zzz": second},
        [_model("shared", 1e-7, "aaa"), _model("shared", 1e-7, "zzz")],
    )
    caller = await _project(db, "alpha", [("zzz", "shared")])
    with calling_as(caller):
        result = await router.dispatch(_chat(model_id="shared"))
    assert result.response.provider == "zzz"
    assert first.calls == []


@pytest.mark.asyncio
async def test_of_two_granted_providers_the_one_that_can_run_is_taken(tmp_path):
    """Found in review: the first granted provider by name was taken whatever
    its state, so a retired row answered `model_retired` while a live granted
    one stood next to it."""
    first, second = ScriptedAdapter("aaa"), ScriptedAdapter("zzz")
    retired = _model("shared", 1e-7, "aaa")
    retired.is_active = False
    db, router = await _router(
        tmp_path, {"aaa": first, "zzz": second}, [retired, _model("shared", 1e-7, "zzz")]
    )
    caller = await _project(db, "alpha", [("aaa", "shared"), ("zzz", "shared")])
    with calling_as(caller):
        result = await router.dispatch(_chat(model_id="shared"))
    assert result.response.provider == "zzz"


class EngineAdapter(ScriptedAdapter):
    """Like the claude CLI: a parameter names the model that really runs."""

    MODEL_PARAMS = ("model",)


@pytest.mark.asyncio
async def test_a_parameter_that_names_the_model_is_refused_for_a_project(tmp_path):
    """Found in review: with the one `claude-cli` row granted, `params.model`
    chose any model at all, past the registry and so past the grant."""
    adapter = EngineAdapter()
    db, router = await _router(tmp_path, {"vendor": adapter}, [_model("engine", 1e-7)])
    caller = await _project(db, "alpha", [("vendor", "engine")])
    with calling_as(caller), pytest.raises(ModelNotAllowed) as caught:
        await router.dispatch(_chat(model_id="engine", params={"model": "the-big-one"}))
    assert adapter.calls == []
    assert caught.value.hint == {"kind": "drop_param", "param": "model"}
    with calling_as(caller):
        plain = await router.dispatch(_chat(model_id="engine"))
    assert plain.response.model_id == "engine"
    # The operator, and code inside the process, may still name it.
    await router.dispatch(_chat(model_id="engine", params={"model": "the-big-one"}))
    assert adapter.calls == ["engine", "engine"]


def test_a_project_is_not_told_which_variable_the_host_lacks():
    from router_mcp.domain.caller import CONSOLE
    from router_mcp.domain.errors import NotConfigured
    from router_mcp.web.views import error_envelope

    exc = NotConfigured(
        "Provider 'x' is not configured",
        hint={"kind": "env_var", "env_var": "X_API_KEY", "target": "x"},
    )
    with calling_as(Caller(project_id="alpha", name="Alpha")):
        hint = error_envelope(exc)["error"]["hint"]
    assert hint == {"kind": "env_var", "target": "x"}
    with calling_as(CONSOLE):
        assert error_envelope(exc)["error"]["hint"]["env_var"] == "X_API_KEY"


@pytest.mark.asyncio
async def test_the_dry_run_shows_a_project_only_its_own_rows(tmp_path):
    db, router = await _router(
        tmp_path, {"vendor": ScriptedAdapter()}, [_model(*m) for m in LADDER]
    )
    caller = await _project(db, "alpha", [("vendor", "pro"), ("vendor", "flash")])
    request = _chat(model_id="pro", fallback=FallbackPolicy(policy="cheaper", scope="any"))
    with calling_as(caller):
        plan = await router.explain(request)
        refused = await router.explain(_chat(model_id="max"))
    assert plan["considered"] == 2
    assert {c["model_id"] for c in plan["candidates"]} == {"flash"}
    assert plan["will_call"]["model_id"] == "pro"
    # Nothing about `max` beyond what the caller itself typed.
    assert refused["will_call"] is None
    assert "не выдана" in refused["problem"]
    assert refused["requested"] == {"provider": None, "model_id": "max"}


@pytest.mark.asyncio
async def test_the_application_identity_comes_from_the_project(tmp_path):
    """`app_url` / `app_name` in the request are accepted and ignored: a caller
    cannot present itself to a provider as somebody else's site."""
    adapter = ScriptedAdapter()
    db, router = await _router(tmp_path, {"vendor": adapter}, [_model(*m) for m in LADDER])
    caller = await _project(
        db, "alpha", [("vendor", "flash")], app_url="https://alpha.example", app_name="Alpha"
    )
    with calling_as(caller):
        result = await router.dispatch(
            _chat(model_id="flash", app_url="https://someone-else.example", app_name="Else")
        )
    assert adapter.seen[0].app_url == "https://alpha.example"
    assert adapter.seen[0].app_name == "Alpha"
    row = await db.get_request_log(result.log_id)
    assert row["app"] == "https://alpha.example"


@pytest.mark.asyncio
async def test_without_a_caller_the_router_is_unrestricted(tmp_path):
    """In-process use (these tests, a background job) is not a project."""
    adapter = ScriptedAdapter()
    db, router = await _router(tmp_path, {"vendor": adapter}, [_model(*m) for m in LADDER])
    result = await router.dispatch(_chat(model_id="max", app_name="kept"))
    row = await db.get_request_log(result.log_id)
    assert row["project_id"] is None
    assert row["app"] == "kept"


# --- records, tokens, expiry -------------------------------------------------


@pytest.mark.asyncio
async def test_migration_adds_the_column_and_books_console_rows(tmp_path):
    """A deployed database grows `project_id`; the rows the console wrote are
    attached at once, the applications' rows wait for the operator."""
    path = str(tmp_path / "old.db")
    db = Database(path)
    await db.init()
    await db.close()
    raw = sqlite3.connect(path)
    raw.execute("DROP INDEX idx_request_logs_project")
    raw.execute("DROP INDEX idx_request_logs_project_time")
    raw.execute("ALTER TABLE request_logs DROP COLUMN project_id")
    for channel, app in (("ui", None), ("mcp", "https://wildcar.org"), ("api", None)):
        raw.execute(
            "INSERT INTO request_logs (external_user_id, modality, status, channel, app, "
            "client_id, created_at) VALUES ('u', 'chat', 'ok', ?, ?, ?, '2026-11-01T00:00:00')",
            (channel, app, "agentish" if channel == "api" else None),
        )
    raw.commit()
    raw.close()

    db = Database(path)
    await db.init()
    rows = await db._fetchall("SELECT channel, project_id FROM request_logs ORDER BY id")
    assert [(r["channel"], r["project_id"]) for r in rows] == [
        ("ui", "console"), ("mcp", None), ("api", None),
    ]
    sources = {(s["field"], s["value"]): s["rows"] for s in await db.unassigned_log_sources()}
    assert sources == {("app", "https://wildcar.org"): 1, ("client_id", "agentish"): 1}
    await db.close()


@pytest.mark.asyncio
async def test_an_expiry_date_runs_through_the_end_of_that_day(tmp_path):
    from datetime import datetime, timezone

    db = Database(str(tmp_path / "e.db"))
    await db.init()
    project = await db.create_project("trial", "Trial", expires_at="2026-12-01")
    at = lambda *a: datetime(*a, tzinfo=timezone.utc)  # noqa: E731
    assert project.problem(at(2026, 12, 1, 23, 0)) is None
    assert "expired" in project.problem(at(2026, 12, 2, 0, 0, 1))
    await db.close()


# --- through the real app ------------------------------------------------------

PROVIDER = "projtest"
HOST = {"host": "127.0.0.1:8088"}  # the MCP SDK refuses a Host it does not know


def _call(client, fn, *args, **kwargs):
    """Run a coroutine function on the app's own event loop."""
    return client.portal.call(lambda: fn(*args, **kwargs))


@pytest.fixture(scope="module")
def stage(client):
    """A provider that answers, three priced models, two projects with tokens.

    Torn down afterwards: the app is shared by the whole session, and a
    configured provider left behind would start answering other modules' runs.
    """
    core = get_core()
    adapter = ScriptedAdapter(PROVIDER)
    core.adapters[PROVIDER] = adapter
    _call(client, core.db.upsert_service_provider, PROVIDER, "Proj test", PROVIDER, None, True)
    for model_id, price in (("pt-small", 1e-7), ("pt-mid", 2e-7), ("pt-big", 4e-7)):
        _call(client, core.db.upsert_registry_model, _model(model_id, price, PROVIDER))

    def project(project_id: str, models: list[str]) -> str:
        created = client.post("/api/v1/projects", json={"id": project_id, "name": project_id})
        assert created.status_code == 201, created.text
        client.put(
            f"/api/v1/projects/{project_id}/models",
            json={"models": [
                {"service_provider_id": PROVIDER, "model_id": m} for m in models
            ]},
        )
        issued = client.post(f"/api/v1/projects/{project_id}/tokens", json={"label": "test"})
        assert issued.status_code == 201, issued.text
        return issued.json()["token"]

    tokens = {
        "one": project("pt-one", ["pt-small", "pt-mid"]),
        "two": project("pt-two", ["pt-big"]),
    }
    yield {"adapter": adapter, "tokens": tokens}

    core.adapters.pop(PROVIDER, None)

    async def _cleanup():
        conn = await core.db._get_conn()
        async with core.db._write_lock:
            await conn.execute("DELETE FROM registry_models WHERE service_provider_id = ?", (PROVIDER,))
            await conn.execute("DELETE FROM service_providers WHERE id = ?", (PROVIDER,))
            await conn.execute("UPDATE projects SET status = 'closed' WHERE id LIKE 'pt-%'")
            await conn.commit()

    client.portal.call(_cleanup)


def _as(stage, who: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {stage['tokens'][who]}"}


def _wait(client, run_id: str, headers: dict[str, str], timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = client.get(f"/api/v1/runs/{run_id}", headers=headers).json()
        if state["status"] in ("ok", "error", "cancelled"):
            return state
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} did not finish in {timeout}s")


def test_a_token_is_shown_once_and_stored_as_a_hash(client, stage, app_db_path):
    token = stage["tokens"]["one"]
    assert token.startswith("mrp_") and len(token) > 40
    card = client.get("/api/v1/projects/pt-one").json()
    assert "token" not in json.dumps(card["tokens"][0])
    assert card["tokens"][0]["prefix"] == token[:10]
    raw = sqlite3.connect(app_db_path)
    stored = raw.execute(
        "SELECT token_hash FROM project_tokens WHERE project_id = 'pt-one'"
    ).fetchone()[0]
    dump = "\n".join(raw.iterdump())
    raw.close()
    assert stored == hash_token(token)
    assert token not in dump


def test_project_ids_are_slugs_and_unique(client, stage):
    for bad in ("A", "with space", "-lead", "x" * 41, "ЮНИКОД"):
        r = client.post("/api/v1/projects", json={"id": bad, "name": "x"})
        assert r.status_code == 400, bad
    again = client.post("/api/v1/projects", json={"id": "pt-one", "name": "again"})
    assert again.status_code == 409
    taken = client.post("/api/v1/projects", json={"id": "console", "name": "mine"})
    assert taken.status_code == 409


def test_the_project_learns_who_it_is_and_what_it_holds(client, stage):
    me = client.get("/api/v1/project", headers=_as(stage, "one")).json()
    assert me["id"] == "pt-one" and me["status"] == "active"
    assert {(m["provider"], m["model_id"]) for m in me["models"]} == {
        (PROVIDER, "pt-small"), (PROVIDER, "pt-mid"),
    }
    assert "tokens" not in me and "contact_email" not in me


def test_a_project_token_cannot_administer(client, stage):
    headers = _as(stage, "one")
    refused = [
        client.get("/api/v1/projects", headers=headers),
        client.get("/api/v1/projects/pt-two", headers=headers),
        client.post("/api/v1/projects/pt-one/tokens", json={}, headers=headers),
        client.put("/api/v1/projects/pt-one/models", json={"models": []}, headers=headers),
        client.get("/api/v1/logs", headers=headers),
        client.get("/api/v1/logs/1", headers=headers),
        client.get("/api/v1/registry/providers", headers=headers),
        client.patch(f"/api/v1/registry/providers/{PROVIDER}", json={"enabled": False},
                     headers=headers),
        client.patch(f"/api/v1/registry/models/{PROVIDER}/pt-big",
                     json={"prompt_price": 0}, headers=headers),
        client.post("/api/v1/registry/refresh", headers=headers),
        client.get("/api/v1/health/summary", headers=headers),
        client.get("/api/v1/retention", headers=headers),
        client.post("/api/v1/retention/purge", headers=headers),
        client.get("/api/v1/notifications", headers=headers),
        client.get("/api/v1/mcp/summary", headers=headers),
    ]
    for response in refused:
        assert response.status_code == 403, response.request.url
        assert response.json()["error"]["code"] == "operator_only"


def test_every_api_route_is_closed_unless_marked(client):
    """The rule is fail closed, so check it against the route table itself: a
    new administrative endpoint needs no decision to be protected."""
    from router_mcp.web.api import api_router

    open_to_projects = {
        (method, route.path)
        for route in api_router.routes
        for method in route.methods
        if getattr(route.endpoint, "__project_api__", False)
    }
    assert open_to_projects == {
        ("GET", "/capabilities"), ("POST", "/plan"), ("GET", "/models"),
        ("POST", "/chat"), ("POST", "/decide"), ("POST", "/image"),
        ("POST", "/transcribe"), ("POST", "/tts"), ("POST", "/cli"),
        ("POST", "/runs"), ("GET", "/runs"), ("GET", "/runs/{run_id}"),
        ("DELETE", "/runs/{run_id}"), ("POST", "/blobs"),
        ("GET", "/usage"), ("GET", "/usage/export"),
        ("GET", "/registry/models"), ("GET", "/registry/tree"),
        ("GET", "/project"), ("POST", "/project/token"),
    }


def test_lists_are_narrowed_to_the_grant(client, stage):
    headers = _as(stage, "one")
    mine = {"pt-small", "pt-mid"}
    registry = client.get("/api/v1/registry/models", headers=headers).json()
    assert {m["model_id"] for m in registry["items"]} == mine
    assert registry["facets"]["provider"] == {PROVIDER: 2}
    models = client.get("/api/v1/models", headers=headers).json()
    assert {m["model_id"] for m in models["items"]} == mine
    tree = client.get("/api/v1/registry/tree", headers=headers).json()
    assert tree["total"] == 2 and [p["value"] for p in tree["children"]] == [PROVIDER]

    caps = client.get("/api/v1/capabilities", headers=headers).json()
    assert [p["id"] for p in caps["providers"]] == [PROVIDER]
    assert "env_var" not in caps["providers"][0]
    assert caps["server"] == []
    for per_provider in caps["params_by_task"].values():
        assert set(per_provider) <= {PROVIDER}
    # Which engines the host has is not a project's business either: the task
    # flags are computed from its own providers.
    assert caps["tasks"]["text-to-text"]["available"] is True
    assert caps["tasks"]["cli"]["available"] is False
    assert caps["tasks"]["cli"]["configured"] is False

    # The operator's view of the same endpoints is the whole installation.
    everything = client.get("/api/v1/registry/models").json()
    assert len(everything["items"]) > 2
    assert len(client.get("/api/v1/capabilities").json()["providers"]) > 1


def test_a_request_runs_inside_the_grant_over_rest(client, stage):
    headers = _as(stage, "one")
    ok = client.post(
        "/api/v1/chat",
        json={"text": "hi", "model_id": "pt-mid", "external_user_id": "pt-one-only",
              "app_name": "ignored"},
        headers=headers,
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["model"]["model_id"] == "pt-mid"
    assert ok.json()["project_id"] == "pt-one"

    refused = client.post(
        "/api/v1/chat",
        json={"text": "hi", "model_id": "pt-big", "external_user_id": "pt-one-only"},
        headers=headers,
    )
    assert refused.status_code == 403
    error = refused.json()["error"]
    assert error["code"] == "model_not_allowed" and error["retriable"] is False

    unpinned = client.post(
        "/api/v1/chat", json={"text": "hi", "external_user_id": "pt-one-only"},
        headers=headers,
    )
    assert unpinned.json()["model"]["model_id"] == "pt-small"

    # All three are rows of this project, and the operator finds them by it.
    rows = client.get("/api/v1/logs", params={"project": "pt-one"}).json()["items"]
    assert {r["project_id"] for r in rows} == {"pt-one"}
    assert {r["status"] for r in rows} == {"ok", "error"}
    assert all(r["app"] is None for r in rows)  # the request's own `app_name` went nowhere


def test_a_project_sees_its_own_spend_and_runs_only(client, stage):
    one, two = _as(stage, "one"), _as(stage, "two")
    client.post(
        "/api/v1/chat", json={"text": "hi", "external_user_id": "pt-two-user"}, headers=two
    )
    usage = client.get("/api/v1/usage", params={"group_by": "project"}, headers=one).json()
    assert [row["bucket"] for row in usage["items"]] == ["pt-one"]
    # Naming another project in the query changes nothing for a token.
    peek = client.get("/api/v1/usage", params={"project": "pt-two"}, headers=one).json()
    assert peek["facets"]["totals"]["requests"] == usage["facets"]["totals"]["requests"]
    # The operator can.
    theirs = client.get(
        "/api/v1/usage", params={"project": "pt-two", "group_by": "project"}
    ).json()
    assert [row["bucket"] for row in theirs["items"]] == ["pt-two"]

    body = {"modality": "chat", "text": "run", "external_user_id": "pt-user",
            "client_request_id": "pt-key-1"}
    run = client.post("/api/v1/runs", json=body, headers=one).json()
    state = _wait(client, run["run_id"], one)
    assert state["status"] == "ok" and state["project_id"] == "pt-one"
    assert client.get(f"/api/v1/runs/{run['run_id']}", headers=two).status_code == 404
    assert client.delete(f"/api/v1/runs/{run['run_id']}", headers=two).status_code == 404
    listed = client.get("/api/v1/runs", headers=two).json()["items"]
    assert all(r["project_id"] == "pt-two" for r in listed)
    # The same idempotency key from another project is another request: it
    # must not be answered with the first project's result.
    other = client.post("/api/v1/runs", json=body, headers=two).json()
    assert other["run_id"] != run["run_id"]
    assert _wait(client, other["run_id"], two)["result"]["model"]["model_id"] == "pt-big"


def _mcp(client, tool: str, arguments: dict, headers: dict[str, str] | None = None):
    response = client.post(
        "/mcp/",
        headers={"accept": "application/json, text/event-stream", **HOST, **(headers or {})},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
              "params": {"name": tool, "arguments": arguments}},
    )
    if response.status_code != 200:
        return response.status_code, response.json()
    data = next(line[6:] for line in response.text.splitlines() if line.startswith("data: "))
    return 200, json.loads(data)["result"]


def test_mcp_without_a_token_is_refused_even_on_an_open_console(client, stage):
    """The test app has no console login, so `/api/v1` is the operator's. MCP
    is not: a program is always a project."""
    status, body = _mcp(client, "list_models", {})
    assert status == 401 and body["error"]["code"] == "unauthenticated"
    status, body = _mcp(client, "list_models", {}, {"Authorization": "Bearer mrp_nope"})
    assert status == 401


def test_mcp_tools_run_as_the_project(client, stage):
    headers = _as(stage, "two")
    status, result = _mcp(client, "get_project", {}, headers)
    assert status == 200 and result["structuredContent"]["id"] == "pt-two"

    status, result = _mcp(client, "list_models", {}, headers)
    assert [m["model_id"] for m in result["structuredContent"]["result"]] == ["pt-big"]

    status, result = _mcp(
        client, "chat", {"external_user_id": "pt-mcp", "text": "hi", "model_id": "pt-big"},
        headers,
    )
    assert result["isError"] is False
    assert result["structuredContent"]["text"] == f"answered by {PROVIDER}/pt-big"

    status, result = _mcp(
        client, "chat", {"external_user_id": "pt-mcp", "text": "hi", "model_id": "pt-small"},
        headers,
    )
    assert result["isError"] is True
    assert "code=model_not_allowed" in result["content"][0]["text"]

    status, result = _mcp(client, "get_usage", {}, headers)
    users = {row["external_user_id"] for row in result["structuredContent"]["result"]}
    assert "pt-mcp" in users and "pt-one-only" not in users

    rows = client.get("/api/v1/logs", params={"project": "pt-two", "channel": "mcp"}).json()
    assert rows["total"] == 2 and {r["tool"] for r in rows["items"]} == {"chat"}


def test_revoked_suspended_and_expired_stop_working(client, stage):
    created = client.post("/api/v1/projects", json={"id": "pt-gone", "name": "Gone"})
    assert created.status_code == 201
    first = client.post("/api/v1/projects/pt-gone/tokens", json={"label": "a"}).json()
    second = client.post("/api/v1/projects/pt-gone/tokens", json={"label": "b"}).json()
    as_first = {"Authorization": f"Bearer {first['token']}"}
    as_second = {"Authorization": f"Bearer {second['token']}"}
    assert client.get("/api/v1/project", headers=as_first).status_code == 200

    # Two live tokens is how a rotation needs no downtime: revoke one, the
    # other keeps working.
    assert client.delete(f"/api/v1/projects/pt-gone/tokens/{first['id']}").status_code == 200
    refused = client.get("/api/v1/project", headers=as_first)
    assert refused.status_code == 401 and refused.json()["error"]["code"] == "unauthenticated"
    assert client.get("/api/v1/project", headers=as_second).status_code == 200
    assert client.delete(f"/api/v1/projects/pt-gone/tokens/{first['id']}").status_code == 404

    client.patch("/api/v1/projects/pt-gone", json={"status": "suspended"})
    refused = client.get("/api/v1/project", headers=as_second)
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "project_suspended"
    status, body = _mcp(client, "get_project", {}, as_second)
    assert status == 403 and body["error"]["code"] == "project_suspended"

    client.patch("/api/v1/projects/pt-gone", json={"status": "active", "expires_at": "2020-01-01"})
    refused = client.get("/api/v1/project", headers=as_second)
    assert refused.status_code == 403 and "expired" in refused.json()["error"]["message"]

    cleared = client.patch("/api/v1/projects/pt-gone", json={"expires_at": None}).json()
    assert cleared["project"]["expires_at"] is None and cleared["project"]["problem"] is None
    assert client.get("/api/v1/project", headers=as_second).status_code == 200


SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03"
    b"\x01\x01\x00\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82"
)


def test_a_file_from_a_project_cannot_run_in_the_console(client, stage):
    """Found in review, the serious one. A project uploads an SVG with a
    script and attaches it to a run; the picture lands in the operator's
    «Картинки», and opened from there it used to be a document of the console's
    own origin, with the operator's session. Now an SVG downloads, has no
    preview, and every blob is served sandboxed."""
    headers = _as(stage, "one")
    planted = client.post(
        "/api/v1/blobs", files={"file": ("x.svg", SVG, "image/svg+xml")}, headers=headers
    ).json()
    assert planted["ref"].endswith(".svg")

    # As the operator would fetch it, by the console's session.
    served = client.get(f"/blobs/{planted['ref']}")
    assert served.status_code == 200
    assert served.headers["content-disposition"].startswith("attachment")
    assert served.headers["content-security-policy"].startswith("sandbox")
    assert served.headers["x-content-type-options"] == "nosniff"
    assert client.get(f"/blobs/{planted['ref']}/thumb").status_code == 404

    picture = client.post(
        "/api/v1/blobs", files={"file": ("x.png", PNG, "image/png")}, headers=headers
    ).json()
    shown = client.get(f"/blobs/{picture['ref']}")
    assert shown.headers["content-disposition"].startswith("inline")
    assert shown.headers["content-security-policy"].startswith("sandbox")
    thumb = client.get(f"/blobs/{picture['ref']}/thumb")
    assert thumb.status_code == 200
    assert thumb.headers["content-security-policy"].startswith("sandbox")


def test_the_console_project_is_built_in(client, stage):
    listed = client.get("/api/v1/projects").json()["items"]
    console = next(p for p in listed if p["id"] == "console")
    assert console["all_models"] is True
    assert client.post("/api/v1/projects/console/tokens", json={}).status_code == 400
    assert client.patch(
        "/api/v1/projects/console", json={"status": "suspended"}
    ).status_code == 400
    # Its runs go out as the router itself, so a site set here would be a
    # field that changes nothing (found in review): refused, not stored.
    assert client.patch(
        "/api/v1/projects/console", json={"app_url": "https://x.example"}
    ).status_code == 400
    renamed = client.patch("/api/v1/projects/console", json={"name": "Консоль"})
    assert renamed.status_code == 200 and renamed.json()["project"]["app_url"] is None
    # The console's own runs are booked to it.
    me = client.get("/api/v1/project").json()
    assert me["id"] == "console" and me["all_models"] is True


def test_old_rows_are_attached_and_the_grant_is_filled_from_them(client, stage, app_db_path):
    """The cut-over: an application that called before projects existed is
    recognised by what it used to say about itself, its rows become the
    project's, and the models those rows ran on are what it gets."""
    raw = sqlite3.connect(app_db_path)
    for model_id in ("pt-small", "pt-small", "pt-big"):
        raw.execute(
            "INSERT INTO request_logs (external_user_id, modality, status, channel, app, "
            "service_provider_id, model_id, created_at) "
            "VALUES ('legacy', 'chat', 'ok', 'mcp', 'https://legacy.example', ?, ?, "
            "'2026-11-01T00:00:00')",
            (PROVIDER, model_id),
        )
    raw.commit()
    raw.close()

    sources = client.get("/api/v1/projects/unassigned-logs").json()["items"]
    legacy = next(s for s in sources if s["value"] == "https://legacy.example")
    assert legacy == {"field": "app", "value": "https://legacy.example", "rows": 3,
                      "last_at": "2026-11-01T00:00:00"}

    client.post("/api/v1/projects", json={"id": "pt-legacy", "name": "Legacy"})
    assert client.post(
        "/api/v1/projects/pt-legacy/assign-logs", json={"field": "status", "value": "ok"}
    ).status_code == 400
    card = client.post(
        "/api/v1/projects/pt-legacy/assign-logs",
        json={"field": "app", "value": "https://legacy.example"},
    ).json()
    assert card["assigned"] == 3
    assert [(m["model_id"], m["requests"]) for m in card["log_models"]] == [
        ("pt-small", 2), ("pt-big", 1),
    ]
    remaining = client.get("/api/v1/projects/unassigned-logs").json()["items"]
    assert all(s["value"] != "https://legacy.example" for s in remaining)

    granted = client.put(
        "/api/v1/projects/pt-legacy/models",
        json={"models": [
            {"service_provider_id": m["service_provider_id"], "model_id": m["model_id"]}
            for m in card["log_models"]
        ] + [{"service_provider_id": "nowhere", "model_id": "ghost"}]},
    ).json()
    by_id = {m["model_id"]: m for m in granted["models"]}
    assert by_id["pt-small"]["is_active"] is True
    # A pair with no registry row is kept and says what it is.
    assert by_id["ghost"]["is_active"] is None
    assert client.put(
        "/api/v1/projects/pt-legacy/models", json={"models": [{"model_id": "no-provider"}]}
    ).status_code == 400


# --- replacing a token without the administrator -----------------------------


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _spare_token(client, project_id: str = "pt-one") -> tuple[int, str]:
    issued = client.post(f"/api/v1/projects/{project_id}/tokens", json={"label": "spare"}).json()
    return issued["id"], issued["token"]


def _works(client, token: str) -> bool:
    return client.get("/api/v1/project", headers=_bearer(token)).status_code == 200


def test_the_first_use_of_a_replacement_revokes_the_old_token(client, stage):
    _, old = _spare_token(client)
    r = client.post("/api/v1/project/token", headers=_bearer(old))
    assert r.status_code == 201 and r.headers["cache-control"] == "no-store"
    new = r.json()["token"]
    assert new != old and r.json()["project_id"] == "pt-one"
    assert _works(client, old)          # nothing is lost until the new one is used
    assert _works(client, new) and not _works(client, old)
    assert _works(client, new)
    # Another token of the same project is not touched.
    assert _works(client, stage["tokens"]["one"])


def test_a_lost_answer_is_asked_for_again_with_the_old_token(client, stage):
    _, old = _spare_token(client)
    lost = client.post("/api/v1/project/token", headers=_bearer(old)).json()["token"]
    new = client.post("/api/v1/project/token", headers=_bearer(old)).json()["token"]
    assert not _works(client, lost)
    assert _works(client, new) and not _works(client, old)


def test_revoking_a_token_takes_its_unused_replacement_along(client, stage):
    token_id, old = _spare_token(client)
    new = client.post("/api/v1/project/token", headers=_bearer(old)).json()["token"]
    assert client.delete(f"/api/v1/projects/pt-one/tokens/{token_id}").status_code == 200
    assert not _works(client, old) and not _works(client, new)


def test_a_console_session_has_no_token_to_replace(client, stage):
    assert client.post("/api/v1/project/token").status_code == 400


def test_the_project_is_told_what_is_kept_and_how_much_fits(client, stage, monkeypatch):
    monkeypatch.setattr(get_core().projects, "_log_days", 30)
    me = client.get("/api/v1/project", headers=_as(stage, "one")).json()
    assert "request text" in me["journal"]["keeps"]
    assert me["journal"]["log_days"] == 30 and me["journal"]["file_days"] is None
    for model in me["models"]:
        assert {"context_length", "max_concurrency", "queue_timeout_s"} <= set(model)
        assert model["max_concurrency"] is None and model["queue_timeout_s"] is None


def test_a_capped_connection_names_its_cap_and_its_wait():
    row = SimpleNamespace(max_concurrency=2, queue_timeout_s=None)
    assert _queue_of(row) == {"max_concurrency": 2, "queue_timeout_s": 30.0}
    row.queue_timeout_s = 5
    assert _queue_of(row)["queue_timeout_s"] == 5
    assert _queue_of(None)["max_concurrency"] is None
