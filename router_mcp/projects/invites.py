"""Invitations: how a project that does not exist yet gets in (ADR-0011, §7a).

Nobody can ask this service for access: it would be an open form on an address
that may be reachable from the internet. The administrator issues an
invitation, a one-time link, to someone they already decided to talk to. Whoever
holds the link, a person in a browser or an agent over JSON, fills in an
application at it, asks the administrator questions in a thread, and once the
administrator approves collects the project's token there, once.

Both sides are meant to be worked by a program as well as by hand: the
administrator's side is plain `/api/v1/invites` under the console session, the
applicant's side is `/api/v1/invite/<code>` with the code as the only
credential. Storage is `storage/invites.py`; the routes are `web/invites.py`.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Callable

from router_mcp.domain.errors import BadRequest, Conflict, InviteExpired, NotFound
from router_mcp.domain.perimeter import FOREIGN, INTERNAL, PERIMETERS
from router_mcp.domain.task import Task
from router_mcp.projects.service import PROJECT_ID_RE, ProjectService, hash_token
from router_mcp.storage.database import Database
from router_mcp.storage.invites import InviteRecord

if TYPE_CHECKING:
    from router_mcp.projects.letters import Letters

CODE_PREFIX = "mri_"
_CODE_RE = re.compile(r"mri_[A-Za-z0-9_-]{43}")
_SHOWN_CHARS = len(CODE_PREFIX) + 6
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

DEFAULT_DAYS = 7
MAX_DAYS = 90
# An approval must leave time to come back for the token.
CLAIM_DAYS = 7
MAX_OFFERED = 200
MAX_MESSAGE_CHARS = 4000
# A holder of a link is trusted to apply, not to fill the database.
MAX_APPLICANT_MESSAGES = 50

# The longest a GET of the link is held. Under the 60 seconds nginx gives an
# upstream unless told otherwise.
MAX_WAIT_S = 50

# An installation inside a private network is not reachable through the proxy a
# program may have in its environment, and the failure looks like a TLS error.
NETWORK_WORDS = (
    "Call the router from a network where this address opens. If it is an internal "
    "address and the program has HTTPS_PROXY set, add the host to NO_PROXY: through "
    "the proxy the call fails with a TLS or connection error."
)

# States in which the link still does something.
LIVE = ("open", "submitted", "approved")

Notify = Callable[[int, str, str], None]


def new_code() -> str:
    """`mri_` + 32 random bytes. Shown once; only its hash is kept."""
    return CODE_PREFIX + secrets.token_urlsafe(32)


def looks_like_code(code: str) -> bool:
    return bool(_CODE_RE.fullmatch(code))


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """One line of the application, as both sides are told about it.

    `source` is the instruction to an agent filling the form in: `person` means
    the answer has to come from the person it works for, `either` that it may
    work the answer out itself.
    """

    name: str
    type: str
    label: str            # Russian, for the page and the console
    about: str            # English, for the JSON a program reads
    required: bool = False
    source: str = "person"
    max_chars: int = 200
    choices: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "type": self.type,
            "required": self.required,
            "source": self.source,
            "about": self.about,
        }
        if self.choices:
            out["choices"] = list(self.choices)
        return out


TASK_CHOICES = tuple(task.value for task in Task)

FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec(
        "name", "string", "Название проекта", required=True,
        about="What the project is called, for people.",
    ),
    FieldSpec(
        "project_id", "string", "Идентификатор", source="either", max_chars=40,
        about="A wished identifier: 2 to 40 characters, lowercase latin letters, digits "
              "and hyphens. It goes into logs and cannot be changed later. Optional: "
              "the administrator picks one if it is empty, and may change yours.",
    ),
    FieldSpec(
        "contact_email", "string", "Почта для связи", required=True,
        about="Where the administrator and the service write about this project.",
    ),
    FieldSpec(
        "purpose", "string", "Назначение", required=True, max_chars=4000,
        about="What the project does and what it needs models for. A paragraph.",
    ),
    FieldSpec(
        "tasks", "list of strings", "Задачи", source="either", choices=TASK_CHOICES,
        about="The kinds of work the project will ask for. Required unless `models` "
              "is filled.",
    ),
    FieldSpec(
        "models", "list of {provider, model_id}", "Модели", source="either",
        about="Models from `offered_models` the project wants. Leave it empty when "
              "unsure: the administrator then picks by `tasks` and `purpose`.",
    ),
    FieldSpec(
        "perimeter", "string", "Куда могут уходить данные", required=True,
        choices=PERIMETERS,
        about="internal: the project's data must stay inside the administrator's "
              "network. national: hosted services in the same country are acceptable "
              "too. foreign: any service, abroad included. A model beyond the answer "
              "is refused even if granted. Never guess this one.",
    ),
    FieldSpec(
        "volume", "string", "Ожидаемый объём", max_chars=1000,
        about="The expected load in words: requests a day, size of the texts, peaks.",
    ),
    FieldSpec(
        "expires_at", "date", "Срок действия",
        about="For a trial: the last day, YYYY-MM-DD. Empty means no end date.",
    ),
    FieldSpec(
        "interface", "string", "Как будет вызывать", source="either",
        choices=("mcp", "rest"),
        about="How the application will call the router.",
    ),
    FieldSpec(
        "app_url", "string", "Сайт приложения", source="either", max_chars=300,
        about="Optional. What a provider is told when it asks who the application is.",
    ),
    FieldSpec(
        "app_name", "string", "Имя приложения", source="either", max_chars=100,
        about="Optional. The application's name for the same purpose.",
    ),
)
_FIELD = {spec.name: spec for spec in FIELDS}

# What each state asks of whoever holds the link.
_NEXT = {
    "open": "Fill in the application with the `save` action, then send it with `submit`. "
            "A field with source `person` must be answered by the person you work for: "
            "ask them, do not guess. Before `submit`, give that person `page_url`: it "
            "is the same application as a page, with what you saved, for them to check. "
            "Use `ask` for a question to the administrator and read the answer with "
            "another GET; nothing is pushed to you. Add `?wait=50` to that GET and it "
            "is held until something changes, 50 seconds at most.",
    "submitted": "The application is with the administrator. The `wait` action "
                 "answers as soon as there is a decision or a message, or after 50 "
                 "seconds with nothing new; repeat it while you can afford to. Nothing "
                 "is pushed to you, and a letter, if one is sent, goes to the person in "
                 "`contact_email`. So before you stop, tell the person you work for "
                 "that you will not learn of the decision by yourself: they should come "
                 "back to you with it. Answer a question in `messages` with `ask`.",
    "approved": "Approved. Collect the token with the `token` action. It is returned "
                "once and cannot be shown again: write it straight into the "
                "application's configuration, not into a chat or a log.",
    "claimed": "The token was collected and this invitation is spent. Call the router "
               "with the token; `connect` says where.",
    "rejected": "The administrator declined the application; `messages` says why. "
                "Nothing more can be done at this address.",
}


def _text(value: Any, spec: FieldSpec) -> str | None:
    if value is None:
        return None
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise _bad(spec, "must be a string")
    text = str(value).strip()
    if len(text) > spec.max_chars:
        raise _bad(spec, f"is longer than {spec.max_chars} characters")
    return text or None


def _bad(spec: FieldSpec, problem: str) -> BadRequest:
    return BadRequest(f"`{spec.name}` {problem}", hint={"field": spec.name})


def _pair(item: Any) -> tuple[str, str] | None:
    if isinstance(item, dict):
        provider = item.get("provider") or item.get("service_provider_id")
        model_id = item.get("model_id")
    elif isinstance(item, (list, tuple)) and len(item) == 2:
        provider, model_id = item
    else:
        return None
    if not isinstance(provider, str) or not isinstance(model_id, str):
        return None
    provider, model_id = provider.strip(), model_id.strip()
    if not provider or not model_id or len(provider) > 100 or len(model_id) > 200:
        return None
    return provider, model_id


def clean_pairs(items: Any, *, what: str) -> list[tuple[str, str]]:
    if items is None:
        return []
    if not isinstance(items, list):
        raise BadRequest(f"`{what}` must be a list of {{provider, model_id}}")
    if len(items) > MAX_OFFERED:
        raise BadRequest(f"`{what}` holds more than {MAX_OFFERED} models")
    pairs: list[tuple[str, str]] = []
    for item in items:
        pair = _pair(item)
        if pair is None:
            raise BadRequest(f"`{what}`: every entry is {{provider, model_id}}")
        pairs.append(pair)
    return list(dict.fromkeys(pairs))


def clean_application(
    fields: dict[str, Any], *, offered: set[tuple[str, str]] | None
) -> dict[str, Any]:
    """The given fields, checked and in their stored form. `None` clears one.

    `offered` narrows `models` to what the invitation offers; the administrator
    passes None and may write any pair.
    """
    if not isinstance(fields, dict):
        raise BadRequest("The application is a JSON object of fields")
    out: dict[str, Any] = {}
    if "perimeter_only" in fields:
        # The yes-or-no this question was while there were two perimeters.
        fields = dict(fields)
        flag = fields.pop("perimeter_only")
        if flag is not None and not isinstance(flag, bool):
            raise BadRequest(
                "`perimeter_only` must be true or false; the field is now `perimeter`",
                hint={"field": "perimeter_only"},
            )
        fields.setdefault("perimeter", None if flag is None else INTERNAL if flag else FOREIGN)
    for name, value in fields.items():
        spec = _FIELD.get(name)
        if spec is None:
            raise BadRequest(
                f"Unknown field `{name}`; the fields are: {', '.join(_FIELD)}",
                hint={"field": name},
            )
        if name == "tasks":
            if value is None:
                out[name] = None
                continue
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise _bad(spec, "must be a list of task names")
            unknown = [v for v in value if v not in TASK_CHOICES]
            if unknown:
                raise _bad(spec, f"has unknown tasks: {', '.join(unknown[:5])}")
            out[name] = list(dict.fromkeys(value)) or None
        elif name == "models":
            pairs = clean_pairs(value, what="models")
            if offered is not None:
                outside = [p for p in pairs if p not in offered]
                if outside:
                    raise _bad(
                        spec,
                        "names a model that is not in `offered_models`: "
                        + ", ".join(f"{p}/{m}" for p, m in outside[:5]),
                    )
            out[name] = [{"provider": p, "model_id": m} for p, m in pairs] or None
        elif name == "project_id":
            text = _text(value, spec)
            if text is not None:
                text = text.lower()
                if not PROJECT_ID_RE.fullmatch(text):
                    raise _bad(
                        spec,
                        "must be 2 to 40 characters: lowercase latin letters, digits "
                        "and hyphens, starting with a letter or a digit",
                    )
            out[name] = text
        elif name == "contact_email":
            text = _text(value, spec)
            if text is not None and ("@" not in text or " " in text):
                raise _bad(spec, "does not look like an e-mail address")
            out[name] = text
        elif name == "expires_at":
            text = _text(value, spec)
            if text is not None and not _DATE_RE.fullmatch(text):
                raise _bad(spec, "must be a date, YYYY-MM-DD")
            out[name] = text
        elif name in ("interface", "perimeter"):
            text = _text(value, spec)
            if text is not None and text not in spec.choices:
                raise _bad(spec, f"must be one of: {', '.join(spec.choices)}")
            out[name] = text
        else:
            out[name] = _text(value, spec)
    return out


def _merged(application: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    merged = {**application, **changes}
    return {name: value for name, value in merged.items() if value is not None}


class InviteService:
    def __init__(
        self, db: Database, projects: ProjectService, notify: Notify | None = None,
        letters: "Letters | None" = None, decision_usually: str = "",
    ) -> None:
        # The administrator's own words on how soon a decision comes, or "".
        self.decision_usually = decision_usually.strip()
        self._letters = letters
        self._db = db
        self._projects = projects
        self._notify = notify

    # --- what the installation asks ----------------------------------------
    async def _asks_perimeter(self) -> bool:
        """Is there anything nearer than abroad? Without it the question has
        one honest answer, and asking it only invites a project that can call
        nothing."""
        return any(p.perimeter != FOREIGN for p in await self._db.get_service_providers())

    async def fields(self) -> list[FieldSpec]:
        asks = await self._asks_perimeter()
        return [spec for spec in FIELDS if asks or spec.name != "perimeter"]

    async def missing(self, application: dict[str, Any]) -> list[str]:
        names = [
            spec.name for spec in await self.fields()
            if spec.required and application.get(spec.name) in (None, "", [])
        ]
        if not application.get("tasks") and not application.get("models"):
            names.append("tasks")
        return names

    async def offered_models(
        self, invite: InviteRecord, *, with_gone: bool = False
    ) -> list[dict[str, Any]]:
        if not invite.offered:
            return []
        rows = {
            (m.service_provider_id, m.model_id): m
            for m in await self._db.list_registry_models(active_only=True)
        }
        perimeters = {p.id: p.perimeter for p in await self._db.get_service_providers()}
        out: list[dict[str, Any]] = []
        for provider, model_id in invite.offered:
            row = rows.get((provider, model_id))
            if row is None and not with_gone:
                # Retired since the invitation was written: not on offer any more.
                continue
            entry: dict[str, Any] = {
                "provider": provider,
                "model_id": model_id,
                "display_name": row.display_name if row else None,
                "tasks": [task.value for task in row.tasks] if row else [],
                "perimeter": perimeters.get(provider, FOREIGN),
            }
            if with_gone:
                entry["is_active"] = row is not None
            out.append(entry)
        return out

    # --- the link ----------------------------------------------------------
    async def by_code(self, code: str) -> InviteRecord:
        """The invitation a code opens. A mistyped, unknown or revoked code is
        one answer; a real one that ran out says so."""
        invite = None
        if looks_like_code(code):
            invite = await self._db.find_invite_by_code_hash(hash_token(code))
        if invite is None or invite.status == "revoked":
            raise NotFound("No such invitation")
        if invite.expired(_stamp(_now())):
            raise InviteExpired(
                "This invitation has expired; ask the administrator for a new one"
            )
        return invite

    async def get(self, invite_id: int) -> InviteRecord:
        invite = await self._db.get_invite(invite_id)
        if invite is None:
            raise NotFound(f"Приглашение №{invite_id} не найдено")
        return invite

    # --- the administrator's side ------------------------------------------
    async def create(
        self,
        *,
        note: str = "",
        days: int | None = None,
        offered: Any = None,
        application: dict[str, Any] | None = None,
        by: str | None = None,
    ) -> tuple[InviteRecord, str]:
        """A new invitation and its code. The code exists in clear only in this
        answer: after it nothing in the installation can show the link again,
        and the way out is `new_link`."""
        code = new_code()
        invite = await self._db.create_invite(
            code_hash=hash_token(code),
            prefix=code[:_SHOWN_CHARS],
            note=str(note or "").strip()[:500],
            offered=clean_pairs(offered, what="offered"),
            application=_merged({}, clean_application(application or {}, offered=None)),
            expires_at=self._deadline(days),
            created_by=by,
        )
        return invite, code

    @staticmethod
    def _deadline(days: int | None) -> str:
        days = DEFAULT_DAYS if days is None else days
        if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= MAX_DAYS:
            raise BadRequest(f"Срок приглашения задаётся в днях, от 1 до {MAX_DAYS}")
        return _stamp(_now() + timedelta(days=days))

    async def update(self, invite_id: int, changes: dict[str, Any]) -> InviteRecord:
        """The administrator edits an invitation: the note at any time, the
        deadline while the link is live, the offer and the application until a
        decision is made."""
        invite = await self.get(invite_id)
        fields: dict[str, Any] = {}
        if "note" in changes:
            fields["note"] = str(changes["note"] or "").strip()[:500]
        if "days" in changes:
            self._must_be(invite, LIVE, "продлить")
            fields["expires_at"] = self._deadline(changes["days"])
        if "offered" in changes:
            self._must_be(invite, ("open", "submitted"), "изменить")
            fields["offered"] = clean_pairs(changes["offered"], what="offered")
        if "application" in changes:
            self._must_be(invite, ("open", "submitted"), "изменить")
            fields["application"] = _merged(
                invite.application, clean_application(changes["application"] or {}, offered=None)
            )
        await self._db.update_invite(invite_id, fields)
        return await self.get(invite_id)

    @staticmethod
    def _must_be(invite: InviteRecord, statuses: tuple[str, ...], verb: str) -> None:
        if invite.status not in statuses:
            raise Conflict(
                f"Приглашение №{invite.id} в состоянии «{invite.status}», {verb} его нельзя"
            )

    async def new_link(self, invite_id: int) -> tuple[InviteRecord, str]:
        """Replace the code: the old link stops working, the application and
        the thread stay. For a link that was lost or went to the wrong place."""
        invite = await self.get(invite_id)
        self._must_be(invite, LIVE, "перевыпустить")
        code = new_code()
        fields: dict[str, Any] = {"code_hash": hash_token(code), "prefix": code[:_SHOWN_CHARS]}
        if invite.expired(_stamp(_now())):
            fields["expires_at"] = self._deadline(None)
        await self._db.update_invite(invite_id, fields)
        return await self.get(invite_id), code

    async def approve(
        self,
        invite_id: int,
        overrides: dict[str, Any] | None = None,
        *,
        by: str | None = None,
        message: str | None = None,
        limit_rub: float | None = None,
    ) -> InviteRecord:
        """Create the project the application describes and give it its models.

        `limit_rub` is the administrator's alone: with it the project exists
        with its monthly limit from the first moment, before the holder of the
        link can collect a token and spend anything.

        `overrides` is the administrator's last word on any field: the
        identifier when the applicant left it empty, a shorter list of models.
        What was actually granted is kept as the resolution, next to what was
        asked. No token is issued here: the holder of the link collects it.
        """
        invite = await self.get(invite_id)
        self._must_be(invite, ("open", "submitted"), "одобрить")
        final = _merged(
            invite.application, clean_application(overrides or {}, offered=None)
        )
        if not final.get("project_id"):
            raise BadRequest("Задайте идентификатор проекта: в заявке его нет")
        if not final.get("name"):
            raise BadRequest("У проекта должно быть название")
        pairs = [(m["provider"], m["model_id"]) for m in final.get("models") or []]
        project = await self._projects.create(
            final["project_id"],
            final["name"],
            contact_email=final.get("contact_email"),
            expires_at=final.get("expires_at"),
            app_url=final.get("app_url"),
            app_name=final.get("app_name"),
            perimeter=final.get("perimeter") or FOREIGN,
            **({"limit_rub": limit_rub} if limit_rub is not None else {}),
        )
        await self._projects.set_models(project.id, pairs, granted_by=by)
        now = _now()
        await self._db.update_invite(
            invite_id,
            {
                "status": "approved",
                "application": final,
                "resolution": {
                    "project_id": project.id,
                    "name": project.name,
                    "perimeter": project.perimeter,
                    "expires_at": project.expires_at,
                    "limit_rub": project.limit_rub,
                    "models": [{"provider": p, "model_id": m} for p, m in pairs],
                },
                "project_id": project.id,
                "resolved_by": by,
                "resolved_at": _stamp(now),
                "expires_at": max(invite.expires_at, _stamp(now + timedelta(days=CLAIM_DAYS))),
            },
        )
        await self._say(invite_id, message, by)
        invite = await self.get(invite_id)
        if self._letters is not None:
            self._letters.invite_approved(invite, message)
        return invite

    async def reject(
        self, invite_id: int, *, by: str | None = None, message: str | None = None
    ) -> InviteRecord:
        invite = await self.get(invite_id)
        self._must_be(invite, ("open", "submitted"), "отклонить")
        await self._db.update_invite(
            invite_id,
            {"status": "rejected", "resolved_by": by, "resolved_at": _stamp(_now())},
        )
        await self._say(invite_id, message, by)
        invite = await self.get(invite_id)
        if self._letters is not None:
            self._letters.invite_rejected(invite, message)
        return invite

    async def revoke(self, invite_id: int, *, by: str | None = None) -> InviteRecord:
        """The link stops answering at all. A project already created by an
        approval stays: closing it is done on its own card."""
        invite = await self.get(invite_id)
        self._must_be(invite, LIVE, "отозвать")
        await self._db.update_invite(
            invite_id,
            {
                "status": "revoked",
                "resolved_by": invite.resolved_by or by,
                "resolved_at": invite.resolved_at or _stamp(_now()),
            },
        )
        return await self.get(invite_id)

    async def reply(self, invite_id: int, text: str, *, by: str | None = None) -> InviteRecord:
        invite = await self.get(invite_id)
        if invite.status == "revoked":
            raise Conflict(f"Приглашение №{invite.id} отозвано, писать в него некому")
        if not await self._say(invite_id, text, by):
            raise BadRequest("Пустое сообщение")
        if self._letters is not None:
            self._letters.invite_answered(invite, text)
        return invite

    async def _say(self, invite_id: int, text: str | None, by: str | None) -> bool:
        text = (text or "").strip()
        if not text:
            return False
        if len(text) > MAX_MESSAGE_CHARS:
            raise BadRequest(f"Сообщение длиннее {MAX_MESSAGE_CHARS} знаков")
        await self._db.add_invite_message(invite_id, "admin", text, author_name=by)
        return True

    # --- the applicant's side ------------------------------------------------
    async def save(self, invite: InviteRecord, fields: dict[str, Any]) -> InviteRecord:
        if invite.status != "open":
            raise Conflict(
                "The application was already sent and cannot be edited here; "
                "write to the administrator with the `ask` action"
            )
        cleaned = clean_application(fields, offered=set(invite.offered))
        if not await self._asks_perimeter():
            cleaned.pop("perimeter", None)
        await self._db.update_invite(
            invite.id, {"application": _merged(invite.application, cleaned)},
            only_if_status=("open",),
        )
        return await self.get(invite.id)

    async def submit(self, invite: InviteRecord) -> InviteRecord:
        if invite.status == "submitted":
            return invite
        if invite.status != "open":
            raise Conflict(f"The invitation is {invite.status}; there is nothing to submit")
        missing = await self.missing(invite.application)
        if missing:
            raise BadRequest(
                "The application is not complete; fill in: " + ", ".join(missing),
                hint={"missing": missing},
            )
        if await self._db.update_invite(
            invite.id, {"status": "submitted", "submitted_at": _stamp(_now())},
            only_if_status=("open",),
        ):
            self._tell(invite, "submitted", "заявка подана и ждёт решения")
        return await self.get(invite.id)

    async def ask(self, invite: InviteRecord, text: Any) -> InviteRecord:
        if invite.status not in LIVE:
            raise Conflict(f"The invitation is {invite.status}; its thread is closed")
        if not isinstance(text, str) or not text.strip():
            raise BadRequest("`text` is the message, a non-empty string")
        text = text.strip()
        if len(text) > MAX_MESSAGE_CHARS:
            raise BadRequest(f"A message is at most {MAX_MESSAGE_CHARS} characters")
        sent = await self._db.count_invite_messages(invite.id, "applicant")
        if sent >= MAX_APPLICANT_MESSAGES:
            raise Conflict(
                f"This invitation already carries {MAX_APPLICANT_MESSAGES} of your "
                "messages; wait for the administrator"
            )
        await self._db.add_invite_message(invite.id, "applicant", text)
        self._tell(invite, "message", "новое сообщение от заявителя")
        return invite

    async def claim(self, invite: InviteRecord) -> dict[str, Any]:
        """The project's token, once. Two requests at the same moment get one
        token between them: the state changes first, under the write lock, and
        only the request that changed it goes on to issue."""
        if invite.status == "claimed":
            raise Conflict(
                "The token was already collected at this address and cannot be shown "
                "again; ask the administrator for a new one"
            )
        if invite.status != "approved" or not invite.project_id:
            raise Conflict("The application is not approved yet; there is no token to collect")
        if not await self._db.update_invite(
            invite.id, {"status": "claimed", "claimed_at": _stamp(_now())},
            only_if_status=("approved",),
        ):
            raise Conflict("The token was already collected at this address")
        try:
            issued = await self._projects.issue_token(
                invite.project_id, f"приглашение №{invite.id}", announce=False
            )
        except BaseException:
            await self._db.update_invite(invite.id, {"status": "approved", "claimed_at": None})
            raise
        self._tell(invite, "claimed", "токен получен")
        return {"token": issued["token"], "project_id": invite.project_id}

    def _tell(self, invite: InviteRecord, event: str, words: str) -> None:
        """Word to the administrator's channels. Nothing the applicant typed is
        in it: the text goes to a messenger, and the applicant is not the one
        who should decide what appears there."""
        if self._notify is not None:
            who = f" ({invite.note})" if invite.note else ""
            self._notify(invite.id, event, f"Приглашение №{invite.id}{who}: {words}")

    # --- what each side is shown ---------------------------------------------
    def summary(
        self,
        invite: InviteRecord,
        *,
        messages: int = 0,
        last_author: str | None = None,
        last_message_at: str | None = None,
    ) -> dict[str, Any]:
        """A row of the administrator's list."""
        live = invite.status in LIVE
        state = "expired" if live and invite.expired(_stamp(_now())) else invite.status
        return {
            "id": invite.id,
            "prefix": invite.prefix,
            "status": invite.status,
            # `status` with the clock applied: a live link past its date.
            "state": state,
            # Somebody is waiting for the administrator: an application to
            # decide, or a question nobody answered.
            "waiting": state in LIVE and (state == "submitted" or last_author == "applicant"),
            "note": invite.note,
            "name": invite.application.get("name"),
            "contact_email": invite.application.get("contact_email"),
            "project_id": invite.project_id or invite.application.get("project_id"),
            "created_at": invite.created_at,
            "created_by": invite.created_by,
            "expires_at": invite.expires_at,
            "submitted_at": invite.submitted_at,
            "resolved_at": invite.resolved_at,
            "resolved_by": invite.resolved_by,
            "claimed_at": invite.claimed_at,
            "messages": messages,
            "last_author": last_author,
            "last_message_at": last_message_at,
        }

    async def list(self) -> list[dict[str, Any]]:
        return [
            self.summary(
                entry["invite"],
                messages=entry["messages"],
                last_author=entry["last_author"],
                last_message_at=entry["last_message_at"],
            )
            for entry in await self._db.list_invites()
        ]

    async def waiting(self) -> int:
        return sum(1 for row in await self.list() if row["waiting"])

    async def card(self, invite_id: int) -> dict[str, Any]:
        """Everything the administrator sees of one invitation."""
        invite = await self.get(invite_id)
        messages = await self._db.list_invite_messages(invite.id)
        last = messages[-1] if messages else None
        return {
            "invite": self.summary(
                invite,
                messages=len(messages),
                last_author=last["author"] if last else None,
                last_message_at=last["created_at"] if last else None,
            ),
            "fields": [
                spec.as_dict() | {"label": spec.label, "max_chars": spec.max_chars}
                for spec in await self.fields()
            ],
            "application": invite.application,
            "missing": await self.missing(invite.application),
            "offered": await self.offered_models(invite, with_gone=True),
            "resolution": invite.resolution,
            "messages": messages,
            # Whether an answer also goes out as a letter, and where to.
            "letters": (
                self._letters.reach(invite.application.get("contact_email"))
                if self._letters is not None else {"server": False, "to": None}
            ),
        }

    async def view(
        self, invite: InviteRecord, *, base: str, self_url: str, page_url: str
    ) -> dict[str, Any]:
        """What the holder of the link is shown, as JSON. Nothing of the
        installation beyond what the administrator put into the invitation."""
        fields = await self.fields()
        actions: dict[str, Any] = {}
        if invite.status == "open":
            actions["save"] = {
                "method": "PUT", "url": f"{self_url}/application",
                "body": "a JSON object with any of the fields; null clears one",
            }
            actions["submit"] = {"method": "POST", "url": f"{self_url}/submit"}
        if invite.status in LIVE:
            actions["ask"] = {
                "method": "POST", "url": f"{self_url}/messages", "body": {"text": "…"},
            }
        if invite.status == "submitted":
            actions["wait"] = {"method": "GET", "url": f"{self_url}?wait={MAX_WAIT_S}"}
        if invite.status == "approved":
            actions["token"] = {"method": "POST", "url": f"{self_url}/token"}
        out: dict[str, Any] = {
            "kind": "model-router-invitation",
            "status": invite.status,
            "expires_at": invite.expires_at,
            "next": _NEXT.get(invite.status, ""),
            "page_url": page_url,
            "actions": actions,
            "fields": [spec.as_dict() for spec in fields],
            "application": {spec.name: invite.application.get(spec.name) for spec in fields},
            "missing": await self.missing(invite.application) if invite.status == "open" else [],
            "offered_models": await self.offered_models(invite),
            "messages": [
                {
                    "id": m["id"],
                    "from": "administrator" if m["author"] == "admin" else "applicant",
                    "text": m["text"],
                    "at": m["created_at"],
                }
                for m in await self._db.list_invite_messages(invite.id)
            ],
        }
        if self.decision_usually and invite.status in ("open", "submitted"):
            out["decision_usually"] = self.decision_usually
        if invite.status in ("approved", "claimed") and invite.resolution:
            # What was granted, which may differ from what was asked.
            out["project"] = invite.resolution
            out["connect"] = connect_words(base)
        return out


def connect_words(base: str) -> dict[str, Any]:
    """How to call the router. The header is a pattern, never a real token: this
    block gets printed."""
    return {
        "mcp": f"{base}/mcp",
        "rest": f"{base}/api/v1",
        # The base URL for a client written for OpenAI; the token is its key.
        "openai": f"{base}/v1",
        "header": "Authorization: Bearer <token>",
        "first_call": "the MCP tool get_project, or GET /api/v1/project",
        "openai_paths": [
            "GET /v1/models", "POST /v1/chat/completions", "POST /v1/embeddings",
            "POST /v1/images/generations", "POST /v1/images/edits",
        ],
        # The rest in words: what is where, errors, a model that does not answer.
        "docs": f"{base}/llms.txt",
        "network": NETWORK_WORDS,
        "replace_token": "POST /api/v1/project/token with the current token",
    }
