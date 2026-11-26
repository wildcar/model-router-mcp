"""What a project token may do on the web API (ADR-0011).

The gate in `app.py` settles *who* is calling. This settles which endpoints a
project may reach at all, and it fails closed: an endpoint is operator-only
unless it says otherwise. Marking is done on the handler itself, next to the
code a reader is looking at, so adding an administrative endpoint and
forgetting to protect it is not a mistake that can be made — forgetting the
mark only keeps projects out.

What a project then *sees* through an open endpoint (its own models, its own
spend, its own runs) is narrowed inside each handler with the helpers below.
"""

from __future__ import annotations

from typing import Callable, TypeVar

from fastapi import Request

from router_mcp.domain.caller import Caller, require_caller
from router_mcp.domain.errors import OperatorOnly

F = TypeVar("F", bound=Callable)


def project_api(handler: F) -> F:
    """Mark a handler as reachable with a project token."""
    handler.__project_api__ = True  # type: ignore[attr-defined]
    return handler


def api_gate(request: Request) -> Caller:
    """Router-level dependency: a caller there must be, and a project token
    only gets as far as the handlers marked for it."""
    caller = require_caller()
    if caller.operator:
        return caller
    if getattr(request.scope.get("endpoint"), "__project_api__", False):
        return caller
    raise OperatorOnly(
        "This endpoint administers the installation; a project token cannot use it"
    )


def own_project() -> str | None:
    """The project a read is narrowed to. None for the operator, who sees all."""
    caller = require_caller()
    return None if caller.operator else caller.project_id
