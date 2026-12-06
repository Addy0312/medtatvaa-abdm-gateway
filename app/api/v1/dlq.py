# app/api/v1/dlq.py
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.abdm.client import abdm_client
from app.core.database import get_db
from app.services.retry_service import DeadLetterService

router = APIRouter(prefix="/dlq", tags=["Operations - Dead Letter Queue"])


def _serialize_event(ev) -> dict:
    return {
        "id": ev.id,
        "request_id": ev.request_id,
        "method": ev.method,
        "endpoint": ev.endpoint,
        "attempts": ev.attempts,
        "last_status_code": ev.last_status_code,
        "last_error": ev.last_error,
        "status": ev.status,
        "created_at": ev.created_at.isoformat() if ev.created_at else None,
    }


@router.get("", summary="List Dead-Letter Queue Events")
async def list_dlq_events(
    event_status: Optional[str] = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    events = await DeadLetterService.list_events(db, status_filter=event_status, limit=limit)
    return {"count": len(events), "events": [_serialize_event(ev) for ev in events]}


@router.post("/{event_id}/replay", summary="Replay a Dead-Letter Queue Event")
async def replay_dlq_event(
    event_id: str,
    db: AsyncSession = Depends(get_db),
):
    async def _send(
        method: str,
        endpoint: str,
        payload: dict,
        request_id: str,
        include_hip_id: bool = False,
        extra_headers: Optional[dict] = None,
    ) -> dict:
        if endpoint.startswith("http://") or endpoint.startswith("https://"):
            return await abdm_client.push_encrypted_health_info(endpoint, payload, request_id=request_id)
        link_token = (extra_headers or {}).get("X-LINK-TOKEN") if isinstance(extra_headers, dict) else None
        return await abdm_client.request_json(
            method,
            endpoint,
            payload,
            include_hip_id=include_hip_id,
            link_token=link_token,
            request_id=request_id,
        )

    event = await DeadLetterService.replay_event(db, event_id, _send)
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dead-letter event not found")
    return _serialize_event(event)


@router.post("/{event_id}/discard", summary="Discard a Dead-Letter Queue Event")
async def discard_dlq_event(
    event_id: str,
    db: AsyncSession = Depends(get_db),
):
    event = await DeadLetterService.discard_event(db, event_id)
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dead-letter event not found")
    return _serialize_event(event)
