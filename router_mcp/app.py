"""FastAPI application: mounts the MCP Streamable-HTTP app and the web UI.

Lifespan chaining is the critical detail: FastMCP's streamable-http app runs a
session manager that MUST be active for /mcp to work. We enter
`mcp.session_manager.run()` inside our own lifespan (after building the core),
and tear the core down on shutdown.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from mcp.server.transport_security import TransportSecuritySettings

from router_mcp.bootstrap import build_core
from router_mcp.config import Settings, load_settings
from router_mcp.domain.caller import CONSOLE, Caller, reset_caller, set_caller
from router_mcp.domain.errors import (
    TOKEN_HINT,
    RouterError,
    TooManyAttempts,
    Unauthenticated,
)
from router_mcp.logging_config import setup_logging
from router_mcp.mcp_server.tools import mcp
from router_mcp.runtime import get_core, set_core
from router_mcp.selfupdate.service import write_pid_file
from router_mcp.web import retention
from router_mcp.web.api import api_router, blob_router
from router_mcp.web.auth import (
    COOKIE_NAME,
    WebAuth,
    auth_router,
    is_open_path,
    login_redirect,
)
from router_mcp.web.brake import Brake
from router_mcp.web.discovery import discovery_router
from router_mcp.web.requests import requests_router
from router_mcp.web.invites import invite_admin_router, invite_router, mask_code
from router_mcp.web.openai_api import openai_router
from router_mcp.web.pages import pages_router
from router_mcp.web.views import error_response, is_openai_path

logger = logging.getLogger(__name__)


async def _drain_request_body(receive) -> None:
    """Consume the request body before answering without it.

    Responding while the body is still in flight makes uvicorn close a
    connection with unread data, which the kernel escalates to a TCP RST — the
    client then sees ECONNRESET instead of our status code. Any early response
    on /mcp must drain first.
    """
    while True:
        message = await receive()
        if message["type"] != "http.request" or not message.get("more_body"):
            return


class McpTrailingSlashMiddleware:
    """Rewrite `/mcp` to `/mcp/` in the scope instead of letting the mounted
    sub-app answer with redirect_slashes' 307.

    That 307 was sent before the request body was read, so uvicorn closed the
    connection on an unconsumed body and the kernel sent a TCP RST. Callers
    POSTing megabyte-scale bodies to /mcp got an instant ECONNRESET — sometimes
    at ~1.5 MB (a race between reading the 307 and the RST), always past the
    ~4 MB that tcp_wmem lets the client buffer. Serving the path directly
    removes the redirect and with it the whole failure mode.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") == "http" and scope.get("path") == "/mcp":
            scope["path"] = "/mcp/"
            raw_path = scope.get("raw_path")
            if raw_path is not None:
                scope["raw_path"] = raw_path + b"/"
        await self.app(scope, receive, send)


Authenticate = Callable[[str], Awaitable[Caller]]
IsLiveToken = Callable[[str], Awaitable[bool]]

# Where a program may come with a project token. Everything else behind the
# gate is a console page, which only a browser session opens.
_API_PREFIXES = ("/api/", "/blobs/")


def _client_address(scope) -> str:
    """Who is on the other end, as the proxy in front reports it (`X-Real-IP`),
    else the peer of the connection. The same reading the login throttle uses."""
    for name, value in scope.get("headers") or []:
        if name == b"x-real-ip" and value:
            return value.decode("latin-1")
    client = scope.get("client")
    return client[0] if client else "?"


def _bearer_token(scope) -> str | None:
    for name, value in scope.get("headers") or []:
        if name == b"authorization":
            scheme, _, token = value.decode("latin-1").partition(" ")
            if scheme.lower() == "bearer" and token.strip():
                return token.strip()
            return None
    return None


