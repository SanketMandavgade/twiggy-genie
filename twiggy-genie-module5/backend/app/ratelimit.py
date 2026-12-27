import time
from collections import deque
from collections.abc import Callable


class RateLimiter:
    """Sliding-window limiter, in memory. Correct for one server process (our deployment);
    several processes would each keep their own counts."""

    def __init__(self, limit: int, window_seconds: float = 60.0, clock: Callable[[], float] = time.monotonic):
        self.limit, self.window, self._clock = limit, window_seconds, clock
        self._hits: dict[str, deque[float]] = {}

    def allow(self, key: str) -> bool:
        now = self._clock()
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= now - self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            return False
        hits.append(now)
        if len(self._hits) > 10_000:  # bound memory: forget idle keys
            self._hits = {k: v for k, v in self._hits.items() if v and v[-1] > now - self.window}
        return True
