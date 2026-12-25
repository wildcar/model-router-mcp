"""Who is calling: the project a request arrived as (ADR-0011).

The gate in `app.py` resolves a Bearer token (or a console session) to a
`Caller` and publishes it here before the request reaches a handler. A
ContextVar for the reason `domain/progress.py` gives: MCP tools are called by
FastMCP with a signature we do not own, REST handlers by FastAPI, and a run
submitted through `/runs` executes in a task of its own — a variable set by
whoever accepted the request is the one thing all three inherit.

Two readings, on purpose:

- `current_caller()` is `None` for code that never came through the gate: a
  unit test driving `ModelRouter` directly, a background job of this process.
  The router treats that as unrestricted, because nothing outside the process
  can produce it.
- `require_caller()` is what an entry point calls. It fails closed: a handler
  reached with no caller answers `unauthenticated` instead of running as
  nobody, so a hole in the gate cannot turn into an unrestricted request.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass

from router_mcp.domain.errors import Unauthenticated
from router_mcp.domain.perimeter import FOREIGN

# The built-in project every console run is booked to.
CONSOLE_PROJECT_ID = "console"


@dataclass(frozen=True, slots=True)
class Caller:
    project_id: str
    name: str
    # A console session (or an installation whose console has no login). The
    # operator may use the administrative endpoints; a project token may not.
    operator: bool = False
    # The grant is the whole registry. Only the console project has it.
    all_models: bool = False
    # The widest perimeter the project's requests may reach: a provider beyond
    # it is refused, granted or not (ADR-0011). `foreign` is no border.
    perimeter: str = FOREIGN
    # Roubles the project may spend in a calendar month; None for no limit
    # (wave D). Read by the router before a provider is called.
    limit_rub: float | None = None
    # What the router tells a provider that asks who the application is
    # (OpenRouter's HTTP-Referer / X-Title). Fields of the project record, not
    # of the request: the request-level ones are accepted and ignored.
    app_url: str | None = None
    app_name: str | None = None
    # The console login behind an operator caller, for «кто выдал». None for a
    # project token and for a console without a login.
    user: str | None = None
    # The row of the token the request came with, for replacing that token.
    # None for a console session.
    token_id: int | None = None


CONSOLE = Caller(
    project_id=CONSOLE_PROJECT_ID, name="Консоль", operator=True, all_models=True
)

_caller: ContextVar[Caller | None] = ContextVar("router_caller", default=None)


def set_caller(caller: Caller | None) -> Token:
    return _caller.set(caller)


def reset_caller(token: Token) -> None:
    _caller.reset(token)


def current_caller() -> Caller | None:
    return _caller.get()


def require_caller() -> Caller:
    caller = _caller.get()
    if caller is None:
        raise Unauthenticated("A project token is required: Authorization: Bearer mrp_…")
    return caller
