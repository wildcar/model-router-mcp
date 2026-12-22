"""Providers that exist as rows (ADR-0011): build, rebuild and drop adapters.

Every other adapter is constructed once, in `bootstrap`, from settings. An
`openai-compat` provider is created in the console while the service runs, and
has to answer the next request without a restart — so this object owns the one
adapter dictionary the router, the registry and the console all read, and
replaces an entry in place when its row changes.

The key never passes through here as data: the row names it
(`PROVIDER_<ID>_API_KEY`) and the settings read it from the environment.
"""

from __future__ import annotations

import logging
import math
import re
from typing import Any, Callable

import httpx

from router_mcp.adapters.base import ProviderAdapter
from router_mcp.adapters.openai_compat import OpenAICompatAdapter
from router_mcp.config import Settings
from router_mcp.domain.errors import BadRequest, Conflict, NotFound
from router_mcp.storage.database import (
    CURRENCIES,
    PERIMETERS,
    ROW_ADAPTER,
    Database,
    ServiceProviderRecord,
)

logger = logging.getLogger(__name__)

# A slug: it goes into URLs, log rows and the name of an environment variable.
_ID_RE = re.compile(r"[a-z][a-z0-9-]{1,39}")
_URL_RE = re.compile(r"https?://[^\s/]+(/\S*)?", re.IGNORECASE)
CATALOG_SCOPES = ("full", "browse")


