"""The owner of a server goes first: a cap and a queue per provider (ADR-0011, §5).

Some servers exist for another job and the router is a guest on them. Two
things happen before a request leaves for such a server. It takes one of
`max_concurrency` slots, waiting in line when all are taken; and, where the
server says how long its own queue is, it holds back while somebody waits
there. Both share one deadline, `queue_timeout_s`, after which the answer is
`provider_busy`. The third means, a priority in the request itself, belongs to
the adapter.

Everything is in this process, which is the only one that sends requests: the
service runs a single worker (ADR-0003). Within the line requests go first come,
first served; projects have no rank among themselves.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, AsyncIterator

from router_mcp.domain import progress
from router_mcp.domain.errors import ProviderBusy

if TYPE_CHECKING:
    from router_mcp.adapters.base import ProviderAdapter

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 30.0
# With the read timeout of a connection (300 s) it stays under the 600 s nginx
# waits, so the caller hears `provider_busy` from the router and not a 504.
MAX_TIMEOUT_S = 240.0
MAX_CONCURRENCY = 1000
# How often a waiting request looks at the server's own queue again.
PROBE_EVERY_S = 1.0
# The advice in `provider_busy` before any run was timed.
_FIRST_GUESS_S = 5.0


@dataclass(slots=True)
class _Lane:
    limit: int | None = None
    timeout_s: float = DEFAULT_TIMEOUT_S
    in_flight: int = 0
    waiting: deque[asyncio.Future] = field(default_factory=deque)
    # How long a run holds a slot, smoothed: what `retry_after_s` is made of.
    hold_s: float | None = None

    def free(self) -> bool:
        return self.limit is None or self.in_flight < self.limit

    def admit(self) -> None:
        """Hand free slots to the head of the line. The slot is counted here,
        by whoever gives it, so nobody can take it in between."""
        while self.waiting and self.free():
            turn = self.waiting.popleft()
            if not turn.done():
                self.in_flight += 1
                turn.set_result(None)

    def release(self) -> None:
        self.in_flight -= 1
        self.admit()


class ProviderQueue:
    def __init__(self, probe_every_s: float = PROBE_EVERY_S) -> None:
        self._lanes: dict[str, _Lane] = {}
        self._probe_every = probe_every_s

    def _lane(self, provider_id: str) -> _Lane:
        return self._lanes.setdefault(provider_id, _Lane())

    def configure(
        self, provider_id: str, limit: int | None = None, timeout_s: float | None = None
    ) -> None:
        """Set a provider's cap. Takes effect at once: a raised one lets the
        line move, a lowered one is reached as running requests finish."""
        lane = self._lane(provider_id)
        lane.limit = limit
        lane.timeout_s = DEFAULT_TIMEOUT_S if timeout_s is None else timeout_s
        lane.admit()

    def load(self, provider_id: str) -> dict[str, int]:
        lane = self._lanes.get(provider_id)
        return {
            "in_flight": lane.in_flight if lane else 0,
            "waiting": len(lane.waiting) if lane else 0,
        }

    @asynccontextmanager
    async def slot(
        self, provider_id: str, adapter: "ProviderAdapter"
    ) -> AsyncIterator[float | None]:
        """Hold a slot for the length of one call. Yields the seconds spent in
        line, None for a request that went straight through."""
        lane = self._lane(provider_id)
        asked = time.monotonic()
        deadline = asked + lane.timeout_s
        waited = await self._take(provider_id, lane, deadline)
        entered: float | None = None
        try:
            held_back = await self._let_owner_first(provider_id, lane, adapter, deadline)
            entered = time.monotonic()
            yield entered - asked if waited or held_back else None
        finally:
            if entered is not None:
                held = time.monotonic() - entered
                lane.hold_s = held if lane.hold_s is None else 0.7 * lane.hold_s + 0.3 * held
            lane.release()

    async def _take(self, provider_id: str, lane: _Lane, deadline: float) -> bool:
        """Take a slot. True when it had to be waited for."""
        if lane.free() and not lane.waiting:
            lane.in_flight += 1
            return False
        progress.emit(
            "queue", "ждём свободный слот",
            provider=provider_id, ahead=len(lane.waiting),
        )
        turn = asyncio.get_running_loop().create_future()
        lane.waiting.append(turn)
        try:
            # Not `wait_for`: at the deadline it cancels the future, and a slot
            # handed over in that same instant would be lost.
            await asyncio.wait({turn}, timeout=max(0.0, deadline - time.monotonic()))
        except asyncio.CancelledError:
            if turn.done():
                lane.release()
            else:
                lane.waiting.remove(turn)
            raise
        if not turn.done():
            lane.waiting.remove(turn)
            raise self._busy(
                provider_id, lane, f"no free slot within {lane.timeout_s:g}s"
            )
        return True

    async def _let_owner_first(
        self, provider_id: str, lane: _Lane, adapter: "ProviderAdapter", deadline: float
    ) -> bool:
        """Wait while the server has requests of its own in line. True when
        there was something to wait for.

        A server that does not say goes ahead: the probe is a courtesy, and a
        metrics page that is down must not take the models down with it.
        """
        told = False
        while await adapter.requests_waiting():
            if not told:
                told = True
                progress.emit(
                    "queue", "у сервера своя очередь, уступаем",
                    provider=provider_id,
                )
            left = deadline - time.monotonic()
            if left <= 0:
                raise self._busy(
                    provider_id, lane,
                    f"its own queue did not empty within {lane.timeout_s:g}s",
                )
            await asyncio.sleep(min(self._probe_every, left))
        return told

    @staticmethod
    def _busy(provider_id: str, lane: _Lane, why: str) -> ProviderBusy:
        guess = lane.hold_s if lane.hold_s is not None else _FIRST_GUESS_S
        hint: dict[str, Any] = {"kind": "provider_busy", "provider": provider_id}
        return ProviderBusy(
            f"Provider {provider_id!r} is busy: {why}. Nothing was sent; try again later",
            provider=provider_id,
            retry_after_s=float(min(60, max(1, round(guess)))),
            hint=hint,
        )
