"""Invitations over HTTP (ADR-0011, §7a; SPEC «Invitations»).

Two routers, for two kinds of caller.

`invite_admin_router` is the administrator's side: it sits under `/api/v1`
behind the same gate as the rest of the administration, so it takes the console
session and refuses a project token. Everything the «Приглашения» screen does
is one of these calls, which is what lets an agent signed in to the console do
the same work.

`invite_router` is the applicant's side and is open: the code in the address is
the only credential. `/invite/<code>` is a page for a person, a plain form with
no script; `/api/v1/invite/<code>` is the same thing as JSON for a program.
Both end in the same service calls. A wrong code is counted per address, and
after ten of them the address is not looked up for ten minutes.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel

from router_mcp.domain.caller import require_caller
from router_mcp.domain.errors import BadRequest, NotFound, RouterError, TooManyAttempts
from router_mcp.projects.invites import MAX_WAIT_S, TASK_CHOICES, connect_words
from router_mcp.runtime import get_core
from router_mcp.storage.invites import InviteRecord
from router_mcp.web.access import api_gate
from router_mcp.web.auth import _client_ip
from router_mcp.web.brake import Brake
from router_mcp.web.discovery import public_base
from router_mcp.web.labels import TASKS
from router_mcp.web.pages import STATIC_VERSION, templates
from router_mcp.web.views import page

INVITE_PAGE_PREFIX = "/invite/"
INVITE_API_PREFIX = "/api/v1/invite/"

# An application is a dozen short fields. Anything longer is not one.
MAX_BODY_BYTES = 64 * 1024

# A held GET looks at the invitation this often; past MAX_HELD of them at once
# the next is answered straight away.
WAIT_STEP_S = 1.0
MAX_HELD = 20

# The link is a secret that travels in an address: keep it out of caches, out
# of the Referer of whatever the page links to, and out of search indexes.
_PRIVATE = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
}

# The page is open to whoever holds a link and shows text two parties typed.
# It loads its two stylesheets and nothing else, and is never framed.
_PAGE_HEADERS = _PRIVATE | {
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; form-action 'self'; "
                               "frame-ancestors 'none'; base-uri 'none'",
    "X-Frame-Options": "DENY",
}

_CODE_IN_PATH = re.compile(r"(/invite/)[^/?#]+")


def mask_code(path: str) -> str:
    """A path that is safe to write to a log: the code replaced by a mark."""
    return _CODE_IN_PATH.sub(r"\1…", path)


def _brake(request: Request) -> Brake:
    brake = getattr(request.app.state, "invite_brake", None)
    if brake is None:
        brake = request.app.state.invite_brake = Brake()
    return brake


async def _invite(request: Request, code: str) -> InviteRecord:
    brake = _brake(request)
    ip = _client_ip(request)
    if brake.blocked(ip):
        raise TooManyAttempts(
            "Too many wrong invitation codes from this address; wait up to ten minutes",
            retry_after_s=float(brake.retry_after(ip) or 1),
        )
    try:
        return await get_core().invites.by_code(code)
    except NotFound:
        brake.record(ip)
        raise


def _too_large(request: Request) -> bool:
    declared = request.headers.get("content-length", "")
    return declared.isdigit() and int(declared) > MAX_BODY_BYTES


async def _json_body(request: Request) -> Any:
    """The body as JSON, read with a cap: this route has no token in front of it."""
    if _too_large(request):
        raise BadRequest(f"The body is larger than {MAX_BODY_BYTES // 1024} KB")
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise BadRequest(f"The body is larger than {MAX_BODY_BYTES // 1024} KB")
    if not body.strip():
        return {}
    try:
        return json.loads(body)
    except ValueError:
        raise BadRequest("The body is not JSON") from None


def _urls(request: Request, code: str) -> dict[str, str]:
    base = public_base(request)
    return {
        "path": f"{INVITE_PAGE_PREFIX}{code}",
        "url": f"{base}{INVITE_PAGE_PREFIX}{code}",
        "api_url": f"{base}{INVITE_API_PREFIX}{code}",
    }


# --- the administrator's side ---------------------------------------------

invite_admin_router = APIRouter(dependencies=[Depends(api_gate)])


class InviteBody(BaseModel):
    note: str = ""
    days: int | None = None                       # how long the link lives; 7 by default
    offered: list[dict[str, str]] | None = None   # [{service_provider_id | provider, model_id}]
    application: dict[str, Any] | None = None     # fields the administrator fills in advance


class InvitePatch(BaseModel):
    """Only the fields that were sent are written."""

    note: str | None = None
    days: int | None = None
    offered: list[dict[str, str]] | None = None
    application: dict[str, Any] | None = None


class MessageBody(BaseModel):
    text: str


class DecisionBody(BaseModel):
    # The administrator's last word on any field of the application: the
    # identifier the applicant left empty, a shorter list of models.
    application: dict[str, Any] | None = None
    message: str | None = None
    # On approval only: roubles the new project may spend in a month. Not a
    # field of the application, so the applicant neither sees nor sets it;
    # left out, the project starts without a limit, as before.
    limit_rub: float | None = None


def _by() -> str:
    caller = require_caller()
    return caller.user or caller.project_id


@invite_admin_router.get("/invites")
async def api_invites() -> dict[str, Any]:
    items = await get_core().invites.list()
    return page(items, total=len(items)) | {
        "waiting": sum(1 for item in items if item["waiting"]),
    }


@invite_admin_router.post("/invites", status_code=201)
async def api_create_invite(request: Request, body: InviteBody) -> dict[str, Any]:
    """Issue an invitation. `code` and the addresses built from it are in this
    answer and nowhere else: the installation keeps a fingerprint."""
    core = get_core()
    invite, code = await core.invites.create(
        note=body.note, days=body.days, offered=body.offered,
        application=body.application, by=_by(),
    )
    return await core.invites.card(invite.id) | {"code": code} | _urls(request, code)


@invite_admin_router.get("/invites/{invite_id}")
async def api_invite(invite_id: int) -> dict[str, Any]:
    return await get_core().invites.card(invite_id)


@invite_admin_router.patch("/invites/{invite_id}")
async def api_patch_invite(invite_id: int, body: InvitePatch) -> dict[str, Any]:
    changes = {name: getattr(body, name) for name in body.model_fields_set}
    if not changes:
        raise BadRequest("Nothing to update")
    core = get_core()
    await core.invites.update(invite_id, changes)
    return await core.invites.card(invite_id)


@invite_admin_router.post("/invites/{invite_id}/link")
async def api_new_invite_link(request: Request, invite_id: int) -> dict[str, Any]:
    """A new code for the same invitation; the old link stops working."""
    core = get_core()
    _invite_row, code = await core.invites.new_link(invite_id)
    return await core.invites.card(invite_id) | {"code": code} | _urls(request, code)


@invite_admin_router.post("/invites/{invite_id}/messages", status_code=201)
async def api_reply_invite(invite_id: int, body: MessageBody) -> dict[str, Any]:
    core = get_core()
    await core.invites.reply(invite_id, body.text, by=_by())
    return await core.invites.card(invite_id)


@invite_admin_router.post("/invites/{invite_id}/approve")
async def api_approve_invite(invite_id: int, body: DecisionBody) -> dict[str, Any]:
    """Create the project and its grant. The token is not issued here and is
    never in an answer to the administrator: the holder of the link collects it."""
    core = get_core()
    await core.invites.approve(
        invite_id, body.application, by=_by(), message=body.message,
        limit_rub=body.limit_rub,
    )
    return await core.invites.card(invite_id)


@invite_admin_router.post("/invites/{invite_id}/reject")
async def api_reject_invite(invite_id: int, body: DecisionBody) -> dict[str, Any]:
    core = get_core()
    await core.invites.reject(invite_id, by=_by(), message=body.message)
    return await core.invites.card(invite_id)


@invite_admin_router.delete("/invites/{invite_id}")
async def api_revoke_invite(invite_id: int) -> dict[str, Any]:
    core = get_core()
    await core.invites.revoke(invite_id, by=_by())
    return await core.invites.card(invite_id)


# --- the applicant's side: JSON -----------------------------------------------

invite_router = APIRouter()


async def _view(request: Request, code: str, invite: InviteRecord) -> JSONResponse:
    base = public_base(request)
    view = await get_core().invites.view(
        invite, base=base, self_url=f"{base}{INVITE_API_PREFIX}{code}",
        page_url=f"{base}{INVITE_PAGE_PREFIX}{code}",
    )
    return JSONResponse(view, headers=_PRIVATE)


@invite_router.get(INVITE_API_PREFIX + "{code}", include_in_schema=False)
async def invite_read(request: Request, code: str) -> JSONResponse:
    """The view. `?wait=N` holds the answer up to N seconds for news."""
    invite = await _invite(request, code)
    wait = request.query_params.get("wait", "0")
    if not (wait.isascii() and wait.isdigit()):
        raise BadRequest(f"`wait` is whole seconds, 0 to {MAX_WAIT_S}")
    if int(wait[:6]):
        invite = await _news(request, code, invite, min(int(wait[:6]), MAX_WAIT_S))
    return await _view(request, code, invite)


async def _news(
    request: Request, code: str, invite: InviteRecord, seconds: int
) -> InviteRecord:
    """Hold until the state changes, the administrator writes, or time is up.

    The code is looked up anew each time, so a link revoked meanwhile stops
    here as it would anywhere else.
    """
    core, state = get_core(), request.app.state
    held = getattr(state, "invite_waits", 0)
    if held >= MAX_HELD:
        return invite
    status = invite.status
    said = await core.db.count_invite_messages(invite.id, "admin")
    deadline = time.monotonic() + seconds
    state.invite_waits = getattr(state, "invite_waits", 0) + 1
    try:
        while invite.status == status and status in ("open", "submitted"):
            left = deadline - time.monotonic()
            if left <= 0 or await request.is_disconnected():
                break
            await asyncio.sleep(min(WAIT_STEP_S, left))
            invite = await core.invites.by_code(code)
            if await core.db.count_invite_messages(invite.id, "admin") != said:
                break
    finally:
        state.invite_waits -= 1
    return invite


@invite_router.put(INVITE_API_PREFIX + "{code}/application", include_in_schema=False)
async def invite_save(request: Request, code: str) -> JSONResponse:
    invite = await _invite(request, code)
    invite = await get_core().invites.save(invite, await _json_body(request))
    return await _view(request, code, invite)


@invite_router.post(INVITE_API_PREFIX + "{code}/messages", include_in_schema=False)
async def invite_ask(request: Request, code: str) -> JSONResponse:
    invite = await _invite(request, code)
    body = await _json_body(request)
    text = body.get("text") if isinstance(body, dict) else None
    await get_core().invites.ask(invite, text)
    return await _view(request, code, invite)


@invite_router.post(INVITE_API_PREFIX + "{code}/submit", include_in_schema=False)
async def invite_submit(request: Request, code: str) -> JSONResponse:
    invite = await _invite(request, code)
    return await _view(request, code, await get_core().invites.submit(invite))


@invite_router.post(INVITE_API_PREFIX + "{code}/token", include_in_schema=False)
async def invite_token(request: Request, code: str) -> JSONResponse:
    """The project's token, once. The second call answers `conflict`."""
    invite = await _invite(request, code)
    core = get_core()
    claimed = await core.invites.claim(invite)
    base = public_base(request)
    return JSONResponse(
        {
            "token": claimed["token"],
            "project_id": claimed["project_id"],
            "note": "Shown once and stored nowhere. Write it into the application's "
                    "configuration now; do not print it into a chat or a log.",
            "connect": connect_words(base),
        },
        headers=_PRIVATE,
    )


