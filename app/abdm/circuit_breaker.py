"""Async-safe Circuit Breaker for outbound ABDM Gateway calls (Day 30)."""

from __future__ import annotations

import time
from typing import Any, Optional


class CircuitBreaker:
    """Three-state circuit breaker (CLOSED -> OPEN -> HALF_OPEN -> CLOSED) with single-probe HALF_OPEN."""

    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"

    def __init__(self, failure_threshold: int = 5, recovery_seconds: float = 30.0):
        self.failure_threshold = max(1, int(failure_threshold))
        self.recovery_seconds = max(0.0, float(recovery_seconds))
        self._state: str = self.CLOSED
        self._failure_count: int = 0
        self._opened_at: float = 0.0
        self._half_open_probe_in_flight: bool = False

    @property
    def state(self) -> str:
        """Pure read of effective circuit state (no side-effect mutation)."""
        if self._state == self.OPEN and (time.monotonic() - self._opened_at) >= self.recovery_seconds:
            return self.HALF_OPEN
        return self._state

    def allow_request(self) -> bool:
        """Returns True if a request is allowed. In HALF_OPEN, allows only one probe at a time."""
        effective = self.state
        if effective == self.CLOSED:
            return True
        if effective == self.HALF_OPEN:
            if self._half_open_probe_in_flight:
                return False
            self._state = self.HALF_OPEN
            self._half_open_probe_in_flight = True
            return True
        return False

    def record_success(self) -> None:
        self._failure_count = 0
        self._state = self.CLOSED
        self._opened_at = 0.0
        self._half_open_probe_in_flight = False

    def record_failure(self, started_at: Optional[float] = None) -> None:
        """Records a failure; ignores stale failures from requests that started before the current OPEN window."""
        if self._state == self.OPEN and started_at is not None and started_at < self._opened_at:
            return
        self._half_open_probe_in_flight = False
        self._failure_count += 1
        if self._state == self.HALF_OPEN or self._failure_count >= self.failure_threshold:
            self._state = self.OPEN
            self._opened_at = time.monotonic()

    def reset(self) -> None:
        self.record_success()

    def snapshot(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "failure_count": self._failure_count,
            "failure_threshold": self.failure_threshold,
            "recovery_seconds": self.recovery_seconds,
        }
