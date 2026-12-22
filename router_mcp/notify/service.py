"""Which failures reach the operator, and in what words.

Three filters stand between a failed run and a message, in this order:

1. **Muted codes.** `NOTIFY_MUTE_CODES` lists the error codes that are a
   property of the request rather than of the service — a refused picture
   (`content_filter`), a `max_tokens` too small (`response_truncated`), a model
   that now and then answers with nothing (`empty_response`). They
   stay in the log, where the journal's status filter finds them.
2. **Muted apps and callers.** A test bench or a client known to send garbage
   can be excluded by `request_logs.app` or by `external_user_id`.
3. **One message per failure kind per window.** The key is (code, provider,
   model); repeats inside `NOTIFY_COOLDOWN_SECONDS` are counted, not sent, and
   the count rides along on the next message («ещё 12 таких за 10 мин»).

Delivery is fire-and-forget from the router's point of view: `failed()` schedules
a task and returns, so a mail server that hangs costs the failing request
nothing. Channel errors are logged, never raised into the run.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Protocol

from router_mcp.domain.errors import NotConfigured, RouterError

if TYPE_CHECKING:
    from router_mcp.config import Settings
    from router_mcp.notify.email import EmailChannel
    from router_mcp.projects.limits import Budget
    from router_mcp.registry.pins import PinState
    from router_mcp.storage.database import RequestLogRecord
    from router_mcp.storage.projects import ProjectRecord

logger = logging.getLogger(__name__)

# Errors that are not `RouterError` were normalized by the router before they
# got here, so every failure has a code; this is the one the base class carries.
_INTERNAL = "internal_error"

# Not a failed run: a pinned host the provider stopped listing (registry/pins).
# It has a code so `NOTIFY_MUTE_CODES` can silence it like any other.
PINS_LOST = "pinned_hosts_gone"
# Not a failure at all: an invitation that waits for the administrator
# (projects/invites). Under a code for the same reason.
INVITE_EVENT = "invite_event"
# Not a failure either: a project's spend crossed a share of its monthly limit
# (projects/limits). The operator hears it once per threshold and period.
LIMIT_THRESHOLD = "limit_threshold"
# A project asked for something or wrote in a request's thread (projects/requests).
REQUEST_EVENT = "project_request"
# A letter to a project or an applicant (projects/letters): only its outcome.
LETTER = "letter"


def _rub(value: float) -> str:
    """`12 345,60 ₽`, the way a Russian reader writes money."""
    whole, cents = f"{value:,.2f}".split(".")
    return f"{whole.replace(',', ' ')},{cents} ₽"


class Channel(Protocol):
    name: str

    def describe(self) -> dict[str, Any]: ...

    async def send(self, subject: str, lines: list[str]) -> None: ...

    async def close(self) -> None: ...


@dataclass(slots=True)
class Failure:
    """What the message is built from — the log row's facts, not the exception."""

    code: str
    type_name: str
    message: str
    log_id: int
    provider: str | None = None
    model_id: str | None = None
    task: str | None = None
    app: str | None = None
    # Whose request failed (ADR-0011). The first thing an operator asks of a
    # failure once callers have names.
    project: str | None = None
    user: str = ""
    channel: str = "api"
    provider_status: int | None = None
    at: datetime | None = None

    @classmethod
    def from_error(cls, exc: BaseException, rec: "RequestLogRecord", log_id: int) -> "Failure":
        code = exc.code if isinstance(exc, RouterError) else _INTERNAL
        return cls(
            code=code,
            type_name=type(exc).__name__,
            message=str(exc),
            log_id=log_id,
            provider=rec.service_provider_id,
            model_id=rec.model_id,
            task=rec.task or rec.modality,
            app=rec.app,
            project=rec.project_id,
            user=rec.external_user_id,
            channel=rec.channel,
            provider_status=rec.provider_status,
            at=datetime.now(timezone.utc),
        )

    @property
    def key(self) -> tuple[str, str | None, str | None]:
        return (self.code, self.provider, self.model_id)


def _minutes(seconds: int) -> str:
    if seconds % 3600 == 0 and seconds >= 3600:
        hours = seconds // 3600
        return f"{hours} ч"
    if seconds % 60 == 0 and seconds >= 60:
        return f"{seconds // 60} мин"
    return f"{seconds} с"


