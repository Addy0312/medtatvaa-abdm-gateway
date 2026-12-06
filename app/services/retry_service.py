"""Outbound retry with exponential backoff and persistent Dead-Letter Queue (Day 26)."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.entities import DeadLetterEvent

logger = logging.getLogger(__name__)


def is_retryable_abdm_result(result: dict[str, Any]) -> bool:
    """Return True if an ABDM client response dict represents a transient failure worth retrying."""
    status_code = int(result.get("status_code", 503))
    if status_code in (429, 500, 502, 503, 504):
        return True
    if "error" in result and status_code >= 500:
        return True
    return False


async def execute_with_retry(
    operation: Callable[[], Awaitable[dict[str, Any]]],
    *,
    max_attempts: Optional[int] = None,
    base_delay_seconds: Optional[float] = None,
) -> tuple[dict[str, Any], int]:
    """
    Executes an async outbound ABDM operation with exponential backoff.
    Retries only on transient 5xx/429/transport errors; returns (last_result, attempts_used).
    """
    attempts_limit = max(1, max_attempts if max_attempts is not None else settings.ABDM_RETRY_MAX_ATTEMPTS)
    base_delay = base_delay_seconds if base_delay_seconds is not None else settings.ABDM_RETRY_BASE_DELAY_SECONDS

    last_result: dict[str, Any] = {"status_code": 503, "error": "No attempts executed"}
    for attempt in range(1, attempts_limit + 1):
        last_result = await operation()
        if not is_retryable_abdm_result(last_result):
            return last_result, attempt
        if attempt < attempts_limit and base_delay > 0:
            delay = base_delay * (2 ** (attempt - 1))
            await asyncio.sleep(delay)
    return last_result, attempts_limit


class DeadLetterService:
    """Manages persistence, listing, replay, and discarding of failed outbound ABDM events."""

    @staticmethod
    async def record_dead_letter(
        db: AsyncSession,
        *,
        request_id: str,
        method: str,
        endpoint: str,
        payload: dict[str, Any],
        attempts: int,
        last_status_code: Optional[int],
        last_error: Optional[str],
    ) -> DeadLetterEvent:
        event = DeadLetterEvent(
            id=str(uuid.uuid4()),
            request_id=request_id,
            method=method.upper(),
            endpoint=endpoint,
            payload_json=json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
            attempts=attempts,
            last_status_code=last_status_code,
            last_error=(last_error or "")[:1000] if last_error else None,
            status="PENDING_RETRY",
            created_at=datetime.now(timezone.utc),
        )
        db.add(event)
        await db.commit()
        await db.refresh(event)
        return event

    @staticmethod
    async def list_events(
        db: AsyncSession,
        *,
        status_filter: Optional[str] = None,
        limit: int = 50,
    ) -> list[DeadLetterEvent]:
        stmt = select(DeadLetterEvent).order_by(DeadLetterEvent.created_at.desc()).limit(min(max(limit, 1), 200))
        if status_filter:
            stmt = stmt.where(DeadLetterEvent.status == status_filter.strip().upper())
        return list((await db.execute(stmt)).scalars().all())

    @staticmethod
    async def get_event(db: AsyncSession, event_id: str) -> Optional[DeadLetterEvent]:
        return (
            await db.execute(select(DeadLetterEvent).where(DeadLetterEvent.id == event_id))
        ).scalar_one_or_none()

    @staticmethod
    async def replay_event(
        db: AsyncSession,
        event_id: str,
        sender: Callable[[str, str, dict[str, Any], str], Awaitable[dict[str, Any]]],
    ) -> Optional[DeadLetterEvent]:
        event = await DeadLetterService.get_event(db, event_id)
        if event is None:
            return None
        payload = json.loads(event.payload_json)
        result = await sender(event.method, event.endpoint, payload, event.request_id)
        sc = int(result.get("status_code", 503))
        event.attempts = (event.attempts or 0) + 1
        event.last_status_code = sc
        if 200 <= sc < 300 and "error" not in result:
            event.status = "REPLAYED"
            event.last_error = None
        else:
            event.status = "PENDING_RETRY"
            event.last_error = str(result.get("error") or result.get("body") or sc)[:1000]
        await db.commit()
        await db.refresh(event)
        return event

    @staticmethod
    async def discard_event(db: AsyncSession, event_id: str) -> Optional[DeadLetterEvent]:
        event = await DeadLetterService.get_event(db, event_id)
        if event is None:
            return None
        event.status = "DISCARDED"
        await db.commit()
        await db.refresh(event)
        return event
