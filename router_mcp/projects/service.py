"""The rules around a project: its token, its record, its grant.

Storage is `storage/projects.py`; the gate that calls `authenticate` is in
`app.py`; the place a grant is enforced is `routing/router.py`. This module is
what the three share and what the console's «Проекты» screen administers.
"""

from __future__ import annotations

import hashlib
import math
import re
import secrets
import time
from typing import TYPE_CHECKING, Any

from router_mcp.domain.perimeter import FOREIGN, INTERNAL, PERIMETERS, clean_perimeter
from router_mcp.domain.caller import CONSOLE_PROJECT_ID, Caller
from router_mcp.domain.errors import (
    BadRequest,
    Conflict,
    NotFound,
    ProjectSuspended,
    Unauthenticated,
)
from router_mcp.projects.limits import LimitWatch
from router_mcp.routing.queue import DEFAULT_TIMEOUT_S
from router_mcp.storage.database import Database
from router_mcp.storage.projects import (
    LOG_SOURCE_FIELDS,
    PROJECT_STATUSES,
    REPORT_PACES,
    ProjectRecord,
    parse_thresholds,
)

if TYPE_CHECKING:
    from router_mcp.projects.letters import Letters

TOKEN_PREFIX = "mrp_"
# How much of a token the console may show again: enough to tell two apart,
# nowhere near enough to use.
_SHOWN_CHARS = len(TOKEN_PREFIX) + 6
# A slug: it goes into URLs, log rows and e-mail subjects.
PROJECT_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{1,39}")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
# How long the in-memory set of live token fingerprints is trusted. Issuing and
# revoking through this service refresh it at once; the timer is for a row
# somebody changed in the database by hand.
_LIVE_SET_TTL_S = 60.0
# `last_used_at` answers «этим токеном ещё пользуются?»; a write per request
# would put every call behind the database's write lock to keep a minute hand.
_TOUCH_EVERY_S = 60.0


