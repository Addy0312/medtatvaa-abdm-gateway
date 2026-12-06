# app/api/v3/data_flow.py
import logging
from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Header, status
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v3._common import (
    claim_v3_callback_transaction,
    compute_request_hash,
    validate_v3_headers,
)
from app.core.database import AsyncSessionLocal, get_db
from app.models.entities import GatewayTransaction, TransactionStatus
from app.schemas.abdm.data_flow import HealthInformationRequest
from app.services.data_transfer_service import DataTransferService

logger = logging.getLogger(__name__)
router = APIRouter(tags=["ABDM v3 - Health Information Data Flow"])


async def _handle_hi_request_background(
    request_id: UUID,
    request_data: HealthInformationRequest,
) -> None:
    req_id_str = str(request_id)
    async with AsyncSessionLocal() as db:
        try:
            outcome = await DataTransferService.process_full_hi_request(db, request_id, request_data)
            stage = outcome.get("stage")
            session_status = outcome.get("session_status")
            tx_values: dict[str, Any] = {}
            if stage == "on_request_rejected":
                tx_values = {
                    "status": TransactionStatus.FAILED_FINAL,
                    "last_error_code": outcome.get("error_code") or "ON_REQUEST_REJECTED",
                    "last_provider_error": str(outcome.get("error_message") or "HI request rejected")[:500],
                }
            elif stage == "completed" and session_status == "TRANSFERRED":
                tx_values = {"status": TransactionStatus.SHARED}
            else:
                tx_values = {
                    "status": TransactionStatus.FAILED_RETRYABLE,
                    "last_error_code": outcome.get("error_code") or "HI_TRANSFER_FAILED",
                    "last_provider_error": str(outcome.get("error_message") or "HI transfer failed")[:500],
                }

            await db.execute(
                update(GatewayTransaction)
                .where(GatewayTransaction.idempotency_key == req_id_str)
                .values(**tx_values)
            )
            await db.commit()
        except Exception as exc:
            await db.rollback()
            logger.exception("Background HI request task failed for request_id=%s", req_id_str)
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
    "/api/v3/hip/health-information/request",
    status_code=status.HTTP_202_ACCEPTED,
    summary="ABDM v3 Inbound: Health Information Request",
)
async def hip_health_information_request(
    request_data: HealthInformationRequest,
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
        operation_type="HI_REQUEST",
        request_hash=compute_request_hash(request_data),
        abdm_transaction_id=str(request_data.transactionId),
    )
    if should_enqueue:
        background_tasks.add_task(_handle_hi_request_background, request_id, request_data)
    return {"status": "ACCEPTED"}
