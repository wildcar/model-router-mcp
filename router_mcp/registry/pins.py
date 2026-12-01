"""Pinned hosts against the hosts a marketplace still has.

A row pinned to hosts (`provider_routing`, OpenRouter's `provider` object) is a
promise that somebody on that list serves the model. OpenRouter drops a host
from a model without a word: the request still goes out with the old list, and
whoever is left takes all of it. On 2026-11-30 three of the four hosts GLM 5.3
Flash was pinned to were gone, the last one answered a third of the requests
with 429, and the first anyone knew of it was the failure alarm.

This module is the comparison alone, so it can be tested without a provider:
which hosts a routing object names, and which of them the live list lacks.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

# The two keys that name hosts a request should land on. `ignore` names hosts
# to avoid, and one of those disappearing is nobody's problem.
_PIN_KEYS = ("only", "order")


@dataclass(slots=True, frozen=True)
class PinState:
    """What the last check found for one pinned row."""

    provider_id: str
    model_id: str
    # Every host `only` and `order` name, in the operator's spelling.
    pinned: tuple[str, ...]
    # Those of them the provider no longer lists for this model.
    missing: tuple[str, ...]
    # The hosts of `only` that still serve, or None when the row has no `only`:
    # with `order` alone OpenRouter falls through to any other host.
    left: tuple[str, ...] | None
    # How many hosts `only` names, so the console can say «1 из 4».
    only_total: int
    checked_at: str

    @property
    def broken(self) -> bool:
        return bool(self.missing)

    def as_dict(self) -> dict[str, Any]:
        return {
            "pinned": list(self.pinned),
            "missing": list(self.missing),
            "left": None if self.left is None else list(self.left),
            "only_total": self.only_total,
            "checked_at": self.checked_at,
        }


def _names(routing: Mapping[str, Any], key: str) -> list[str]:
    value = routing.get(key)
    if not isinstance(value, list):
        return []
    return [v.strip() for v in value if isinstance(v, str) and v.strip()]


def pinned_hosts(routing: Mapping[str, Any]) -> tuple[str, ...]:
    """The hosts a routing object sends requests to, each once, in order."""
    seen: dict[str, None] = {}
    for key in _PIN_KEYS:
        for name in _names(routing, key):
            seen.setdefault(name, None)
    return tuple(seen)


def _known(hosts: Iterable[str]) -> set[str]:
    """Every spelling that matches a live host: the tag and its bare slug.

    «novita/fp8» is listed, so both `novita/fp8` and `novita` are served; a pin
    to `novita/fp4` is not, which is exactly the case worth reporting.
    """
    known: set[str] = set()
    for host in hosts:
        name = host.strip().lower()
        if not name:
            continue
        known.add(name)
        known.add(name.split("/", 1)[0])
    return known


def check(
    provider_id: str,
    model_id: str,
    routing: Mapping[str, Any],
    hosts: Iterable[str],
    checked_at: str,
) -> PinState:
    """Hold a routing object against the hosts that serve the model now."""
    known = _known(hosts)
    pinned = pinned_hosts(routing)
    only = tuple(dict.fromkeys(_names(routing, "only")))
    return PinState(
        provider_id=provider_id,
        model_id=model_id,
        pinned=pinned,
        missing=tuple(h for h in pinned if h.lower() not in known),
        left=tuple(h for h in only if h.lower() in known) if only else None,
        only_total=len(only),
        checked_at=checked_at,
    )
