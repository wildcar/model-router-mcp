"""A brake on guessing: after so many wrong tries from one address, nothing is
looked up for that address for a while.

The console login has had one of its own since it was written (`web/auth.py`);
this is the same idea as a thing other open doors can share. The invitation
links use it: a code is 256 random bits and cannot be guessed, so the brake is
there to keep a flood of wrong ones off the database, not to save the secret.
"""

from __future__ import annotations

import math
import time

# How many addresses are remembered before the stale ones are swept. A flood
# from many addresses must not turn the brake itself into the memory problem.
_SWEEP_ABOVE = 5000


class Brake:
    def __init__(self, max_failures: int = 10, window_s: int = 600) -> None:
        self.max_failures = max_failures
        self.window_s = window_s
        self._failures: dict[str, list[float]] = {}
        # The next sweep waits until the table has doubled or a window has
        # passed: in a flood of fresh addresses nothing is stale, and a sweep
        # per wrong try would walk all of them for nothing.
        self._sweep_above = _SWEEP_ABOVE
        self._sweep_after = 0.0

    def blocked(self, key: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        recent = [t for t in self._failures.get(key, ()) if now - t < self.window_s]
        if recent:
            self._failures[key] = recent
        else:
            self._failures.pop(key, None)
        return len(recent) >= self.max_failures

    def retry_after(self, key: str, now: float | None = None) -> int:
        """Whole seconds until `key` is looked up again; 0 when it is not blocked.

        The block ends when fewer than `max_failures` tries are left inside the
        window, so it is the try that many places from the end that has to age
        out, not the latest one.
        """
        now = time.time() if now is None else now
        recent = [t for t in self._failures.get(key, ()) if now - t < self.window_s]
        if len(recent) < self.max_failures:
            return 0
        closes_at = recent[len(recent) - self.max_failures] + self.window_s
        return max(1, math.ceil(closes_at - now))

    def record(self, key: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        size = len(self._failures)
        if size > self._sweep_above or (size > _SWEEP_ABOVE and now >= self._sweep_after):
            self._failures = {
                k: kept for k, v in self._failures.items()
                if (kept := [t for t in v if now - t < self.window_s])
            }
            self._sweep_above = max(_SWEEP_ABOVE, 2 * len(self._failures))
            self._sweep_after = now + self.window_s
        self._failures.setdefault(key, []).append(now)
