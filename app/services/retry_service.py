"""Outbound retry with jittered exponential backoff and persistent Dead-Letter Queue."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import random
import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import MedtatvaaBaseException
from app.models.entities import DeadLetterEvent

logger = logging.getLogger(__name__)


class DeadLetterConflictError(MedtatvaaBaseException):
    """Raised when attempting to replay a DLQ event that is not in PENDING_RETRY state."""

    def __init__(self, event_id: str, current_status: str) -> None:
        super().__init__(
            error_code="DLQ_REPLAY_CONFLICT",
            message=f"Dead-letter event '{event_id}' cannot be replayed from status '{current_status}'.",
            status_code=409,
            details={"event_id": event_id, "status": current_status},
        )


def is_retryable_abdm_result(result: dict[str, Any]) -> bool:
    """Return True if an ABDM client response dict represents a transient failure worth retrying."""
    if not isinstance(result, dict):
        return False
    if result.get("error_code") == "CIRCUIT_OPEN":
        return False
    status_code = int(result.get("status_code", 503))
    if status_code in (408, 429, 500, 502, 503, 504):
        return True
    if "error" in result and status_code >= 500:
        return True
    return False


async def execute_with_retry(
    operation: Callable[[], Awaitable[dict[str, Any]]],
    *,
    max_attempts: Optional[int] = None,
    base_delay_seconds: Optional[float] = None,
    max_delay_seconds: Optional[float] = None,
) -> tuple[dict[str, Any], int]:
    """
    Executes an async outbound ABDM operation with capped, jittered exponential backoff.
    Retries only on transient 408/429/5xx/transport errors (never on CIRCUIT_OPEN); returns (last_result, attempts_used).
    """
    attempts_limit = max(1, max_attempts if max_attempts is not None else settings.ABDM_RETRY_MAX_ATTEMPTS)
    base_delay = base_delay_seconds if base_delay_seconds is not None else settings.ABDM_RETRY_BASE_DELAY_SECONDS
    max_delay = max_delay_seconds if max_delay_seconds is not None else settings.ABDM_RETRY_MAX_DELAY_SECONDS

    last_result: dict[str, Any] = {"status_code": 503, "error": "No attempts executed"}
    for attempt in range(1, attempts_limit + 1):
        last_result = await operation()
        if not is_retryable_abdm_result(last_result):
            return last_result, attempt
        if attempt < attempts_limit and base_delay > 0:
            raw_delay = min(max_delay, base_delay * (2 ** (attempt - 1)))
            jittered = random.uniform(raw_delay * 0.5, raw_delay)
            await asyncio.sleep(jittered)
    return last_result, attempts_limit


async def dispatch_with_retry_and_dlq(
    db: AsyncSession,
    operation: Callable[[], Awaitable[dict[str, Any]]],
    *,
    request_id: str,
    method: str,
    endpoint: str,
    payload: dict[str, Any],
    include_hip_id: bool = False,
    headers: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """Executes an outbound ABDM call with retry and persists to DeadLetterEvent if still failing."""
    base_delay = 0.0 if settings.ENV.strip().lower() == "test" else settings.ABDM_RETRY_BASE_DELAY_SECONDS
    result, attempts = await execute_with_retry(operation, base_delay_seconds=base_delay)
    if isinstance(result, dict):
        sc = int(result.get("status_code", 503))
        if sc >= 500 or sc in (408, 429) or "error" in result:
            try:
                await DeadLetterService.record_dead_letter(
                    db,
                    request_id=request_id,
                    method=method,
                    endpoint=endpoint,
                    payload=payload,
                    attempts=attempts,
                    last_status_code=sc,
                    last_error=str(result.get("error") or result.get("body") or sc)[:1000],
                    include_hip_id=include_hip_id,
                    headers=headers,
                )
            except Exception:
                logger.exception("Failed to persist dead-letter event for request_id=%s", request_id)
    return result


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
        include_hip_id: bool = False,
        headers: Optional[dict[str, str]] = None,
    ) -> DeadLetterEvent:
        safe_headers = (
            {k: v for k, v in headers.items() if k.lower() != "authorization"}
            if headers
            else None
        )
        event = DeadLetterEvent(
            id=str(uuid.uuid4()),
            request_id=request_id,
            method=method.upper(),
            endpoint=endpoint,
            payload_json=json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
            include_hip_id=1 if include_hip_id else 0,
            headers_json=json.dumps(safe_headers, separators=(",", ":")) if safe_headers else None,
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
        sender: Callable[..., Awaitable[dict[str, Any]]],
    ) -> Optional[DeadLetterEvent]:
        event = await DeadLetterService.get_event(db, event_id)
        if event is None:
            return None
        if event.status != "PENDING_RETRY":
            raise DeadLetterConflictError(event_id, event.status)

        # Atomic state transition prevents concurrent duplicate replays
        claim_res = await db.execute(
            update(DeadLetterEvent)
            .where(
                DeadLetterEvent.id == event_id,
                DeadLetterEvent.status == "PENDING_RETRY",
            )
            .values(status="REPLAYING")
        )
        await db.commit()
        if (claim_res.rowcount or 0) == 0:
            latest = await DeadLetterService.get_event(db, event_id)
            raise DeadLetterConflictError(event_id, latest.status if latest else "UNKNOWN")

        payload = json.loads(event.payload_json)
        extra_headers = json.loads(event.headers_json) if event.headers_json else {}
        try:
            param_count = len(inspect.signature(sender).parameters)
        except (TypeError, ValueError):
            param_count = 4
        if param_count >= 6:
            result = await sender(
                event.method,
                event.endpoint,
                payload,
                event.request_id,
                bool(event.include_hip_id),
                extra_headers,
            )
        else:
            result = await sender(event.method, event.endpoint, payload, event.request_id)

        sc = int(result.get("status_code", 503))
        event = await DeadLetterService.get_event(db, event_id)
        if event is None:
            return None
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
