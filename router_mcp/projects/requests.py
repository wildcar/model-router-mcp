"""What a project may ask for with its token, and how it is decided (wave E).

The project's side is four MCP tools and `/api/v1/project/requests`; the
operator's is `/api/v1/requests` and the «Заявки» screen on top of it. A
request asks for one thing: models, a limit, or an answer in words. While it is
open both sides write in its thread; a decision closes it and applies the
change in the same transaction.

Text a project typed is data to whoever reads it on the operator's side. It is
shown in the thread and is never put into a notice.
"""

from __future__ import annotations

from typing import Any, Callable

from router_mcp.domain.caller import CONSOLE_PROJECT_ID, Caller
from router_mcp.domain.errors import BadRequest, Conflict, NotFound
from router_mcp.projects.invites import clean_pairs
from router_mcp.projects.letters import Letters
from router_mcp.projects.service import _limit
from router_mcp.storage.database import Database
from router_mcp.storage.projects import ProjectRecord
from router_mcp.storage.requests import (
    REQUEST_KINDS,
    REQUEST_STATUSES,
    RequestRecord,
    pairs_json,
)

MAX_MESSAGE_CHARS = 4000
# A token is trusted to ask, not to fill the operator's queue.
MAX_OPEN = 10
MAX_PROJECT_MESSAGES = 50

Notify = Callable[[int, str, str, str], None]


def _pairs(models: list[dict[str, Any]] | None) -> list[tuple[str, str]]:
    return [(m["provider"], m["model_id"]) for m in models or []]


def _names(pairs) -> str:
    return ", ".join(f"{p}/{m}" for p, m in pairs)


