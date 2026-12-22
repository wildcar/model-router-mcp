"""Requests over HTTP (ADR-0011, wave E; SPEC «Requests»).

One router, two callers. `/project/requests` is the project's side: marked for
its token and narrowed to its own rows. `/requests` is the operator's and stays
closed to a token by default, like every administrative endpoint. The «Заявки»
screen is built on the second half and adds nothing to it, so an agent signed
in to the console works the queue with the same calls.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from router_mcp.domain.caller import require_caller
from router_mcp.runtime import get_core
from router_mcp.web.access import api_gate, project_api
from router_mcp.web.views import page

requests_router = APIRouter(dependencies=[Depends(api_gate)])


class RequestBody(BaseModel):
    kind: str                                          # models | limit | message
    models_add: list[dict[str, str]] | None = None     # [{provider, model_id}]
    models_remove: list[dict[str, str]] | None = None
    limit_rub: float | None = None                     # kind=limit; null asks for no limit
    message: str | None = None


class MessageBody(BaseModel):
    text: str


class ApproveBody(BaseModel):
    """Empty: as asked. A field that was sent replaces what was asked."""

    models_add: list[dict[str, str]] | None = None
    models_remove: list[dict[str, str]] | None = None
    limit_rub: float | None = None                     # an explicit null: no limit
    message: str | None = None


class RejectBody(BaseModel):
    message: str                                       # the reason, shown to the project


# --- the project's side -------------------------------------------------------


@requests_router.get("/project/requests")
@project_api
async def api_own_requests() -> dict[str, Any]:
    items = await get_core().requests.list_own(require_caller())
    return page(items, total=len(items))


@requests_router.post("/project/requests", status_code=201)
@project_api
async def api_request_change(body: RequestBody) -> dict[str, Any]:
    core = get_core()
    request = await core.requests.create(
        require_caller(), body.kind, models_add=body.models_add,
        models_remove=body.models_remove, limit_rub=body.limit_rub, message=body.message,
    )
    return await core.requests.project_view(request)


@requests_router.get("/project/requests/{request_id}")
@project_api
async def api_own_request(request_id: int) -> dict[str, Any]:
    core = get_core()
    return await core.requests.project_view(
        await core.requests.own(require_caller(), request_id)
    )


@requests_router.post("/project/requests/{request_id}/messages", status_code=201)
@project_api
async def api_reply_own_request(request_id: int, body: MessageBody) -> dict[str, Any]:
    core = get_core()
    return await core.requests.project_view(
        await core.requests.write(require_caller(), request_id, body.text)
    )


@requests_router.post("/project/requests/{request_id}/withdraw")
@project_api
async def api_withdraw_request(request_id: int) -> dict[str, Any]:
    core = get_core()
    return await core.requests.project_view(
        await core.requests.withdraw(require_caller(), request_id)
    )


# --- the operator's side --------------------------------------------------------


def _by() -> str:
    caller = require_caller()
    return caller.user or caller.project_id


@requests_router.get("/requests")
async def api_requests(project: str | None = None, status: str | None = None) -> dict[str, Any]:
    core = get_core()
    items = await core.requests.list(project_id=project, status=status)
    return page(items, total=len(items)) | {
        # Of the whole queue, whatever the filter: it is the navigation's number.
        "waiting": await core.db.count_waiting_requests(),
    }


@requests_router.get("/requests/{request_id}")
async def api_request(request_id: int) -> dict[str, Any]:
    return await get_core().requests.card(request_id)


@requests_router.post("/requests/{request_id}/messages", status_code=201)
async def api_reply_request(request_id: int, body: MessageBody) -> dict[str, Any]:
    core = get_core()
    await core.requests.reply(request_id, body.text, by=_by())
    return await core.requests.card(request_id)


@requests_router.post("/requests/{request_id}/approve")
async def api_approve_request(request_id: int, body: ApproveBody) -> dict[str, Any]:
    core = get_core()
    edits = {
        name: getattr(body, name) for name in body.model_fields_set if name != "message"
    }
    await core.requests.approve(request_id, by=_by(), edits=edits, message=body.message)
    return await core.requests.card(request_id)


@requests_router.post("/requests/{request_id}/reject")
async def api_reject_request(request_id: int, body: RejectBody) -> dict[str, Any]:
    core = get_core()
    await core.requests.reject(request_id, by=_by(), message=body.message)
    return await core.requests.card(request_id)
