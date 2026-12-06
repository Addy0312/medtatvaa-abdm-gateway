# app/api/v3/discovery.py
import logging
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Header, status
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v3._common import (
    claim_v3_callback_transaction,
    classify_outbound_dispatch,
    compute_request_hash,
    validate_v3_headers,
)
from app.core.database import AsyncSessionLocal, get_db
from app.models.entities import GatewayTransaction, TransactionStatus
from app.schemas.abdm.discovery import CareContextDiscoverRequest
from app.services.discovery_service import DiscoveryService
from app.services.retry_service import dispatch_with_retry_and_dlq

logger = logging.getLogger(__name__)
router = APIRouter(tags=["ABDM v3 - Care Context Discovery"])


async def _handle_discovery_background(
    request_id: UUID,
    request_data: CareContextDiscoverRequest,
) -> None:
    req_id_str = str(request_id)
    async with AsyncSessionLocal() as db:
        try:
            payload = await DiscoveryService.process_discovery(db, request_id, request_data)
            dispatch_res = await dispatch_with_retry_and_dlq(
                db,
                lambda: DiscoveryService.dispatch_on_discover(payload),
                request_id=req_id_str,
                method="POST",
                endpoint="/api/hiecm/user-initiated-linking/v3/patient/care-context/on-discover",
                payload=payload.model_dump(mode="json", exclude_none=True),
                include_hip_id=False,
            )
            tx_values = classify_outbound_dispatch(dispatch_res)
            await db.execute(
                update(GatewayTransaction)
                .where(GatewayTransaction.idempotency_key == req_id_str)
                .values(**tx_values)
            )
            await db.commit()
        except Exception as exc:
            await db.rollback()
            logger.exception("Background discovery task failed for request_id=%s", req_id_str)
            try:
                await db.execute(
                    update(GatewayTransaction)
                    .where(GatewayTransaction.idempotency_key == req_id_str)
                    .values(
                        status=TransactionStatus.FAILED_RETRYABLE,
                        last_error_code="BACKGROUND_TASK_ERROR",
                        last_provider_error=str(exc)[:500],
                    )
                )
                await db.commit()
            except Exception:
                await db.rollback()


@router.post(
    "/api/v3/hip/patient/care-context/discover",
    status_code=status.HTTP_202_ACCEPTED,
    summary="ABDM v3 Inbound: Discover Care Contexts",
)
async def care_contexts_discover(
    request: CareContextDiscoverRequest,
    background_tasks: BackgroundTasks,
    request_id: UUID = Header(..., alias="REQUEST-ID"),
    timestamp: Optional[str] = Header(default=None, alias="TIMESTAMP"),
    x_hip_id: Optional[str] = Header(default=None, alias="X-HIP-ID"),
    db: AsyncSession = Depends(get_db),
):
    validate_v3_headers(x_hip_id=x_hip_id, timestamp=timestamp)
    should_enqueue = await claim_v3_callback_transaction(
        db,
        req_id_str=str(request_id),
        operation_type="CARE_CONTEXT_DISCOVER",
        request_hash=compute_request_hash(request),
    )
    if should_enqueue:
        background_tasks.add_task(_handle_discovery_background, request_id, request)
    return {"status": "ACCEPTED"}
