"""Client-side rate limiting and retry backoff. Pure logic: no I/O, easy to test."""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable


class TokenBucket:
    """Classic token bucket. `acquire()` blocks until a token is available.

    rate=4.0, capacity=4 means: at most 4 requests in any burst, refilled at 4/s.
    """

    def __init__(
        self,
        rate: float,
        capacity: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if rate <= 0:
            raise ValueError("rate must be > 0")
        self.rate = rate
        self.capacity = capacity if capacity is not None else max(1.0, rate)
        self.tokens = self.capacity
        self.clock = clock
        self.sleep = sleep
        self.updated = clock()
        self.lock = threading.Lock()

    def _refill(self) -> None:
        now = self.clock()
        self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
        self.updated = now

    def try_acquire(self) -> bool:
        with self.lock:
            self._refill()
            if self.tokens >= 1:
                self.tokens -= 1
                return True
            return False

    def acquire(self) -> float:
        """Block until a token is available. Returns seconds waited."""
        waited = 0.0
        while True:
            with self.lock:
                self._refill()
                if self.tokens >= 1:
                    self.tokens -= 1
                    return waited
                wait = (1 - self.tokens) / self.rate
            self.sleep(wait)
            waited += wait


def backoff_delay(
    attempt: int,
    retry_after: float | None = None,
    base: float = 0.5,
    cap: float = 30.0,
    rng: Callable[[], float] = random.random,
) -> float:
    """Exponential backoff with full jitter (AWS Architecture Blog's recommended variant).

    attempt=0 -> up to 0.5s, 1 -> up to 1s, 2 -> up to 2s ... capped at 30s.
    If the server sent Retry-After, never retry sooner than that.
    """
    exp = min(cap, base * (2**attempt))
    delay = rng() * exp
    if retry_after is not None:
        delay = max(delay, retry_after)
    return delay


def bad_backoff_delay(attempt: int, retry_after: float | None = None, **_: object) -> float:
    """BAD RELEASE `no-backoff`: retries immediately and ignores Retry-After.

    Looks harmless in a code review ('faster retries = fresher data!'),
    but it turns one 429 into a storm of 429s. The outbound_429_rate check catches it.
    """
    return 0.0