class Notifier:
    def __init__(
        self,
        channels: list[Channel],
        *,
        muted_codes: set[str] | None = None,
        muted_apps: set[str] | None = None,
        muted_users: set[str] | None = None,
        cooldown_seconds: int = 600,
        base_url: str | None = None,
        service_name: str = "model-router",
        clock=time.monotonic,
        mailer: "EmailChannel | None" = None,
    ) -> None:
        self._channels = list(channels)
        # Letters to somebody who is not the operator: a project's contact
        # address. Present whenever an SMTP server is configured, whether or
        # not the operator takes his own notices by mail.
        self._mailer = mailer
        self._muted_codes = set(muted_codes or ())
        self._muted_apps = set(muted_apps or ())
        self._muted_users = set(muted_users or ())
        self._cooldown = max(0, int(cooldown_seconds))
        self._base_url = (base_url or "").rstrip("/") or None
        self._service = service_name
        self._clock = clock
        # (code, provider, model) -> [when last sent, repeats since]
        self._last: dict[tuple[str, str | None, str | None], list[float | int]] = {}
        self._tasks: set[asyncio.Task] = set()
        # What happened to the last few failures, for the console: an operator
        # who got no message wants to see *why* before touching the .env.
        self._recent: deque[dict[str, Any]] = deque(maxlen=20)
        self._counts = {"sent": 0, "muted": 0, "throttled": 0, "failed": 0}

    # -- state for the console ------------------------------------------------

    @property
    def enabled(self) -> bool:
        return bool(self._channels)

    @property
    def writes_letters(self) -> bool:
        """Whether a project's contact can be written to: an SMTP server is set."""
        return self._mailer is not None

    @property
    def service_name(self) -> str:
        return self._service

    async def send_letter(self, to: str, subject: str, lines: list[str]) -> None:
        """One letter to a project's contact. Raises when it does not go."""
        if self._mailer is None:
            raise NotConfigured("No SMTP server is configured (NOTIFY_SMTP_HOST)")
        await self._mailer.send_to(to, subject, lines)

    def letter_later(self, to: str, subject: str, lines: list[str], *, about: str) -> None:
        """Send a letter without making anybody wait for the mail server. Its
        fate goes to the list of recent notices. Never raises."""
        if self._mailer is None:
            return
        try:
            failure = Failure(
                code=LETTER, type_name="", message="", log_id=0, provider=about,
                at=datetime.now(timezone.utc),
            )
            task = asyncio.get_running_loop().create_task(
                self._deliver_letter(failure, to, subject, lines)
            )
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        except Exception:  # pragma: no cover - a decision must never pay for this
            logger.warning("Notifier failed to schedule a letter", exc_info=True)

    async def _deliver_letter(
        self, failure: Failure, to: str, subject: str, lines: list[str]
    ) -> None:
        try:
            await self.send_letter(to, subject, lines)
        except Exception as exc:
            logger.warning("Letter about %s failed: %s", failure.provider, exc)
            self._note(failure, "failed", f"{type(exc).__name__}: {exc}"[:300])
        else:
            self._note(failure, "sent", f"письмо на {to}")

    def describe(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "channels": [channel.describe() for channel in self._channels],
            # Whether a project can be written to at all (its limit thresholds).
            "project_letters": self.writes_letters,
            "muted_codes": sorted(self._muted_codes),
            "muted_apps": sorted(self._muted_apps),
            "muted_users": sorted(self._muted_users),
            "cooldown_seconds": self._cooldown,
            "counts": dict(self._counts),
            "recent": list(self._recent),
        }

    # -- the filters -----------------------------------------------------------

    def silenced(self, failure: Failure) -> str | None:
        """Why this failure sends nothing, or None if it should."""
        if not self._channels:
            return "no_channels"
        if failure.code in self._muted_codes:
            return "muted_code"
        # A project id works in the same list: since projects, that is what an
        # operator knows a caller by, and `app` is only what a provider is told.
        if (failure.app and failure.app in self._muted_apps) or (
            failure.project and failure.project in self._muted_apps
        ):
            return "muted_app"
        if failure.user in self._muted_users:
            return "muted_user"
        return None

    def _throttle(self, failure: Failure) -> tuple[bool, int]:
        """(send now?, repeats swallowed since the last message of this kind)."""
        now = self._clock()
        entry = self._last.get(failure.key)
        if entry is not None and self._cooldown and now - entry[0] < self._cooldown:
            entry[1] += 1
            return False, int(entry[1])
        repeats = int(entry[1]) if entry is not None else 0
        self._last[failure.key] = [now, 0]
        return True, repeats

    # -- the entry point the router calls -------------------------------------

    def failed(self, exc: BaseException, rec: "RequestLogRecord", log_id: int) -> None:
        """Called from the router after the error row is written. Never raises."""
        try:
            failure = Failure.from_error(exc, rec, log_id)
            reason = self.silenced(failure)
            if reason is not None:
                self._note(failure, reason)
                return
            send, repeats = self._throttle(failure)
            if not send:
                self._note(failure, "throttled")
                return
            task = asyncio.get_running_loop().create_task(self._deliver_guarded(failure, repeats))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        except Exception:  # pragma: no cover - the run must never pay for this
            logger.warning("Notifier failed to schedule a message", exc_info=True)

    def _note(self, failure: Failure, outcome: str, detail: str | None = None) -> None:
        bucket = {"muted_code": "muted", "muted_app": "muted", "muted_user": "muted",
                  "no_channels": "muted"}.get(outcome, outcome)
        if bucket in self._counts:
            self._counts[bucket] += 1
        self._recent.appendleft({
            "at": (failure.at or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
            # None for a notice that is not about a run (a lost pinned host).
            "log_id": failure.log_id or None,
            "code": failure.code,
            "provider": failure.provider,
            "model_id": failure.model_id,
            "outcome": outcome,
            "detail": detail,
        })

    async def _deliver_guarded(self, failure: Failure, repeats: int) -> None:
        results = await self.deliver(failure, repeats)
        failed = [r for r in results if r["status"] != "ok"]
        if failed:
            self._note(failure, "failed", "; ".join(f"{r['channel']}: {r['detail']}" for r in failed))
        else:
            self._note(failure, "sent")

    async def deliver(self, failure: Failure, repeats: int = 0) -> list[dict[str, Any]]:
        """Send to every channel; one channel's failure does not stop the next."""
        subject, lines = self.render(failure, repeats)
        return await self._broadcast(subject, lines)

    async def _broadcast(self, subject: str, lines: list[str]) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for channel in self._channels:
            try:
                await channel.send(subject, lines)
                results.append({"channel": channel.name, "status": "ok", "detail": None})
            except Exception as exc:
                logger.warning("Notification via %s failed: %s", channel.name, exc)
                results.append({
                    "channel": channel.name, "status": "error",
                    "detail": f"{type(exc).__name__}: {exc}"[:300],
                })
        return results

    # -- words -----------------------------------------------------------------

    def log_url(self, log_id: int) -> str | None:
        return f"{self._base_url}/logs?log={log_id}" if self._base_url else None

    def render(self, failure: Failure, repeats: int = 0) -> tuple[str, list[str]]:
        """The subject and the lines. Russian, like the rest of the console."""
        where = " · ".join(p for p in (failure.provider, failure.model_id, failure.task) if p)
        who = " · ".join(
            p for p in (
                f"проект {failure.project}" if failure.project else None,
                f"приложение {failure.app}" if failure.app else None,
                f"метка {failure.user}" if failure.user else None,
                f"канал {failure.channel}" if failure.channel else None,
            ) if p
        )
        status = f"HTTP {failure.provider_status} · " if failure.provider_status else ""
        lines = [f"⛔ {self._service}: {failure.code}"]
        if where:
            lines.append(where)
        if who:
            lines.append(who)
        lines.append(f"{status}{failure.type_name}: {failure.message}"[:1200])
        link = self.log_url(failure.log_id)
        lines.append(f"Запись #{failure.log_id}" + (f": {link}" if link else ""))
        if repeats:
            lines.append(f"Ещё {repeats} таких за последние {_minutes(self._cooldown)}.")
        subject = f"[{self._service}] {failure.code}" + (f" · {where}" if where else "")
        return subject, lines

    # -- a pinned host that is gone ----------------------------------------------

    def pins_lost(self, pin: "PinState") -> None:
        """Called by the registry when a pinned host leaves a model. Never raises.

        No cooldown here: the registry reports a host once, when it first goes
        missing, and a restart is the only thing that repeats it. The app and
        label filters do not apply, there is no caller.
        """
        try:
            failure = Failure(
                code=PINS_LOST, type_name="", message="", log_id=0,
                provider=pin.provider_id, model_id=pin.model_id,
                at=datetime.now(timezone.utc),
            )
            if not self._channels:
                self._note(failure, "no_channels")
                return
            if PINS_LOST in self._muted_codes:
                self._note(failure, "muted_code")
                return
            task = asyncio.get_running_loop().create_task(self._deliver_pins(failure, pin))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        except Exception:  # pragma: no cover - a sync must never pay for this
            logger.warning("Notifier failed to schedule a pin notice", exc_info=True)

    async def _deliver_pins(self, failure: Failure, pin: "PinState") -> None:
        subject, lines = self.render_pins_lost(pin)
        failed = [r for r in await self._broadcast(subject, lines) if r["status"] != "ok"]
        if failed:
            self._note(failure, "failed", "; ".join(f"{r['channel']}: {r['detail']}" for r in failed))
        else:
            self._note(failure, "sent")

    def render_pins_lost(self, pin: "PinState") -> tuple[str, list[str]]:
        where = f"{pin.provider_id} · {pin.model_id}"
        lines = [
            f"⚠️ {self._service}: {PINS_LOST}",
            where,
            f"У поставщика больше нет хостов: {', '.join(pin.missing)}",
        ]
        if pin.left is not None:
            if pin.left:
                lines.append(
                    f"Из закреплённых работает {len(pin.left)} из {pin.only_total}: "
                    f"{', '.join(pin.left)}. Вся нагрузка теперь там."
                )
            else:
                lines.append("Из закреплённых не осталось ни одного, запросы к модели не пройдут.")
        if self._base_url:
            lines.append(f"Список хостов правится в карточке модели: {self._base_url}/models")
        return f"[{self._service}] {PINS_LOST} · {where}", lines

    # -- the console's button --------------------------------------------------

    # -- an invitation that wants the administrator --------------------------------

    def invite_event(self, invite_id: int, event: str, words: str) -> None:
        """Called when an applicant submits, writes or collects a token. Never raises.

        The cooldown applies per invitation and kind of event, so a holder of a
        link who writes fifty messages sends one. `words` is composed by the
        service and carries nothing the applicant typed.
        """
        self._event(
            INVITE_EVENT, f"invite-{invite_id}", event, words,
            self.render_invite_event(invite_id, words),
        )

    def request_event(self, request_id: int, project_id: str, event: str, words: str) -> None:
        """Called when a project opens a request or writes in one. Never raises.
        Throttled like an invitation, per project and kind of event: a token in
        a loop is one message, and the queue on the screen shows the rest."""
        self._event(
            REQUEST_EVENT, f"requests-{project_id}", event, words,
            self.render_request_event(request_id, words), project=project_id,
        )

    def render_request_event(self, request_id: int, words: str) -> tuple[str, list[str]]:
        lines = [f"📨 {self._service}: заявка проекта", words]
        if self._base_url:
            lines.append(f"Открыть: {self._base_url}/requests?request={request_id}")
        return f"[{self._service}] заявка №{request_id}", lines

    def _event(
        self, code: str, subject_id: str, event: str, words: str,
        rendered: tuple[str, list[str]], *, project: str | None = None,
    ) -> None:
        try:
            failure = Failure(
                code=code, type_name="", message=words, log_id=0,
                provider=subject_id, model_id=event, project=project,
                at=datetime.now(timezone.utc),
            )
            if not self._channels:
                self._note(failure, "no_channels")
                return
            if code in self._muted_codes:
                self._note(failure, "muted_code")
                return
            send, _repeats = self._throttle(failure)
            if not send:
                self._note(failure, "throttled")
                return
            task = asyncio.get_running_loop().create_task(self._deliver_event(failure, rendered))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        except Exception:  # pragma: no cover - whoever asked must never pay for this
            logger.warning("Notifier failed to schedule a notice", exc_info=True)

    def render_invite_event(self, invite_id: int, words: str) -> tuple[str, list[str]]:
        lines = [f"📨 {self._service}: приглашение", words]
        if self._base_url:
            lines.append(f"Открыть: {self._base_url}/invites?invite={invite_id}")
        return f"[{self._service}] приглашение №{invite_id}", lines

    async def _deliver_event(
        self, failure: Failure, rendered: tuple[str, list[str]]
    ) -> None:
        subject, lines = rendered
        failed = [r for r in await self._broadcast(subject, lines) if r["status"] != "ok"]
        if failed:
            self._note(failure, "failed", "; ".join(f"{r['channel']}: {r['detail']}" for r in failed))
        else:
            self._note(failure, "sent")

    # -- a share of a project's limit is spent --------------------------------------

    def limit_threshold(self, project: "ProjectRecord", threshold: int, budget: "Budget") -> None:
        """Called once per threshold, period and limit. Never raises.

        Two addressees. The project's contact gets a letter, when there is an
        SMTP server and an address. The operator gets a notice on the usual
        channels, which also says whether the letter could be sent: he is the
        one who raises a limit, and the one to pass the news on by hand when
        the service could not.
        """
        try:
            failure = Failure(
                code=LIMIT_THRESHOLD, type_name="", message="", log_id=0,
                provider=project.id, model_id=str(threshold), project=project.id,
                at=datetime.now(timezone.utc),
            )
            task = asyncio.get_running_loop().create_task(
                self._deliver_limit(failure, project, threshold, budget)
            )
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        except Exception:  # pragma: no cover - a paid run must never pay for this
            logger.warning("Notifier failed to schedule a limit notice", exc_info=True)

    def render_limit_letter(
        self, project: "ProjectRecord", threshold: int, budget: "Budget"
    ) -> tuple[str, list[str]]:
        """The letter a project's contact reads. Nothing about the installation
        beyond its name: whoever reads it already knows where the service is."""
        limit = budget.limit_rub or 0.0
        period = budget.period
        sums = (
            f"Потрачено {_rub(budget.spent_rub)} из {_rub(limit)} "
            f"за период с {period.first_day} по {period.last_day}."
        )
        resets = period.next_start[:10]
        if budget.exhausted:
            subject = f"[{self._service}] проект {project.id}: месячный лимит израсходован"
            lines = [
                f"Проект «{project.name}» ({project.id}) израсходовал месячный лимит.",
                sums,
                f"Платные модели до {resets} отвечают ошибкой limit_exceeded. "
                "Локальные модели и модели по подписке работают как раньше.",
                "Чтобы поднять лимит, напишите администратору сервиса.",
            ]
        else:
            subject = (
                f"[{self._service}] проект {project.id}: израсходовано "
                f"{threshold}% месячного лимита"
            )
            lines = [
                f"Проект «{project.name}» ({project.id}) израсходовал {threshold}% "
                "месячного лимита.",
                sums,
                f"Когда лимит закончится, платные модели до {resets} будут отвечать "
                "ошибкой limit_exceeded. Локальные модели и модели по подписке "
                "продолжат работать.",
                "Если лимита не хватит, напишите администратору сервиса заранее.",
            ]
        return subject, lines

    def render_limit_notice(
        self, project: "ProjectRecord", threshold: int, budget: "Budget", letter: str
    ) -> tuple[str, list[str]]:
        limit = budget.limit_rub or 0.0
        share = "лимит израсходован" if budget.exhausted else f"{threshold}% лимита"
        lines = [
            f"💰 {self._service}: {LIMIT_THRESHOLD}",
            f"проект {project.id} · {share}",
            f"Потрачено {_rub(budget.spent_rub)} из {_rub(limit)}, "
            f"период до {budget.period.last_day}.",
            letter,
        ]
        if self._base_url:
            lines.append(f"Лимит правится в карточке проекта: {self._base_url}/projects")
        return f"[{self._service}] {LIMIT_THRESHOLD} · {project.id} · {share}", lines

    async def _deliver_limit(
        self, failure: Failure, project: "ProjectRecord", threshold: int, budget: "Budget"
    ) -> None:
        # The letter first: the operator's notice reports what became of it.
        if not project.contact_email:
            letter = "Письмо проекту не отправлено: у проекта нет адреса."
        elif self._mailer is None:
            letter = "Письмо проекту не отправлено: почтовый сервер не настроен."
        else:
            subject, lines = self.render_limit_letter(project, threshold, budget)
            try:
                await self._mailer.send_to(project.contact_email, subject, lines)
                letter = f"Письмо проекту отправлено на {project.contact_email}."
            except Exception as exc:
                logger.warning("Limit letter to project %s failed: %s", project.id, exc)
                letter = (
                    f"Письмо проекту на {project.contact_email} не ушло: "
                    f"{type(exc).__name__}: {exc}"[:300]
                )
        if not self._channels:
            self._note(failure, "no_channels", letter)
            return
        if LIMIT_THRESHOLD in self._muted_codes:
            self._note(failure, "muted_code", letter)
            return
        subject, lines = self.render_limit_notice(project, threshold, budget, letter)
        failed = [r for r in await self._broadcast(subject, lines) if r["status"] != "ok"]
        if failed:
            self._note(failure, "failed", "; ".join(f"{r['channel']}: {r['detail']}" for r in failed))
        else:
            self._note(failure, "sent", letter)

    async def send_test(self) -> list[dict[str, Any]]:
        """A message that proves the channels work, with the filters spelled out."""
        if not self._channels:
            raise NotConfigured(
                "Ни один канал оповещений не настроен: задайте NOTIFY_TELEGRAM_BOT_TOKEN и "
                "NOTIFY_TELEGRAM_CHAT_IDS или NOTIFY_EMAIL_TO и NOTIFY_SMTP_HOST",
                hint={"env_var": "NOTIFY_TELEGRAM_BOT_TOKEN"},
            )
        muted = ", ".join(sorted(self._muted_codes)) or "нет"
        lines = [
            f"✅ {self._service}: пробное оповещение",
            "Каналы: " + ", ".join(f"{c.name} ({c.describe()['detail']})" for c in self._channels),
            f"Не шлются коды: {muted}",
            f"Повторы одной ошибки: не чаще раза в {_minutes(self._cooldown)}",
        ]
        if self._base_url:
            lines.append(f"Консоль: {self._base_url}/")
        return await self._broadcast(f"[{self._service}] пробное оповещение", lines)

    async def aclose(self) -> None:
        """Give in-flight messages a moment: a failure at shutdown is still news."""
        pending = [t for t in self._tasks if not t.done()]
        if pending:
            await asyncio.wait(pending, timeout=5)
        for task in pending:
            if not task.done():
                task.cancel()
        for channel in self._channels:
            try:
                await channel.close()
            except Exception:  # pragma: no cover - best effort
                logger.warning("Error closing notification channel %s", channel.name, exc_info=True)


def build_notifier(settings: "Settings") -> Notifier:
    """Channels from the environment. No credentials, no channels, no messages."""
    channels: list[Channel] = []
    chat_ids = settings.notify_chat_ids()
    if settings.notify_telegram_bot_token and chat_ids:
        from router_mcp.notify.telegram import TelegramChannel

        channels.append(TelegramChannel(
            settings.notify_telegram_bot_token, chat_ids,
            api_base=settings.notify_telegram_api_base,
        ))
    recipients = settings.notify_recipients()
    mailer = None
    if settings.notify_smtp_host:
        from router_mcp.notify.email import EmailChannel

        # One object for both jobs: the operator's notices go to its own list
        # (when there is one), a project's letter to the address passed in.
        mailer = EmailChannel(
            recipients,
            host=settings.notify_smtp_host,
            port=settings.notify_smtp_port,
            user=settings.notify_smtp_user,
            password=settings.notify_smtp_password,
            starttls=settings.notify_smtp_starttls,
            sender=settings.notify_email_from,
        )
        if recipients:
            channels.append(mailer)
    return Notifier(
        channels,
        muted_codes=settings.notify_muted_codes(),
        muted_apps=settings.notify_muted_apps(),
        muted_users=settings.notify_muted_users(),
        cooldown_seconds=settings.notify_cooldown_seconds,
        base_url=settings.self_app_url,
        service_name=settings.self_app_name,
        mailer=mailer,
    )