def cost_factor(value: Any, label: str = "Множитель") -> float | None:
    """A multiplier on a provider-reported sum, or None for «не задан».

    Shared with the model card, whose own factor obeys the same rule, and with
    the price of a gateway's units (`label` names the field). Zero is
    refused because it would book every request of a paid gateway as free and
    call that the provider's own figure.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        number = float(str(value).replace(",", ".").replace(" ", ""))
    except ValueError as exc:
        raise BadRequest(f"{label}: нужно число") from exc
    if isinstance(value, bool) or not math.isfinite(number) or not 0 < number <= 1e6:
        raise BadRequest(
            f"{label}: больше нуля и не больше миллиона, пустое значение снимает настройку"
        )
    return number


class ProviderRows:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        adapters: dict[str, ProviderAdapter],
        *,
        load_blob: Callable[[str], bytes] | None = None,
        # Tests answer for the server; production leaves it alone.
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._db = db
        self._adapters = adapters
        self._load_blob = load_blob
        self._transport = transport
        self._registry: Any = None

    def bind_registry(self, registry: Any) -> None:
        self._registry = registry

    # --- adapters ---------------------------------------------------------
    def _build(self, row: ServiceProviderRecord) -> OpenAICompatAdapter:
        return OpenAICompatAdapter(
            row.id,
            row.base_url,
            display_name=row.display_name,
            api_key=self._settings.provider_api_key(row.id),
            perimeter=row.perimeter,
            catalog_scope=row.catalog_scope,
            timeout_seconds=self._settings.http_timeout_seconds,
            retries=self._settings.http_retries,
            caps_price=row.caps_price,
            load_blob=self._load_blob,
            transport=self._transport,
        )

    async def _install(self, row: ServiceProviderRecord) -> None:
        old = self._adapters.get(row.id)
        adapter = self._build(row)
        if self._registry is not None:
            adapter.bind_registry(self._registry)
        # Swapped in before the old client is closed: a request that already
        # holds the old adapter finishes on it, the next one gets the new.
        self._adapters[row.id] = adapter
        if old is not None:
            try:
                await old.close()
            except Exception:  # pragma: no cover - best effort
                logger.warning("Error closing adapter %s", row.id, exc_info=True)

    async def load(self) -> int:
        """Build an adapter for every stored row. Called once, at start."""
        count = 0
        for row in await self._db.get_service_providers():
            if row.adapter == ROW_ADAPTER:
                await self._install(row)
                count += 1
        return count

    # --- rows -------------------------------------------------------------
    async def get(self, provider_id: str) -> ServiceProviderRecord:
        row = await self._db.get_service_provider(provider_id)
        if row is None:
            raise NotFound(f"Поставщик {provider_id!r} не найден")
        return row

    async def create(
        self,
        provider_id: str,
        display_name: str,
        base_url: str,
        perimeter: str,
        *,
        catalog_scope: str | None = None,
        pricing_url: str | None = None,
        currency: str | None = None,
        cost_factor: float | None = None,
        caps_price: float | None = None,
    ) -> ServiceProviderRecord:
        provider_id = (provider_id or "").strip().lower()
        if not _ID_RE.fullmatch(provider_id):
            raise BadRequest(
                "Идентификатор подключения: от 2 до 40 знаков, латинские буквы в "
                "нижнем регистре, цифры и дефис, первой идёт буква"
            )
        if provider_id in self._adapters or await self._db.get_service_provider(provider_id):
            raise Conflict(f"Поставщик {provider_id!r} уже есть")
        fields = self._validated(
            {
                "display_name": display_name,
                "base_url": base_url,
                "perimeter": perimeter,
                # A market is asked, a server of ours is mirrored: the sensible
                # default follows the perimeter, and the form may override it.
                "catalog_scope": catalog_scope
                or ("full" if perimeter == "internal" else "browse"),
                "pricing_url": pricing_url,
                "currency": currency or "USD",
                "cost_factor": cost_factor,
                "caps_price": caps_price,
            }
        )
        row = await self._db.create_provider_row(provider_id, **fields)
        await self._install(row)
        logger.info(
            "Provider row created: %s (%s, catalog %s)",
            row.id, row.perimeter, row.catalog_scope,
        )
        return row

    async def update(self, provider_id: str, fields: dict[str, Any]) -> ServiceProviderRecord:
        row = await self.get(provider_id)
        if row.adapter != ROW_ADAPTER:
            raise BadRequest(
                f"Поставщик {provider_id!r} встроенный: его адрес и периметр заданы "
                "кодом и настройками, в консоли он только включается и выключается"
            )
        fields = self._validated(fields)
        if not fields:
            raise BadRequest("Nothing to update")
        updated = await self._db.update_provider_row(provider_id, fields)
        assert updated is not None
        await self._install(updated)
        return updated

    async def delete(self, provider_id: str) -> None:
        row = await self.get(provider_id)
        if row.adapter != ROW_ADAPTER:
            raise BadRequest(f"Поставщик {provider_id!r} встроенный, удалить его нельзя")
        await self._db.delete_provider_row(provider_id)
        adapter = self._adapters.pop(provider_id, None)
        if adapter is not None:
            await adapter.close()
        logger.info("Provider row deleted: %s", provider_id)

    @staticmethod
    def _validated(fields: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in fields.items():
            text = str(value).strip() if value is not None else ""
            if key == "display_name":
                if not text:
                    raise BadRequest("У подключения должно быть название")
                out[key] = text[:100]
            elif key == "base_url":
                if not _URL_RE.fullmatch(text):
                    raise BadRequest(
                        "Адрес подключения: http:// или https://, обычно с /v1 на конце"
                    )
                out[key] = text.rstrip("/")
            elif key == "perimeter":
                if text not in PERIMETERS:
                    raise BadRequest(
                        f"Периметр: {' или '.join(PERIMETERS)}, получено {text!r}"
                    )
                out[key] = text
            elif key == "catalog_scope":
                if text not in CATALOG_SCOPES:
                    raise BadRequest(
                        f"Каталог: {' или '.join(CATALOG_SCOPES)}, получено {text!r}"
                    )
                out[key] = text
            elif key == "pricing_url":
                out[key] = text or None
            elif key == "currency":
                if text.upper() not in CURRENCIES:
                    raise BadRequest(
                        f"Валюта: {' или '.join(CURRENCIES)}, получено {text!r}"
                    )
                out[key] = text.upper()
            elif key == "cost_factor":
                out[key] = cost_factor(value)
            elif key == "caps_price":
                out[key] = cost_factor(value, "Цена миллиона caps")
            else:
                raise BadRequest(f"Неизвестное поле {key!r}")
        return out
