"""Exponential backoff and Retry-After handling for throttled email APIs (WBS 5.9)."""

from __future__ import annotations

import logging
import time
from typing import Callable, TypeVar

from durag.polling.base import TransientProviderError

logger = logging.getLogger("durag.polling.retry")

T = TypeVar("T")


def retry_with_backoff(
    operation: Callable[[], T],
    *,
    max_attempts: int = 4,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> T:
    """Execute `operation`, retrying on TransientProviderError with Retry-After or backoff."""
    attempt = 0
    while True:
        attempt += 1
        try:
            return operation()
        except TransientProviderError as exc:
            if attempt >= max_attempts:
                raise
            delay = (
                exc.retry_after_seconds
                if exc.retry_after_seconds is not None and exc.retry_after_seconds > 0
                else min(max_delay, base_delay * (2 ** (attempt - 1)))
            )
            delay = min(max_delay, delay)
            logger.warning(
                "Transient email provider error (attempt %d/%d): %s; retrying in %.2fs",
                attempt,
                max_attempts,
                exc,
                delay,
            )
            sleep_fn(delay)