class GateMiddleware:
    """The one way in (ADR-0011): who is calling is settled here, once.

    - `/mcp` and `/v1` take a project token and nothing else. Not a console
      session and not an installation with no console login either: these are
      how programs call, and a program is always a project.
    - `/api/*` and `/blobs/*` take a project token, or the console's session.
      With a session (or with no console login configured at all — local
      development) the caller is the operator, booked to the built-in project
      `console`.
    - a console page takes the session; without one it redirects to /login.
    - `/health`, `/login`, the login page's stylesheets, the signed blob
      links, `/llms.txt` and `/.well-known/*` stay open. So do the invitation
      links, `/invite/<code>` and `/api/v1/invite/<code>`: the code is their
      credential and their own handlers check it.

    The resolved caller is published in a ContextVar for the handler; what a
    project token may then *do* is the handler's side (`web/access.py`) and
    the router's (the grant).

    Unknown tokens are counted per client address (`brake`). An address over
    the limit is answered 429 without a lookup, except for a token that is
    live: clients behind one address must not lose their access because a
    neighbour keeps sending a revoked one.

    Raw ASGI, not BaseHTTPMiddleware: streamable HTTP and long CLI runs stream
    their bodies, and a refusal must drain the request first (see
    `_drain_request_body`).
    """

    def __init__(
        self,
        app,
        auth: WebAuth | None,
        authenticate: Authenticate,
        *,
        brake: Brake | None = None,
        is_live_token: IsLiveToken | None = None,
    ) -> None:
        self.app = app
        self.auth = auth
        self.authenticate = authenticate
        self.brake = brake
        self.is_live_token = is_live_token

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if is_open_path(path):
            await self.app(scope, receive, send)
            return

        # The two doors only a program uses: MCP and the OpenAI-shaped API.
        is_mcp = path == "/mcp" or path.startswith("/mcp/") or is_openai_path(path)
        is_api = path.startswith(_API_PREFIXES)
        token = _bearer_token(scope) if (is_mcp or is_api) else None
        if token is not None:
            address = _client_address(scope)
            if await self._braked(address, token):
                await self._refuse(
                    scope, receive, send,
                    TooManyAttempts(
                        "Too many unknown tokens from this address; nothing is looked "
                        "up for it until the ten-minute window closes. Check the token "
                        "before retrying.",
                        retry_after_s=float(self.brake.retry_after(address) or 1),
                        hint=dict(TOKEN_HINT),
                    ),
                )
                return
            try:
                caller = await self.authenticate(token)
            except Unauthenticated as exc:
                if self.brake is not None:
                    self.brake.record(address)
                await self._refuse(scope, receive, send, exc)
                return
            except RouterError as exc:
                await self._refuse(scope, receive, send, exc)
                return
            await self._call_as(caller, scope, receive, send)
            return
        if is_mcp:
            await self._refuse(
                scope, receive, send,
                Unauthenticated("A project token is required: Authorization: Bearer mrp_…"),
            )
            return

        auth = self.auth
        user = None
        if auth is not None:
            user = auth.session_user(Request(scope).cookies.get(COOKIE_NAME))
        if auth is None or user:
            if is_api:
                await self._call_as(replace(CONSOLE, user=user), scope, receive, send)
            else:
                await self.app(scope, receive, send)
            return

        if scope.get("method") == "GET" and not is_api:
            await _drain_request_body(receive)
            query = scope.get("query_string", b"").decode("latin-1")
            response = RedirectResponse(login_redirect(path, query), status_code=303)
            await response(scope, receive, send)
            return
        await self._refuse(
            scope, receive, send,
            Unauthenticated("Нужно войти в консоль или передать токен проекта."),
        )

    async def _braked(self, address: str, token: str) -> bool:
        if self.brake is None or not self.brake.blocked(address):
            return False
        if self.is_live_token is not None and await self.is_live_token(token):
            return False
        return True

    async def _call_as(self, caller: Caller, scope, receive, send) -> None:
        marker = set_caller(caller)
        try:
            await self.app(scope, receive, send)
        finally:
            reset_caller(marker)

    @staticmethod
    async def _refuse(scope, receive, send, exc: RouterError) -> None:
        await _drain_request_body(receive)
        # A client of `/v1` parses OpenAI's error shape, a refusal included.
        response = error_response(exc, openai=is_openai_path(scope.get("path", "")))
        await response(scope, receive, send)


STATIC_DIR = Path(__file__).resolve().parent / "web" / "static"


