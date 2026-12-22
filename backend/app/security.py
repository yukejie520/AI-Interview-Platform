"""Guest cookie signing, internal service-token check and rate limiting."""
from __future__ import annotations

import hashlib
import hmac
import threading
import time
from collections import deque

from .errors import AppError


def _sig(guest_id: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), guest_id.encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def issue_guest_cookie_value(guest_id: str, secret: str) -> str:
    return f"{guest_id}.{_sig(guest_id, secret)}"


def verify_guest_cookie_value(value: str | None, secret: str) -> str | None:
    if not value or "." not in value:
        return None
    guest_id, _, sig = value.rpartition(".")
    expected = _sig(guest_id, secret)
    if not hmac.compare_digest(sig, expected):
        return None
    return guest_id


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def require_internal_token(provided: str | None, expected: str) -> None:
    if not provided or not constant_time_equals(provided, expected):
        raise AppError(401, "INTERNAL_UNAUTHORIZED", "内部服务凭据无效", retryable=False)


class SlidingWindowRateLimiter:
    """In-process rate limiter for guest creation. Single-node MVP."""

    def __init__(self, limit: int, window_seconds: float = 60.0) -> None:
        self.limit = limit
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str) -> tuple[bool, int]:
        now = time.monotonic()
        with self._lock:
            q = self._hits.setdefault(key, deque())
            while q and now - q[0] > self.window:
                q.popleft()
            if len(q) >= self.limit:
                retry_after_ms = int((self.window - (now - q[0])) * 1000) if q else 1000
                return False, max(retry_after_ms, 1000)
            q.append(now)
            return True, 0