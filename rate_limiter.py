"""
Centralized rate limiter for Gemini API calls.
Token-bucket pacing + global backoff on 429 + pipeline lock.
"""

import asyncio
import logging
import time

from config import GEMINI_RPM, GEMINI_BACKOFF_SECONDS

logger = logging.getLogger(__name__)


class GeminiRateLimiter:
    """
    Rate limiter for all Gemini API calls.

    - Token bucket: enforces max RPM by spacing calls apart.
    - Global backoff: when any call gets 429, ALL calls pause.
    - Pipeline lock: prevents concurrent pipeline runs.
    """

    def __init__(self, rpm: int = GEMINI_RPM):
        self._min_interval = 60.0 / rpm
        self._last_call: float = 0.0
        self._backoff_until: float = 0.0
        self._lock = asyncio.Lock()
        self._pipeline_lock = asyncio.Lock()

    async def acquire(self) -> None:
        """Wait until it's safe to make a Gemini API call."""
        async with self._lock:
            now = time.monotonic()

            # Respect global backoff
            if now < self._backoff_until:
                wait = self._backoff_until - now
                logger.info(f"Rate limiter: global backoff, waiting {wait:.1f}s")
                await asyncio.sleep(wait)
                now = time.monotonic()

            # Enforce minimum interval between calls
            elapsed = now - self._last_call
            if elapsed < self._min_interval:
                wait = self._min_interval - elapsed
                logger.debug(f"Rate limiter: pacing, waiting {wait:.1f}s")
                await asyncio.sleep(wait)

            self._last_call = time.monotonic()

    def report_rate_limit(self) -> None:
        """Called when a 429 is received. Sets global backoff for all calls."""
        self._backoff_until = time.monotonic() + GEMINI_BACKOFF_SECONDS
        logger.warning(
            f"Rate limiter: 429 received, global backoff for {GEMINI_BACKOFF_SECONDS}s"
        )

    @property
    def pipeline_lock(self) -> asyncio.Lock:
        """Lock to prevent concurrent pipeline runs."""
        return self._pipeline_lock


# ─── Singleton ──────────────────────────────────────────────────

_limiter: GeminiRateLimiter | None = None


def get_limiter() -> GeminiRateLimiter:
    """Get the global rate limiter singleton."""
    global _limiter
    if _limiter is None:
        _limiter = GeminiRateLimiter()
    return _limiter
