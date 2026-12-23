"""Where a request may travel: the three perimeters (ADR-0011).

A provider stands in one of them, and a project names the widest one its data
may reach. Each contains the ones before it: a project let into `national`
also uses the servers of the network it lives in.
"""

from __future__ import annotations

INTERNAL = "internal"  # a server inside the installation's own network
NATIONAL = "national"  # a hosted service in the same country
FOREIGN = "foreign"    # a hosted service abroad, or one nobody placed

# From the narrowest to the widest.
PERIMETERS = (INTERNAL, NATIONAL, FOREIGN)


def clean_perimeter(value: object) -> str | None:
    """A perimeter as a caller typed it, or None when it is not one.
    `external` is what `foreign` was called while there were only two."""
    text = str(value or "").strip()
    text = FOREIGN if text == "external" else text
    return text if text in PERIMETERS else None


def provider_perimeter(stored: str | None) -> str:
    """A provider's stored value. What cannot be read is the farthest one, so
    a broken row is out of reach of every project that has a border."""
    return stored if stored in (INTERNAL, NATIONAL) else FOREIGN


def project_perimeter(perimeter_only: object, stored: str | None) -> str:
    """A project's border from its two columns. `perimeter_only` came first and
    still holds the whole answer for a build that knows no other: set, the
    project has a border, and only `national` moves it past the network."""
    if not perimeter_only:
        return FOREIGN
    return NATIONAL if stored == NATIONAL else INTERNAL


def beyond(provider: str | None, border: str) -> bool:
    """Is this provider farther than the project's data may go?"""
    order = PERIMETERS.index
    return order(provider_perimeter(provider)) > order(border)