class RevalidatedStaticFiles(StaticFiles):
    """Static files the browser re-checks on every use.

    `?v=` on the template links busts only the entry module; the imports inside
    it (`../core/api.js`) carry no version, and heuristic caching let browsers
    run month-old halves of the client against a fresh other half. `no-cache`
    means revalidate, not refetch: an unchanged file is one conditional request
    answering 304.
    """

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


async def catalog_sync_loop(core, interval_seconds: int) -> None:
    """Re-read every provider's model list on a timer.

    Providers retire model ids without warning; without this the registry only
    learns about it when a request fails. Failures inside a sync are already
    swallowed per provider, so this loop only guards against unexpected ones.
    """
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            await core.registry.sync_all(force=True)
        except Exception:  # pragma: no cover - the timer must survive anything
            logger.warning("Scheduled catalog sync failed", exc_info=True)


async def fx_refresh_loop(core, interval_seconds: int) -> None:
    """Read the Central Bank's daily rate at start and then on a timer.

    The first read happens here and not while the core is built, so a bank
    that does not answer delays nothing. A failed read is a line in the log:
    requests go on being booked at the last stored rate.
    """
    while True:
        try:
            await core.fx.refresh_quietly()
        except Exception:  # pragma: no cover - the timer must survive anything
            logger.warning("Scheduled FX refresh failed", exc_info=True)
        await asyncio.sleep(interval_seconds)


async def retention_sweep_loop(core, interval_seconds: int) -> None:
    """Apply the retention policy on a timer.

    With both retentions left at 0 this does nothing at all, which is how an
    installation that never configured a policy keeps behaving.
    """
    while True:
        await asyncio.sleep(interval_seconds)
        if not (core.settings.log_retention_days or core.settings.blob_retention_days):
            continue
        try:
            await retention.purge(core)
        except Exception:  # pragma: no cover - the timer must survive anything
            logger.warning("Scheduled retention purge failed", exc_info=True)


# How often the timer looks for summary letters that are due.
REPORT_CHECK_SECONDS = 600


async def report_loop(core, interval_seconds: int = REPORT_CHECK_SECONDS) -> None:
    """Send the projects' daily and weekly summaries as they fall due."""
    while True:
        try:
            await core.reports.send_due()
        except Exception:  # pragma: no cover - the timer must survive anything
            logger.warning("Summary letters failed", exc_info=True)
        try:
            await core.letters.remind_expiring()
        except Exception:  # pragma: no cover - the timer must survive anything
            logger.warning("Expiry letters failed", exc_info=True)
        await asyncio.sleep(interval_seconds)


# A month is closed within the hour after it may be; nothing waits for it.
RENT_CHECK_SECONDS = 3600


async def rent_loop(core, interval_seconds: int = RENT_CHECK_SECONDS) -> None:
    """Close the finished months of the providers paid by the month."""
    while True:
        try:
            await core.rent.close_due()
        except Exception:  # pragma: no cover - the timer must survive anything
            logger.warning("Closing the rent of a month failed", exc_info=True)
        await asyncio.sleep(interval_seconds)


_LOCAL_HOSTS = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
_LOCAL_ORIGINS = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]


def mcp_transport_security(settings: Settings) -> TransportSecuritySettings:
    """The SDK's localhost-only DNS-rebinding guard plus MCP_ALLOWED_HOSTS.

    Behind nginx the Host header is the public domain, which the SDK's default
    list rejects with 421 Invalid Host header. Each extra host is also allowed
    as an https/http Origin, for browser-based clients.
    """
    extra = settings.mcp_allowed_host_list()
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=_LOCAL_HOSTS + extra,
        allowed_origins=_LOCAL_ORIGINS
        + [f"{scheme}://{host}" for host in extra for scheme in ("https", "http")],
    )


