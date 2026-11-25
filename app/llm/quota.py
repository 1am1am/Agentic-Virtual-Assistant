"""Token bucket for LLM_MAX_CALLS_PER_MINUTE (M01 §8 quota guard).

Owner: M1 | Layer: L0 | Status: implemented (T1.6 chunk B)
Shared platform code (owner M1). Any module may import it.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

import threading
import time
from collections.abc import Callable


class TokenBucket:
    """A thread-safe token bucket: `capacity` tokens, refilled evenly over one minute.

    `acquire()` reserves one token. If none is free it sleeps until one is, but only up to
    `max_wait_seconds`; a longer wait is refused (returns False) and reserves nothing. Time and
    sleeping are injected so tests never wait. This is a monotonic clock, not `timeutil.now()`.

    >>> t = [0.0]
    >>> bucket = TokenBucket(2, clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s))
    >>> [bucket.acquire(max_wait_seconds=0) for _ in range(3)]
    [True, True, False]
    >>> t[0] = 30.0  # 30 s later one token (2 per 60 s) is back
    >>> bucket.acquire(max_wait_seconds=0)
    True
    """

    def __init__(
        self,
        capacity: int,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if capacity < 1:
            raise ValueError("capacity must be at least 1")
        self._capacity = float(capacity)
        self._rate = capacity / 60.0  # tokens per second
        self._clock = clock
        self._sleep = sleep
        self._tokens = float(capacity)
        self._updated = clock()
        self._lock = threading.Lock()

    @property
    def capacity(self) -> int:
        """The number of calls allowed per minute."""
        return int(self._capacity)

    def acquire(self, *, max_wait_seconds: float = 10.0) -> bool:
        """Take one token, waiting at most `max_wait_seconds`. Return False if refused."""
        with self._lock:
            now = self._clock()
            self._tokens = min(self._capacity, self._tokens + (now - self._updated) * self._rate)
            self._updated = now
            if self._tokens >= 1.0:
                self._tokens -= 1.0
                return True
            wait = (1.0 - self._tokens) / self._rate
            if wait > max_wait_seconds:
                return False
            self._tokens -= 1.0  # reserve now (may go negative) so later callers queue behind us
        self._sleep(wait)
        return True