# --- the applicant's side: a page ---------------------------------------------

# What the page says when the service refuses, by error code. The message of
# the error itself is English, written for a program.
_PAGE_ERRORS = {
    "not_found": "Приглашение не найдено. Проверьте ссылку или попросите у "
                 "администратора новую.",
    "invite_expired": "Срок приглашения истёк. Попросите у администратора новое.",
    "too_many_attempts": "Слишком много неверных ссылок с вашего адреса. Подождите "
                         "десять минут.",
}

_STATE_WORDS = {
    "open": "Заявка заполняется",
    "submitted": "Заявка у администратора",
    "approved": "Заявка одобрена",
    "claimed": "Токен получен, приглашение использовано",
    "rejected": "Заявка отклонена",
}


def _gone(request: Request, exc: RouterError) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "invite.html",
        {
            "version": STATIC_VERSION,
            "gone": _PAGE_ERRORS.get(exc.code, "Приглашение сейчас недоступно."),
        },
        status_code=exc.http_status,
        headers=_PAGE_HEADERS,
    )


async def _page(
    request: Request,
    code: str,
    invite: InviteRecord,
    *,
    error: str = "",
    draft: dict[str, Any] | None = None,
    token: dict[str, Any] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    core = get_core()
    fields = await core.invites.fields()
    application = dict(invite.application)
    if draft:
        # What the person just typed, kept on screen next to why it was refused.
        application.update(draft)
    chosen = {
        (m.get("provider"), m.get("model_id"))
        for m in application.get("models") or []
        if isinstance(m, dict)
    }
    messages = await core.db.list_invite_messages(invite.id)
    base = public_base(request)
    return templates.TemplateResponse(
        request,
        "invite.html",
        {
            "version": STATIC_VERSION,
            "gone": "",
            "code": code,
            "invite": invite,
            "state_words": _STATE_WORDS.get(invite.status, invite.status),
            "fields": {spec.name: spec for spec in fields},
            "application": application,
            "missing": await core.invites.missing(invite.application),
            "labels": {spec.name: spec.label for spec in fields},
            "tasks": TASK_CHOICES,
            "task_labels": TASKS,
            "offered": [
                m | {"chosen": (m["provider"], m["model_id"]) in chosen}
                for m in await core.invites.offered_models(invite)
            ],
            "messages": messages,
            # Whether an answer also goes out by mail.
            "mail": core.notifier is not None and core.notifier.writes_letters,
            "decision_usually": core.invites.decision_usually,
            "error": error,
            "token": token,
            "base": base,
            "api_url": f"{base}{INVITE_API_PREFIX}{code}",
        },
        status_code=status_code,
        headers=_PAGE_HEADERS,
    )


def _problem(exc: RouterError, labels: dict[str, str]) -> str:
    """A refusal in the page's language. The service speaks English to
    programs; here the field is named the way the form names it."""
    hint = exc.hint or {}
    if hint.get("missing"):
        names = ", ".join(f"«{labels.get(name, name)}»" for name in hint["missing"])
        return f"Заявка не заполнена до конца. Не хватает: {names}."
    if hint.get("field"):
        return f"Проверьте поле «{labels.get(hint['field'], hint['field'])}»: {exc}"
    if exc.code == "conflict":
        return "Это действие сейчас недоступно. Обновите страницу: состояние приглашения могло измениться."
    return str(exc)


def _form_fields(form, names: set[str]) -> dict[str, Any]:
    """The application as the form sent it. An empty input clears the field."""
    out: dict[str, Any] = {}
    for name in ("name", "project_id", "contact_email", "purpose", "volume",
                 "expires_at", "interface", "app_url", "app_name"):
        if name in names:
            out[name] = str(form.get(name) or "").strip() or None
    if "perimeter" in names:
        out["perimeter"] = str(form.get("perimeter") or "") or None
    out["tasks"] = [str(v) for v in form.getlist("tasks")] or None
    models = []
    for value in form.getlist("models"):
        provider, _, model_id = str(value).partition("|")
        models.append({"provider": provider, "model_id": model_id})
    out["models"] = models or None
    return out


async def _form(request: Request):
    if _too_large(request) or not request.headers.get("content-length", "").isdigit():
        raise BadRequest("Форма слишком большая")
    return await request.form()


def _back(code: str) -> RedirectResponse:
    return RedirectResponse(f"{INVITE_PAGE_PREFIX}{code}", status_code=303, headers=_PRIVATE)


@invite_router.get(INVITE_PAGE_PREFIX + "{code}", include_in_schema=False)
async def invite_page(request: Request, code: str) -> Response:
    try:
        invite = await _invite(request, code)
    except RouterError as exc:
        return _gone(request, exc)
    return await _page(request, code, invite)


@invite_router.post(INVITE_PAGE_PREFIX + "{code}", include_in_schema=False)
async def invite_page_save(request: Request, code: str) -> Response:
    """Save the form; with the «Отправить» button, save and submit."""
    try:
        invite = await _invite(request, code)
    except RouterError as exc:
        return _gone(request, exc)
    core = get_core()
    labels = {spec.name: spec.label for spec in await core.invites.fields()}
    draft: dict[str, Any] = {}
    try:
        form = await _form(request)
        draft = _form_fields(form, set(labels))
        invite = await core.invites.save(invite, draft)
        if form.get("do") == "submit":
            await core.invites.submit(invite)
    except RouterError as exc:
        return await _page(
            request, code, invite, error=_problem(exc, labels), draft=draft,
            status_code=exc.http_status,
        )
    return _back(code)


@invite_router.post(INVITE_PAGE_PREFIX + "{code}/message", include_in_schema=False)
async def invite_page_ask(request: Request, code: str) -> Response:
    try:
        invite = await _invite(request, code)
    except RouterError as exc:
        return _gone(request, exc)
    try:
        form = await _form(request)
        text = str(form.get("text") or "").strip()
        if not text:
            raise BadRequest("Напишите сообщение.")
        await get_core().invites.ask(invite, text)
    except RouterError as exc:
        return await _page(
            request, code, invite, error=_problem(exc, {}), status_code=exc.http_status
        )
    return _back(code)


@invite_router.post(INVITE_PAGE_PREFIX + "{code}/token", include_in_schema=False)
async def invite_page_token(request: Request, code: str) -> Response:
    """Show the token. This page is the only time it exists on a screen."""
    try:
        invite = await _invite(request, code)
    except RouterError as exc:
        return _gone(request, exc)
    core = get_core()
    try:
        claimed = await core.invites.claim(invite)
    except RouterError as exc:
        return await _page(
            request, code, invite, error=_problem(exc, {}), status_code=exc.http_status
        )
    return await _page(request, code, await core.invites.get(invite.id), token=claimed)
