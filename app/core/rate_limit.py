"""Small bounded in-process rate limiter for public and authentication endpoints."""

from __future__ import annotations

import time
from collections import defaultdict, deque


class InMemoryRateLimiter:
    def __init__(self) -> None:
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._blocked_until: dict[str, float] = {}

    def allow(self, key: str, *, limit: int, window_seconds: int) -> bool:
        now = time.monotonic()
        blocked_until = self._blocked_until.get(key)
        if blocked_until is not None:
            if now < blocked_until:
                return False
            self._blocked_until.pop(key, None)

        bucket = self._buckets[key]
        cutoff = now - window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= limit:
            return False
        bucket.append(now)
        return True

    def retry_after(self, key: str, *, window_seconds: int) -> int:
        blocked_until = self._blocked_until.get(key)
        if blocked_until is not None:
            return max(1, int(blocked_until - time.monotonic()) + 1)
        bucket = self._buckets.get(key)
        if not bucket:
            return window_seconds
        return max(1, int(bucket[0] + window_seconds - time.monotonic()) + 1)

    def reset(self) -> None:
        self._buckets.clear()
        self._blocked_until.clear()


rate_limiter = InMemoryRateLimiter()