def build_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    setup_logging(settings.log_file, settings.log_level)

    # Build the streamable-http ASGI app once; this also instantiates the
    # session manager that the lifespan below must run. The session manager
    # reads transport_security on that first call, so set it before.
    mcp.settings.transport_security = mcp_transport_security(settings)
    mcp_app = mcp.streamable_http_app()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Before anything that can fail or take long: an update runner that
        # stopped the previous process has to know which one came after it.
        write_pid_file(settings)
        core = await build_core(settings)
        set_core(core)
        logger.info(
            "Core ready: providers=%s db=%s", list(core.adapters), settings.db_path
        )
        tasks: list[asyncio.Task] = []
        if settings.catalog_sync_interval_seconds > 0:
            tasks.append(
                asyncio.create_task(
                    catalog_sync_loop(core, settings.catalog_sync_interval_seconds)
                )
            )
        if core.fx is not None and core.fx.fetches and settings.fx_refresh_interval_seconds > 0:
            tasks.append(
                asyncio.create_task(
                    fx_refresh_loop(core, settings.fx_refresh_interval_seconds)
                )
            )
        if settings.retention_sweep_interval_seconds > 0:
            tasks.append(
                asyncio.create_task(
                    retention_sweep_loop(core, settings.retention_sweep_interval_seconds)
                )
            )
        tasks.append(asyncio.create_task(rent_loop(core)))
        if core.notifier is not None and core.notifier.writes_letters:
            tasks.append(asyncio.create_task(report_loop(core)))
        try:
            async with mcp.session_manager.run():
                # An update whose runner is gone gets its outcome here, from
                # the commit this process started on.
                if core.updates is not None:
                    core.updates.startup()
                yield
        finally:
            for task in tasks:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await core.aclose()

    app = FastAPI(title="model-router-mcp", lifespan=lifespan)
    app.state.web_auth = WebAuth.from_settings(settings)
    # Wrong invitation codes, counted per address (web/invites.py).
    app.state.invite_brake = Brake()

    async def authenticate(token: str) -> Caller:
        # Looked up per request: the core is built in the lifespan, after the
        # middleware stack exists.
        return await get_core().projects.authenticate(token)

    async def is_live_token(token: str) -> bool:
        return await get_core().projects.is_live_token(token)

    # Unknown tokens, counted per address. Its own counter, apart from the
    # invitation codes and the console login: a client with a stale token must
    # not close the invitation page for its neighbours, or the other way round.
    app.state.token_brake = Brake()

    # Who is calling: a project token, or the console's session.
    app.add_middleware(
        GateMiddleware, auth=app.state.web_auth, authenticate=authenticate,
        brake=app.state.token_brake, is_live_token=is_live_token,
    )
    # Outermost, so nothing ever sees a slash-less /mcp and redirects it.
    app.add_middleware(McpTrailingSlashMiddleware)

    @app.exception_handler(RouterError)
    async def router_error_handler(request: Request, exc: RouterError) -> JSONResponse:
        """One error shape for the whole API (see web/views.error_envelope).

        Each error class carries its own HTTP status and stable code, so a
        caller can branch on `code` and the console can offer the right next
        action — including "open this failure in the log", which needs the
        `log_id` the router attached on the way out.
        """
        logger.info(
            "API error %s %s -> %s (%s)",
            # An invitation's code is in its address and must not reach the log.
            request.method, mask_code(request.url.path), exc.code, exc,
        )
        return error_response(exc, openai=is_openai_path(request.url.path))

    @app.get("/health")
    async def health() -> dict:
        """Public liveness only.

        The version and the provider inventory used to be here; that is a map of
        the installation handed out before the console login. The console reads the
        same facts from /api/v1/health/summary, behind the gate.
        """
        return {"status": "ok"}

    # MCP Streamable HTTP endpoint (POST/GET to /mcp).
    app.mount("/mcp", mcp_app)

    # Web JSON API + blob serving + pages. `/api/v1` is the contract; the bare
    # `/api` prefix stays so an in-flight page from before a restart does not
    # break mid-session.
    app.include_router(api_router, prefix="/api/v1")
    app.include_router(api_router, prefix="/api", include_in_schema=False)
    app.include_router(invite_admin_router, prefix="/api/v1")
    app.include_router(requests_router, prefix="/api/v1")
    app.include_router(invite_router)
    # The OpenAI-shaped door (ADR-0013): the same router behind other names.
    app.include_router(openai_router)
    app.include_router(blob_router)
    app.include_router(auth_router)
    app.include_router(discovery_router)
    app.include_router(pages_router)
    app.mount("/static", RevalidatedStaticFiles(directory=str(STATIC_DIR)), name="static")

    return app
