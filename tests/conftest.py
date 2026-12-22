"""Shared fixtures.

One app per test session, deliberately: FastMCP's session manager can be run
only once per process (ADR-0003), which is also why production runs a single
uvicorn worker. Every module that needs the HTTP surface shares this client
rather than building a second app that would fail on the second lifespan.
"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from router_mcp.app import build_app
from router_mcp.config import Settings

# Several modules build an app of their own, and building one reads the dollar
# rate from the Central Bank's server unless told not to. Set for the process,
# before any `Settings` is made: no test may depend on that server answering.
os.environ["FX_SOURCE"] = "off"
# The update from the console works on the checkout the tests run from. It is
# tested on temporary repositories (tests/test_selfupdate.py); everywhere else
# it is off, so no app built in a test writes a process id or a request here.
os.environ["SELF_UPDATE"] = "off"


@pytest.fixture(scope="session")
def app_db_path(tmp_path_factory) -> str:
    return str(tmp_path_factory.mktemp("app") / "app.db")


@pytest.fixture(scope="session")
def client(app_db_path, tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("app-data")
    settings = Settings(
        DB_PATH=app_db_path,
        BLOB_DIR=str(tmp_path / "blobs"),
        LOG_FILE=str(tmp_path / "log.txt"),
        # Every credential is cleared explicitly: Settings still reads the repo
        # .env, and a configured adapter would call the real API during tests.
        OPENROUTER_API_KEY=None,
        DEEPSEEK_API_KEY=None,
        ANTHROPIC_API_KEY=None,
        DEEPGRAM_API_KEY=None,
        ELEVENLABS_API_KEY=None,
        YANDEX_API_KEY=None,
        REPLICATE_API_TOKEN=None,
        # This one is a path, not a key, so it was missed while codex-oauth could
        # only generate images and no test asked for one. The moment it also
        # answered text, a chat run in the suite reached the live ChatGPT backend.
        CODEX_AUTH_PATH=None,
        CATALOG_SYNC_INTERVAL_SECONDS=0,
        # The Central Bank's feed is a real server too; the rate is tested on
        # its own with a fake one (tests/test_limits.py).
        FX_SOURCE="off",
        # The console login is tested on its own app (test_web_login.py).
        WEB_AUTH_HTPASSWD=None,
        # A mail server is real too: no letter leaves a test run.
        NOTIFY_SMTP_HOST=None,
    )
    with TestClient(build_app(settings)) as c:
        # Every module shares this app and one client address, and several of
        # them send unknown tokens on purpose. The brake on those is tested on
        # its own (tests/test_token_brake.py), which sets the limit back.
        c.app.state.token_brake.max_failures = 10**9
        yield c
