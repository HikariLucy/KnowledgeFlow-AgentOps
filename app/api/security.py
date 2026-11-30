"""Optional API key authentication and in-memory sliding-window rate limiting."""

from collections import deque
import secrets
import threading
import time

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import APIKeyHeader

from app.core.config import Settings, get_settings

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


class InMemoryRateLimiter:
    """Thread-safe 60-second sliding-window rate limiter keyed by client and route."""

    def __init__(self, window_seconds: float = 60.0) -> None:
        self._window_seconds = window_seconds
        self._buckets: dict[tuple[str, str], deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: tuple[str, str], limit: int) -> bool:
        """Record a request timestamp and return True if within the allowed limit."""
        if limit <= 0:
            return True
        now = time.monotonic()
        cutoff = now - self._window_seconds
        with self._lock:
            bucket = self._buckets.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                return False
            bucket.append(now)
            return True

    def reset(self) -> None:
        """Clear all rate-limiter buckets (used in tests)."""
        with self._lock:
            self._buckets.clear()


_rate_limiter = InMemoryRateLimiter(window_seconds=60.0)


def reset_rate_limiter() -> None:
    """Reset the shared in-memory API rate limiter."""
    _rate_limiter.reset()


def verify_api_access(
    request: Request,
    provided_key: str | None = Depends(api_key_header),
    settings: Settings = Depends(get_settings),
) -> None:
    """Enforce optional X-API-Key authentication and per-minute rate limits."""
    expected_key = settings.api_auth_key
    if expected_key is not None:
        expected_bytes = expected_key.get_secret_value().encode("utf-8")
        provided_bytes = (provided_key or "").encode("utf-8")
        if not provided_key or not secrets.compare_digest(provided_bytes, expected_bytes):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="API key required",
                headers={"WWW-Authenticate": "APIKey"},
            )

    limit = settings.api_rate_limit_per_minute
    if limit > 0:
        client_host = request.client.host if request.client is not None else "unknown"
        if not _rate_limiter.check((client_host, request.url.path), limit):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Rate limit exceeded",
                headers={"Retry-After": "60"},
            )