def new_token() -> str:
    """`mrp_` + 32 random bytes. Shown once; only its hash is kept."""
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    # Unsalted on purpose: the input is 256 random bits, not a password, and
    # the lookup has to be by the hash itself.
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _clean(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _limit(value: Any) -> float | None:
    """Roubles a month, or None for no limit. Zero is a limit: free models only."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        number = float(str(value).replace(",", ".").replace(" ", ""))
    except ValueError as exc:
        raise BadRequest("Лимит задаётся числом: рублей в месяц") from exc
    if isinstance(value, bool) or not math.isfinite(number) or number < 0:
        raise BadRequest("Лимит: ноль или больше рублей в месяц, пустое значение снимает его")
    if number > 1e9:
        raise BadRequest("Лимит больше миллиарда рублей в месяц: проверьте число")
    return round(number, 2)


def _thresholds(value: Any) -> str:
    """Whole per cents of the limit, stored comma-joined; empty means no letters."""
    if value is None:
        return ""
    parts = value.split(",") if isinstance(value, str) else list(value)
    cleaned: set[int] = set()
    for part in parts:
        text = str(part).strip()
        if not text:
            continue
        if isinstance(part, bool) or not text.isdigit() or not 1 <= int(text) <= 100:
            raise BadRequest(
                f"Пороги писем: целые проценты от 1 до 100, получено {text!r}"
            )
        cleaned.add(int(text))
    if len(cleaned) > 10:
        raise BadRequest("Порогов писем не больше десяти")
    return ",".join(str(n) for n in sorted(cleaned))


def _queue_of(provider: Any) -> dict[str, Any]:
    cap = provider.max_concurrency if provider is not None else None
    if cap is None:
        return {"max_concurrency": None, "queue_timeout_s": None}
    wait = provider.queue_timeout_s
    return {
        "max_concurrency": cap,
        "queue_timeout_s": DEFAULT_TIMEOUT_S if wait is None else wait,
    }


class ProjectService:
    def __init__(
        self,
        db: Database,
        limits: LimitWatch | None = None,
        letters: "Letters | None" = None,
        *,
        log_days: int = 0,
        file_days: int = 0,
    ) -> None:
        self._db = db
        self._log_days = log_days
        self._file_days = file_days
        self._letters = letters
        self._limits = limits or LimitWatch(db)
        self._touched: dict[int, float] = {}
        self._live: set[str] = set()
        self._live_read_at: float | None = None

    # --- the gate ---------------------------------------------------------
    async def authenticate(self, token: str) -> Caller:
        """The project a Bearer token speaks for.

        One answer for "no such token" and "revoked": the caller cannot do
        anything different about them, and telling them apart would confirm
        that a leaked token used to be real.
        """
        found = None
        if token.startswith(TOKEN_PREFIX):
            found = await self._db.find_project_by_token_hash(hash_token(token))
        if found is None:
            raise Unauthenticated("Unknown or revoked project token")
        project, token_id, replacement = found
        problem = project.problem()
        if problem is not None:
            raise ProjectSuspended(f"{problem}; ask the operator")
        if replacement:
            old = await self._db.confirm_replacement(token_id)
            self._live_read_at = None
            if old is not None:
                self._touched.pop(old["id"], None)
                if self._letters is not None:
                    await self._letters.token_changed(project, old, issued=False)
        now = time.monotonic()
        if now - self._touched.get(token_id, -_TOUCH_EVERY_S) >= _TOUCH_EVERY_S:
            self._touched[token_id] = now
            await self._db.touch_project_token(token_id)
        return Caller(
            project_id=project.id,
            name=project.name,
            operator=False,
            all_models=project.all_models,
            perimeter=project.perimeter,
            limit_rub=project.limit_rub,
            app_url=project.app_url,
            app_name=project.app_name,
            token_id=token_id,
        )

    async def is_live_token(self, token: str) -> bool:
        """Is this a token that is not revoked? Answered from memory.

        For the gate's brake only: an address that sent too many unknown
        tokens is no longer looked up in the database, and this is how a real
        token from the same address still gets through. It decides nothing
        else: a token that passes here goes on to `authenticate`, which reads
        the row and applies the project's state.
        """
        if not token.startswith(TOKEN_PREFIX):
            return False
        now = time.monotonic()
        if self._live_read_at is None or now - self._live_read_at >= _LIVE_SET_TTL_S:
            self._live = await self._db.live_token_hashes()
            self._live_read_at = now
        return hash_token(token) in self._live

    async def describe(self, caller: Caller) -> dict[str, Any]:
        """What a project is told about itself: the record and the grant.

        No tokens, no contact address of anybody else, nothing about other
        projects. `all_models` projects (the console) hold the registry, which
        is said in a word rather than listed.
        """
        project = await self.get(caller.project_id)
        # A confined project is shown what it can reach. A granted pair
        # outside would only be an invitation to a refusal.
        outside = await self._db.get_providers_beyond(project.perimeter)
        providers = {p.id: p for p in await self._db.get_service_providers()}
        return {
            "id": project.id,
            "name": project.name,
            "status": project.status,
            "expires_at": project.expires_at,
            "app_url": project.app_url,
            "app_name": project.app_name,
            "all_models": project.all_models,
            "perimeter": project.perimeter,
            "perimeter_only": project.perimeter == INTERNAL,
            # The month so far, in roubles, against the limit when there is
            # one: a client that reads this can slow down before a 402 does it
            # for it. `limit_rub` and `limit_left_rub` are null without a limit.
            **(await self._limits.budget_of(project)).as_dict(),
            "alert_thresholds": parse_thresholds(project.alert_thresholds),
            "report_every": project.report_every,
            "models": [
                {
                    "provider": m["service_provider_id"],
                    "model_id": m["model_id"],
                    "display_name": m["display_name"],
                    "tasks": m["tasks"],
                    # False: retired, by its provider or by hand. None: no such row any more.
                    "is_active": m["is_active"],
                    # How much text fits, in tokens. None: the provider did not say.
                    "context_length": m["context_length"],
                    # Requests its server takes from the whole router at once,
                    # and the seconds one waits in line before `provider_busy`.
                    # None: the router sets no cap.
                    **_queue_of(providers.get(m["service_provider_id"])),
                }
                for m in await self._db.list_project_models(project.id)
                if m["service_provider_id"] not in outside
            ],
            "journal": self._journal(),
            # What the project asked for and nobody has decided yet.
            # `waiting_for` "project" means the operator asked something back.
            "open_requests": [
                {"id": r.id, "kind": r.kind, "waiting_for": r.waiting_for,
                 "created_at": r.created_at}
                for r in await self._db.list_requests(project_id=project.id, status="open")
            ],
        }

    def _journal(self) -> dict[str, Any]:
        """What is kept of a request, said before somebody sends a secret."""
        return {
            "keeps": ["request text", "request parameters", "answer text", "files",
                      "model, tokens, cost and time", "external_user_id"],
            "note": "Long texts are cut. `log_id` in an answer is the row's number.",
            "read_by": "the administrator of this installation",
            # None: kept until the administrator deletes it.
            "log_days": self._log_days or None,
            "file_days": self._file_days or None,
        }

    # --- records ----------------------------------------------------------
    async def get(self, project_id: str) -> ProjectRecord:
        project = await self._db.get_project(project_id)
        if project is None:
            raise NotFound(f"Проект {project_id!r} не найден")
        return project

    async def create(self, project_id: str, name: str, **fields: Any) -> ProjectRecord:
        project_id = project_id.strip().lower()
        if not PROJECT_ID_RE.fullmatch(project_id):
            raise BadRequest(
                "Идентификатор проекта: от 2 до 40 знаков, латинские буквы в нижнем "
                "регистре, цифры и дефис, первым идёт буква или цифра"
            )
        name = name.strip()
        if not name:
            raise BadRequest("У проекта должно быть название")
        project = await self._db.create_project(
            project_id, name, **self._validated(fields)
        )
        if project is None:
            raise Conflict(f"Проект {project_id!r} уже есть")
        return project

    async def update(
        self, project_id: str, fields: dict[str, Any], *, by: str | None = None
    ) -> ProjectRecord:
        """`by` is who changes it on the card: a new limit goes into the
        project's history under that name."""
        project = await self.get(project_id)
        fields = self._validated(fields)
        if project.id == CONSOLE_PROJECT_ID:
            # Only what is shown: the name and the address. Suspending or
            # expiring the console's own project would lock the operator out of
            # «Прогон» with no screen left to undo it from; and its runs go out
            # as the router itself, so a site or an application name set here
            # would be a field that changes nothing.
            # A limit as well: the console is the operator's own hands, and a
            # spent limit there would stop «Прогон» for the person who sets it.
            fixed = sorted(set(fields) - {"name", "contact_email"})
            if fixed:
                raise BadRequest(
                    "У встроенного проекта консоли меняются только название и почта; "
                    f"нельзя изменить: {', '.join(fixed)}"
                )
        if "name" in fields and not fields["name"]:
            raise BadRequest("У проекта должно быть название")
        updated = await self._db.update_project(project_id, fields, recorded_by=by)
        assert updated is not None
        return updated

    @staticmethod
    def _validated(fields: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in fields.items():
            if key == "status":
                if value not in PROJECT_STATUSES:
                    raise BadRequest(
                        f"Неизвестное состояние {value!r}; допустимые: "
                        f"{', '.join(PROJECT_STATUSES)}"
                    )
                out[key] = value
            elif key == "expires_at":
                value = _clean(value)
                if value is not None and not _DATE_RE.fullmatch(value):
                    raise BadRequest("Срок действия задаётся датой: ГГГГ-ММ-ДД")
                out[key] = value
            elif key == "contact_email":
                value = _clean(value)
                if value is not None and ("@" not in value or " " in value):
                    raise BadRequest(f"Не похоже на адрес почты: {value!r}")
                out[key] = value
            elif key == "name":
                out[key] = str(value or "").strip()
            elif key == "perimeter":
                border = clean_perimeter(value)
                if border is None:
                    raise BadRequest(
                        f"Периметр проекта: {', '.join(PERIMETERS)}, получено {value!r}"
                    )
                out[key] = border
            elif key == "perimeter_only":
                # The older name, for whoever still sends it; `perimeter` wins.
                if "perimeter" not in fields:
                    out["perimeter"] = INTERNAL if value else FOREIGN
            elif key == "limit_rub":
                out[key] = _limit(value)
            elif key == "alert_thresholds":
                out[key] = _thresholds(value)
            elif key == "report_every":
                value = _clean(value) or ""
                if value and value not in REPORT_PACES:
                    raise BadRequest(
                        f"Неизвестная частота сводки {value!r}; допустимые: "
                        f"{', '.join(REPORT_PACES)} или пустое значение"
                    )
                out[key] = value
            else:
                out[key] = _clean(value)
        return out

    # --- tokens -----------------------------------------------------------
    async def issue_token(
        self, project_id: str, label: str = "", *, announce: bool = True
    ) -> dict[str, Any]:
        """A new token. The returned `token` is the only time it exists in
        clear; after this call nothing in the installation can show it again.
        `announce` off: the one it goes to is the contact, collecting it now."""
        project = await self.get(project_id)
        if project.id == CONSOLE_PROJECT_ID:
            # The console is a session, not a program. A token here would be a
            # key to every model with no grant to bound it.
            raise BadRequest(
                "У встроенного проекта консоли токенов нет: заведите проект с "
                "нужными моделями"
            )
        token = new_token()
        row = await self._db.create_project_token(
            project_id, hash_token(token), token[:_SHOWN_CHARS], label.strip()[:100]
        )
        self._live_read_at = None
        if self._letters is not None and announce:
            await self._letters.token_changed(project, row, issued=True)
        return row | {"token": token}

    async def replace_token(self, caller: Caller) -> dict[str, Any]:
        """A new token for the holder of a live one, with no administrator.

        The old one works until the first request with the new one, so an
        answer lost on the way locks nobody out: ask again with the old token.
        """
        if caller.token_id is None:
            raise BadRequest("Only a project token can be replaced here; this is a console session")
        token = new_token()
        done = await self._db.replace_project_token(
            caller.token_id, hash_token(token), token[:_SHOWN_CHARS]
        )
        if done is None:
            raise Unauthenticated("Unknown or revoked project token")
        row, first = done
        self._live_read_at = None
        # One letter per replacement, not one per retry.
        if self._letters is not None and first:
            await self._letters.token_changed(
                await self.get(caller.project_id), row, issued=True
            )
        return {"token": token, "project_id": caller.project_id}

    async def revoke_token(self, project_id: str, token_id: int) -> None:
        if not await self._db.revoke_project_token(project_id, token_id):
            raise NotFound("Токен не найден или уже отозван")
        self._touched.pop(token_id, None)
        self._live_read_at = None
        if self._letters is not None:
            row = next(
                t for t in await self._db.list_project_tokens(project_id) if t["id"] == token_id
            )
            await self._letters.token_changed(await self.get(project_id), row, issued=False)

    # --- the grant --------------------------------------------------------
    async def set_models(
        self,
        project_id: str,
        pairs: list[tuple[str, str]],
        *,
        granted_by: str | None,
        # Off for the first grant of an invitation: the invitation itself is
        # the first entry of that project's history.
        record: bool = False,
    ) -> list[dict[str, Any]]:
        await self.get(project_id)
        cleaned: list[tuple[str, str]] = []
        for provider, model_id in pairs:
            provider, model_id = (provider or "").strip(), (model_id or "").strip()
            if not provider or not model_id:
                raise BadRequest("Каждая модель задаётся парой: поставщик и идентификатор")
            cleaned.append((provider, model_id))
        await self._db.set_project_models(
            project_id, cleaned, granted_by=granted_by,
            recorded_by=(granted_by or CONSOLE_PROJECT_ID) if record else None,
        )
        return await self._db.list_project_models(project_id)

    # --- attaching the past -----------------------------------------------
    async def assign_logs(self, project_id: str, field: str, value: str) -> int:
        await self.get(project_id)
        if field not in LOG_SOURCE_FIELDS:
            raise BadRequest(
                f"Неизвестное поле {field!r}; допустимые: {', '.join(LOG_SOURCE_FIELDS)}"
            )
        if not value:
            raise BadRequest("Не задано значение, по которому искать записи")
        return await self._db.assign_logs_to_project(project_id, field, value)