class RequestService:
    def __init__(
        self, db: Database, letters: Letters, notify: Notify | None = None
    ) -> None:
        self._db = db
        self._letters = letters
        self._notify = notify

    # --- the project's side --------------------------------------------------
    async def create(
        self,
        caller: Caller,
        kind: str,
        *,
        models_add: Any = None,
        models_remove: Any = None,
        limit_rub: Any = None,
        message: str | None = None,
    ) -> RequestRecord:
        self._must_be_project(caller)
        if kind not in REQUEST_KINDS:
            raise BadRequest(f"`kind` must be one of: {', '.join(REQUEST_KINDS)}")
        text = self._text(message, required=kind == "message")
        if kind != "models" and (models_add or models_remove):
            raise BadRequest("Models are asked for with kind=models; one request, one matter")
        if kind != "limit" and limit_rub is not None:
            raise BadRequest("A limit is asked for with kind=limit; one request, one matter")
        payload: dict[str, Any] = {}
        if kind == "models":
            granted = await self._db.get_granted_pairs(caller.project_id)
            add = clean_pairs(models_add, what="models_add")
            remove = clean_pairs(models_remove, what="models_remove")
            if set(add) & set(remove):
                raise BadRequest("The same model is in `models_add` and `models_remove`")
            foreign = [p for p in remove if p not in granted]
            if foreign:
                raise BadRequest(f"Not in the project's grant: {_names(foreign[:5])}")
            # Whether the registry has such a model is not said here: a token
            # must not be able to list the registry by asking. The operator
            # sees it on the card.
            add = [p for p in add if p not in granted]
            if not add and not remove:
                raise BadRequest(
                    "Nothing to change: name a model that is not granted yet in "
                    "`models_add`, or a granted one in `models_remove`. If you do not "
                    "know the model's name, use kind=message and describe the task"
                )
            payload = {"models_add": pairs_json(add), "models_remove": pairs_json(remove)}
        elif kind == "limit":
            wanted = self._limit(limit_rub)
            project = await self._project(caller.project_id)
            if wanted == project.limit_rub:
                raise BadRequest("This is the limit the project already has")
            payload = {"limit_rub": wanted}
        request = await self._db.create_request(
            caller.project_id, kind, payload, message=text, max_open=MAX_OPEN
        )
        if request is None:
            raise Conflict(
                f"The project already has {MAX_OPEN} open requests; wait for a decision "
                "or withdraw one"
            )
        self._tell(request, "new", "новая заявка")
        await self._letters.request_received(request)
        return request

    async def own(self, caller: Caller, request_id: int) -> RequestRecord:
        """A request of the calling project. Another project's is `not_found`."""
        self._must_be_project(caller)
        request = await self._db.get_request(request_id)
        if request is None or request.project_id != caller.project_id:
            raise NotFound(f"No request {request_id} in this project")
        return request

    async def list_own(self, caller: Caller) -> list[dict[str, Any]]:
        self._must_be_project(caller)
        return [
            self.project_summary(r)
            for r in await self._db.list_requests(project_id=caller.project_id)
        ]

    async def write(self, caller: Caller, request_id: int, text: Any) -> RequestRecord:
        request = await self.own(caller, request_id)
        self._must_be_open(request)
        text = self._text(text, required=True)
        if not await self._db.add_request_message(
            request.id, "project", text, max_messages=MAX_PROJECT_MESSAGES
        ):
            raise Conflict(
                f"Request {request.id} was closed, or already carries "
                f"{MAX_PROJECT_MESSAGES} of the project's messages"
            )
        self._tell(request, "message", "новое сообщение от проекта")
        return await self.own(caller, request_id)

    async def withdraw(self, caller: Caller, request_id: int) -> RequestRecord:
        request = await self.own(caller, request_id)
        if not await self._db.resolve_request(request.id, "withdrawn", by=None):
            self._must_be_open(await self.own(caller, request_id))
        return await self.own(caller, request_id)

    # --- the operator's side ---------------------------------------------------
    async def get(self, request_id: int) -> RequestRecord:
        request = await self._db.get_request(request_id)
        if request is None:
            raise NotFound(f"Заявка №{request_id} не найдена")
        return request

    async def list(
        self, *, project_id: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        if status is not None and status not in REQUEST_STATUSES:
            raise BadRequest(f"Состояние заявки: {', '.join(REQUEST_STATUSES)}")
        return [
            self.summary(r)
            for r in await self._db.list_requests(project_id=project_id, status=status)
        ]

    async def reply(self, request_id: int, text: Any, *, by: str) -> RequestRecord:
        request = await self.get(request_id)
        text = self._text(text, required=True)
        if not await self._db.add_request_message(request.id, "admin", text, author_name=by):
            raise self._decided(await self.get(request_id))
        await self._letters.request_answered(request, text)
        return await self.get(request_id)

    async def approve(
        self,
        request_id: int,
        *,
        by: str,
        edits: dict[str, Any] | None = None,
        message: str | None = None,
    ) -> RequestRecord:
        """Apply the request, as asked or with the operator's edits.

        `edits` holds any of `models_add`, `models_remove` and `limit_rub`, and
        each one given replaces what was asked. A request in words can be
        answered with a change this way too: the operator picks the model.
        """
        request = await self.get(request_id)
        if request.status != "open":
            raise self._decided(request)
        text = self._text(message, required=False)
        edits = edits or {}
        final = dict(request.payload)
        for key in ("models_add", "models_remove"):
            if key in edits:
                final[key] = pairs_json(clean_pairs(edits[key], what=key))
        if "limit_rub" in edits:
            final["limit_rub"] = _limit(edits["limit_rub"])
        add, remove = _pairs(final.get("models_add")), _pairs(final.get("models_remove"))
        if set(add) & set(remove):
            raise BadRequest("Одна и та же модель и добавляется, и убирается")
        await self._must_exist(add)
        resolution = {k: v for k, v in final.items() if k == "limit_rub" or v}
        asked = {k: v for k, v in request.payload.items() if k == "limit_rub" or v}
        done = await self._db.resolve_request(
            request.id,
            "approved" if self._same(asked, resolution) else "changed",
            by=by, add=add, remove=remove,
            limit=(final["limit_rub"],) if "limit_rub" in final else None,
            resolution=resolution, message=text,
        )
        if not done:
            raise self._decided(await self.get(request_id))
        request = await self.get(request_id)
        await self._letters.request_resolved(request, text)
        return request

    async def reject(self, request_id: int, *, by: str, message: Any) -> RequestRecord:
        request = await self.get(request_id)
        if not isinstance(message, str) or not message.strip():
            raise BadRequest("Напишите причину отказа: проект увидит её в заявке")
        text = self._text(message, required=True)
        if not await self._db.resolve_request(request.id, "rejected", by=by, message=text):
            raise self._decided(await self.get(request_id))
        request = await self.get(request_id)
        await self._letters.request_resolved(request, text)
        return request

    async def _must_exist(self, pairs: list[tuple[str, str]]) -> None:
        """A project types model names from memory. Granting a pair the
        registry does not have would read as «одобрено» and answer nothing."""
        live = {
            (m.service_provider_id, m.model_id)
            for m in await self._db.list_registry_models(active_only=True)
        }
        gone = [p for p in pairs if p not in live]
        if gone:
            raise BadRequest(
                f"Этих моделей нет в реестре или они сняты: {_names(gone[:5])}. "
                "Уберите их из списка или выберите другие",
                hint={"kind": "not_in_registry", "models": pairs_json(gone)},
            )

    @staticmethod
    def _same(asked: dict[str, Any], granted: dict[str, Any]) -> bool:
        def key(change: dict[str, Any]):
            return (
                frozenset(_pairs(change.get("models_add"))),
                frozenset(_pairs(change.get("models_remove"))),
                "limit_rub" in change, change.get("limit_rub"),
            )

        return key(asked) == key(granted)

    # --- shared --------------------------------------------------------------
    @staticmethod
    def _must_be_project(caller: Caller) -> None:
        if caller.operator or caller.project_id == CONSOLE_PROJECT_ID:
            raise BadRequest(
                "These calls are made with a project token. The operator works with "
                "/api/v1/requests"
            )

    @staticmethod
    def _must_be_open(request: RequestRecord) -> None:
        if request.status != "open":
            raise Conflict(f"Request {request.id} is {request.status}; open a new one")

    @staticmethod
    def _decided(request: RequestRecord) -> Conflict:
        return Conflict(f"Заявка №{request.id} уже закрыта, состояние «{request.status}»")

    @staticmethod
    def _text(value: Any, *, required: bool) -> str | None:
        if value is not None and not isinstance(value, str):
            raise BadRequest("`message` must be a string")
        text = (value or "").strip()
        if not text:
            if required:
                raise BadRequest("The message is empty")
            return None
        if len(text) > MAX_MESSAGE_CHARS:
            raise BadRequest(f"A message is at most {MAX_MESSAGE_CHARS} characters")
        return text

    @staticmethod
    def _limit(value: Any) -> float | None:
        try:
            return _limit(value)
        except BadRequest:
            raise BadRequest(
                "`limit_rub` is roubles a month, zero or more; null asks for no limit"
            ) from None

    async def _project(self, project_id: str) -> ProjectRecord:
        project = await self._db.get_project(project_id)
        if project is None:
            raise NotFound(f"Проект {project_id!r} не найден")
        return project

    def _tell(self, request: RequestRecord, event: str, words: str) -> None:
        if self._notify is not None:
            self._notify(
                request.id, request.project_id, event,
                f"Заявка №{request.id}, проект {request.project_id}: {words}",
            )

    # --- what each side is shown -----------------------------------------------
    @staticmethod
    def project_summary(request: RequestRecord) -> dict[str, Any]:
        """For the project. Who on the other side decided is not its business:
        a console login is a name of the installation."""
        return {
            "id": request.id,
            "kind": request.kind,
            "status": request.status,
            # "operator": a change the operator made without being asked.
            "opened_by": "operator" if request.opened_by == "admin" else "project",
            "waiting_for": request.waiting_for,
            "asked": request.payload,
            "granted": request.resolution,
            "created_at": request.created_at,
            "resolved_at": request.resolved_at,
            "messages_count": request.messages,
        }

    async def project_view(self, request: RequestRecord) -> dict[str, Any]:
        return self.project_summary(request) | {
            "messages": [
                {
                    "id": m["id"],
                    "from": "operator" if m["author"] == "admin" else "project",
                    "text": m["text"],
                    "at": m["created_at"],
                }
                for m in await self._db.list_request_messages(request.id)
            ]
        }

    @staticmethod
    def summary(request: RequestRecord) -> dict[str, Any]:
        """A row of the operator's queue."""
        return {
            "id": request.id,
            "project_id": request.project_id,
            "kind": request.kind,
            "status": request.status,
            "opened_by": request.opened_by,
            "waiting": request.waiting_for == "operator",
            "asked": request.payload,
            "granted": request.resolution,
            "created_at": request.created_at,
            "resolved_at": request.resolved_at,
            "resolved_by": request.resolved_by,
            "messages": request.messages,
            "last_author": request.last_author,
            "last_message_at": request.last_message_at,
        }

    async def card(self, request_id: int) -> dict[str, Any]:
        """One request as the operator reads it: now against asked."""
        request = await self.get(request_id)
        project = await self._project(request.project_id)
        rows = {
            (m.service_provider_id, m.model_id): m
            for m in await self._db.list_registry_models(active_only=True)
        }
        outside = await self._db.get_external_provider_ids()

        def shown(pair: tuple[str, str]) -> dict[str, Any]:
            model = rows.get(pair)
            return {
                "provider": pair[0],
                "model_id": pair[1],
                "display_name": model.display_name if model else None,
                "tasks": [t.value for t in model.tasks] if model else [],
                "in_registry": model is not None,
                # Granted, it would still be refused: the project may not
                # leave the perimeter.
                "fenced": project.perimeter_only and pair[0] in outside,
            }

        return {
            "request": self.summary(request),
            "project": {
                "id": project.id, "name": project.name,
                "contact_email": project.contact_email,
                "perimeter_only": project.perimeter_only,
                "problem": project.problem(),
            },
            "now": {
                "models": pairs_json(sorted(await self._db.get_granted_pairs(project.id))),
                "limit_rub": project.limit_rub,
            },
            "models_add": [shown(p) for p in _pairs(request.payload.get("models_add"))],
            "models_remove": [shown(p) for p in _pairs(request.payload.get("models_remove"))],
            "messages": await self._db.list_request_messages(request.id),
            "letters": self._letters.reach(project.contact_email),
        }
