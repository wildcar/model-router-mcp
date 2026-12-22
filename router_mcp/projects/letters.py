"""Letters to a project's contact and to an applicant (ADR-0011, wave E).

Every letter here follows something the operator did, a request the project
itself made with its token, or a date coming near. None can be caused by
somebody who only typed an address: an applicant who submits an application
gets nothing, because the address in it is unproven and the service must not
become a way to write to strangers. The first letter goes when the
administrator answers, and that is the administrator's act.

What a letter never carries: a token, an invitation link (the router keeps only
its fingerprint) and the address of the console. The operator's own words do
travel in it, so that a question can be read without opening anything.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from router_mcp.storage.database import Database
from router_mcp.storage.invites import InviteRecord
from router_mcp.storage.projects import ProjectRecord
from router_mcp.storage.requests import RequestRecord

if TYPE_CHECKING:
    from router_mcp.notify.service import Notifier

logger = logging.getLogger(__name__)

# How long before the last day the project hears that it ends.
EXPIRY_NOTICE_DAYS = 7
_MODELS_SHOWN = 30


def _limit_words(value: Any) -> str:
    from router_mcp.notify.service import _rub

    return "без лимита" if value is None else f"{_rub(float(value))} в месяц"


def change_lines(change: dict[str, Any]) -> list[str]:
    """What was asked or granted, one line a fact."""
    lines: list[str] = []
    for key, words in (("models_add", "Добавлены модели"), ("models_remove", "Убраны модели")):
        models = change.get(key) or []
        if models:
            names = ", ".join(
                f"{m['provider']}/{m['model_id']}" for m in models[:_MODELS_SHOWN]
            )
            more = len(models) - _MODELS_SHOWN
            lines.append(f"{words}: {names}" + (f" и ещё {more}" if more > 0 else ""))
    if "limit_rub" in change:
        lines.append(f"Лимит: {_limit_words(change['limit_rub'])}")
    return lines


def _quoted(text: str | None) -> list[str]:
    return ["", "Сообщение администратора:", text.strip()] if text and text.strip() else []


class Letters:
    def __init__(self, db: Database, notifier: "Notifier | None") -> None:
        self._db = db
        self._notifier = notifier

    def reach(self, email: str | None) -> dict[str, Any]:
        """Whether a letter would go, for the card that promises one."""
        return {
            "server": self._notifier is not None and self._notifier.writes_letters,
            "to": email or None,
        }

    def _send(self, to: str | None, subject: str, lines: list[str], *, about: str) -> None:
        if self._notifier is None or not to:
            return
        self._notifier.letter_later(
            to, f"[{self._notifier.service_name}] {subject}", lines, about=about
        )

    # --- an invitation -------------------------------------------------------
    def invite_answered(self, invite: InviteRecord, text: str) -> None:
        self._invite(
            invite, "ответ администратора",
            ["Администратор сервиса написал вам по вашей заявке.", *_quoted(text), "",
             "Ответить можно на странице приглашения: откройте ссылку, которую вам прислали."],
        )

    def invite_approved(self, invite: InviteRecord, text: str | None) -> None:
        until = f" Ссылка действует до {invite.expires_at[:10]}." if invite.expires_at else ""
        self._invite(
            invite, "заявка одобрена",
            ["Ваша заявка на доступ к сервису одобрена.", *_quoted(text), "",
             "Заберите токен проекта на странице приглашения, по ссылке, которую вам "
             f"прислали. Токен показывается один раз.{until}"],
        )

    def invite_rejected(self, invite: InviteRecord, text: str | None) -> None:
        self._invite(
            invite, "заявка отклонена",
            ["Ваша заявка на доступ к сервису отклонена.", *_quoted(text)],
        )

    def _invite(self, invite: InviteRecord, what: str, lines: list[str]) -> None:
        self._send(
            invite.application.get("contact_email"), f"приглашение №{invite.id}: {what}", lines,
            about=f"invite-{invite.id}",
        )

    # --- a project's request -------------------------------------------------
    async def request_received(self, request: RequestRecord) -> None:
        await self._request(
            request, "получена",
            ["Запрос передан администратору. Решение придёт на этот адрес."],
        )

    async def request_answered(self, request: RequestRecord, text: str) -> None:
        await self._request(
            request, "ответ администратора",
            ["Администратор написал по вашему запросу.", *_quoted(text), "",
             f"Ответить можно с токеном проекта: reply_request, request_id={request.id}."],
        )

    async def request_resolved(self, request: RequestRecord, text: str | None) -> None:
        if request.status == "rejected":
            what, lines = "отклонена", ["Запрос отклонён."]
        else:
            applied = change_lines(request.resolution or {})
            what = "одобрена" if request.status == "approved" else "одобрена с изменениями"
            lines = [
                "Запрос одобрен." if request.status == "approved"
                else "Запрос одобрен с изменениями администратора.",
                *applied,
            ]
            if applied:
                lines.append("Изменения уже действуют.")
        await self._request(request, what, [*lines, *_quoted(text)])

    async def _request(self, request: RequestRecord, what: str, lines: list[str]) -> None:
        project = await self._db.get_project(request.project_id)
        if project is None:
            return
        self._send(
            project.contact_email, f"проект {project.id}: заявка №{request.id} {what}",
            [f"Проект «{project.name}» ({project.id}), заявка №{request.id}.", *lines],
            about=project.id,
        )

    # --- a token -------------------------------------------------------------
    async def token_changed(self, project: ProjectRecord, row: dict[str, Any], *, issued: bool) -> None:
        """Said to the contact so that a token nobody expected is noticed. The
        prefix tells two tokens apart; the token itself is never here."""
        label = f" ({row['label']})" if row.get("label") else ""
        name = f"{row['prefix']}…{label}"
        lines = [f"Проект «{project.name}» ({project.id})."]
        if issued:
            lines += [
                f"Выпущен новый токен, начинается с {name}.",
                "Самого токена в письме нет: он показан один раз тому, кто его выпустил. "
                "Если вы его не ждали, напишите администратору сервиса.",
            ]
        else:
            lines += [
                f"Отозван токен, который начинается с {name}.",
                "Программы с этим токеном получают ошибку unauthenticated.",
            ]
        self._send(
            project.contact_email,
            f"проект {project.id}: {'выпущен новый токен' if issued else 'токен отозван'}",
            lines, about=project.id,
        )

    # --- a date coming near --------------------------------------------------
    async def remind_expiring(self, now: datetime | None = None) -> list[str]:
        """One letter for each last day, a week ahead. A date that was moved
        is a new one. Returns the projects written to."""
        if self._notifier is None or not self._notifier.writes_letters:
            return []
        now = now or datetime.now(timezone.utc)
        today = now.astimezone(timezone.utc).date()
        sent: list[str] = []
        for item in await self._db.list_projects():
            to, last_day = item["contact_email"], (item["expires_at"] or "")[:10]
            if item["status"] != "active" or not to or not last_day:
                continue
            try:
                left = date.fromisoformat(last_day) - today
            except ValueError:
                continue
            if not timedelta(0) <= left <= timedelta(days=EXPIRY_NOTICE_DAYS):
                continue
            if not await self._db.claim_project_notice(item["id"], "expires", last_day):
                continue
            try:
                await self._notifier.send_letter(
                    to,
                    f"[{self._notifier.service_name}] проект {item['id']}: срок действия "
                    f"заканчивается {last_day}",
                    [
                        f"Проект «{item['name']}» ({item['id']}) работает по {last_day} "
                        "включительно, время UTC.",
                        "После этого запросы с его токенами будут получать ошибку "
                        "project_suspended.",
                        "Если проект нужен дольше, попросите администратора продлить срок: "
                        "инструмент request_change, kind=message.",
                    ],
                )
                sent.append(item["id"])
            except Exception as exc:
                logger.warning("Expiry letter to project %s failed: %s", item["id"], exc)
                await self._db.release_project_notice(item["id"], "expires", last_day)
        return sent
