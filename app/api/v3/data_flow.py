# app/api/v3/data_flow.py
import logging
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, status
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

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
            if stage == "on_request_rejected":
                tx_status = TransactionStatus.FAILED_FINAL
            elif session_status == "TRANSFERRED":
                tx_status = TransactionStatus.SHARED
            else:
                tx_status = TransactionStatus.FAILED_RETRYABLE

            await db.execute(
                update(GatewayTransaction)
                .where(GatewayTransaction.idempotency_key == req_id_str)
                .values(status=tx_status)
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
    _ = (timestamp, x_hip_id)
    req_id_str = str(request_id)
    tx = GatewayTransaction(
        operation_type="HI_REQUEST",
        status=TransactionStatus.CREATED,
        abdm_request_id=req_id_str,
        abdm_transaction_id=str(request_data.transactionId),
        idempotency_key=req_id_str,
    )
    db.add(tx)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        existing_tx = (
            await db.execute(
                select(GatewayTransaction).where(
                    or_(
                        GatewayTransaction.idempotency_key == req_id_str,
                        GatewayTransaction.abdm_request_id == req_id_str,
                    )
                )
            )
        ).scalar_one_or_none()
        if existing_tx is None:
            raise
        if existing_tx.operation_type == "HI_REQUEST":
            if existing_tx.status == TransactionStatus.FAILED_RETRYABLE:
                existing_tx.status = TransactionStatus.PENDING
                existing_tx.retry_count = (existing_tx.retry_count or 0) + 1
                await db.commit()
                background_tasks.add_task(_handle_hi_request_background, request_id, request_data)
            return {"status": "ACCEPTED"}
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "transaction_id": existing_tx.gateway_transaction_id,
                "status": "FAILED_FINAL",
                "error_code": "IDEMPOTENCY_OPERATION_CONFLICT",
                "message": "Idempotency key already exists for a different operation type.",
            },
        )

    background_tasks.add_task(_handle_hi_request_background, request_id, request_data)
    return {"status": "ACCEPTED"}
