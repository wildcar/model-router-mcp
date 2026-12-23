"""Three perimeters: local, national, foreign (ADR-0011, wave B; SPEC 57)."""

from __future__ import annotations

import sqlite3

import pytest

from router_mcp.domain.errors import OutsidePerimeter
from router_mcp.domain.perimeter import (
    PERIMETERS,
    beyond,
    clean_perimeter,
    project_perimeter,
    provider_perimeter,
)
from router_mcp.projects.invites import clean_application
from router_mcp.storage.database import Database
from tests.test_openai_compat import _chat, _priced, _project, _router, calling_as


def test_each_border_contains_the_nearer_ones():
    reach = {b: [p for p in PERIMETERS if not beyond(p, b)] for b in PERIMETERS}
    assert reach == {
        "internal": ["internal"], "national": ["internal", "national"],
        "foreign": ["internal", "national", "foreign"],
    }


@pytest.mark.parametrize("stored", ["external", "", None, "dmz", "foreign"])
def test_a_provider_nobody_placed_is_abroad(stored):
    assert provider_perimeter(stored) == "foreign"
    assert beyond(stored, "national") and not beyond(stored, "foreign")


def test_the_old_words_are_understood():
    assert clean_perimeter("external") == "foreign" and clean_perimeter("dmz") is None
    # The flag decides whether there is a border at all: an older build that
    # clears or sets it is not overruled by a column it does not know.
    assert project_perimeter(1, None) == "internal" and project_perimeter(0, None) == "foreign"
    assert project_perimeter(1, "national") == "national"
    assert project_perimeter(0, "national") == "foreign"
    assert project_perimeter(1, "foreign") == "internal"
    assert clean_application({"perimeter_only": True}, offered=None) == {"perimeter": "internal"}
    assert clean_application({"perimeter_only": False}, offered=None) == {"perimeter": "foreign"}


async def _three(tmp_path):
    db, router, adapters = await _router(
        tmp_path, [_priced("near", 1e-7, "inside"), _priced("far", 1e-9, "gateway")]
    )
    adapters["home"] = type(adapters["inside"])("home")
    await db.upsert_service_provider("home", "Home", "x", None, perimeter="national")
    await db.upsert_registry_model(_priced("mid", 1e-8, "home"))
    return db, router, adapters


async def test_a_national_project_leaves_the_network_and_not_the_country(tmp_path):
    db, router, adapters = await _three(tmp_path)
    pairs = [("inside", "near"), ("home", "mid"), ("gateway", "far")]
    served = {}
    for border in PERIMETERS:
        with calling_as(await _project(db, border, pairs, border)):
            for model in ("near", "mid", "far"):
                try:
                    await router.dispatch(_chat(model_id=model))
                    served.setdefault(border, []).append(model)
                except OutsidePerimeter as exc:
                    assert exc.hint["perimeter"] == border
            # Without a model the cheapest one is taken, and never past the border.
            free = await router.dispatch(_chat())
            assert free.response.model_id in served[border]
    assert served == {
        "internal": ["near"], "national": ["near", "mid"], "foreign": ["near", "mid", "far"],
    }
    await db.close()


async def test_an_older_project_keeps_its_border(tmp_path):
    path = str(tmp_path / "old.db")
    db = Database(path)
    await db.init()
    await db.create_project("shut", "Shut", perimeter="internal")
    await db.create_project("open", "Open")
    await db.upsert_service_provider("gw", "GW", "x", None)
    await db.close()
    raw = sqlite3.connect(path)
    raw.execute("ALTER TABLE projects DROP COLUMN perimeter")
    raw.execute("UPDATE service_providers SET perimeter = 'external'")
    raw.commit()
    raw.close()
    db = Database(path)
    await db.init()
    assert (await db.get_project("shut")).perimeter == "internal"
    assert (await db.get_project("open")).perimeter == "foreign"
    assert (await db.get_service_provider("gw")).perimeter == "foreign"
    changed = await db.update_project("open", {"perimeter": "national"})
    assert changed.perimeter == "national"
    # What a rolled-back build would read: confined, so it fails closed.
    row = await db._fetchone("SELECT perimeter_only FROM projects WHERE id = 'open'")
    assert row["perimeter_only"] == 1
    await db.close()


def test_the_border_is_set_on_the_card(client):
    made = client.post("/api/v1/projects", json={
        "id": "pm-home", "name": "Home", "perimeter": "national"})
    assert made.status_code == 201, made.text
    card = made.json()
    assert card["project"]["perimeter"] == "national" and not card["project"]["perimeter_only"]
    assert "openrouter" in card["outside_providers"]
    assert not {"yandex", "local"} & set(card["outside_providers"])
    path = "/api/v1/projects/pm-home"
    assert client.patch(path, json={"perimeter": "moon"}).status_code == 400
    assert client.patch(path, json={"perimeter": None}).status_code == 400
    # The older field still means what it meant.
    assert client.patch(path, json={"perimeter_only": True}).json()["project"]["perimeter"] == "internal"
    opened = client.patch(path, json={"perimeter": "foreign"}).json()
    assert opened["project"]["perimeter"] == "foreign" and opened["outside_providers"] == []
    client.patch(path, json={"status": "closed"})


async def test_an_application_from_before_reads_as_a_perimeter(tmp_path):
    from router_mcp.storage.invites import _application

    assert _application({"name": "x", "perimeter_only": True}) == {
        "name": "x", "perimeter": "internal"}
    assert _application({"perimeter_only": False})["perimeter"] == "foreign"
