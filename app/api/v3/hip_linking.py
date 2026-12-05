# app/api/v3/hip_linking.py
import logging
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, status
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import AsyncSessionLocal, get_db
from app.models.entities import GatewayTransaction, TransactionStatus
from app.schemas.abdm.hip_linking import OnCareContextCallback, OnGenerateTokenCallback
from app.services.hip_linking_service import HipLinkingService

logger = logging.getLogger(__name__)
router = APIRouter(tags=["ABDM v3 - HIP Initiated Linking Callbacks"])


async def _handle_on_generate_token_background(
    request_id: UUID,
    callback: OnGenerateTokenCallback,
) -> None:
    req_id_str = str(request_id)
    async with AsyncSessionLocal() as db:
        try:
            await HipLinkingService.handle_on_generate_token(db, callback)
            await db.execute(
                update(GatewayTransaction)
                .where(GatewayTransaction.idempotency_key == req_id_str)
                .values(status=TransactionStatus.COMPLETED)
            )
            await db.commit()
        except Exception as exc:
            await db.rollback()
            logger.exception("Background on-generate-token task failed for request_id=%s", req_id_str)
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


async def _handle_on_carecontext_background(
    request_id: UUID,
    callback: OnCareContextCallback,
) -> None:
    req_id_str = str(request_id)
    async with AsyncSessionLocal() as db:
        try:
            await HipLinkingService.handle_on_carecontext(db, callback)
            await db.execute(
                update(GatewayTransaction)
                .where(GatewayTransaction.idempotency_key == req_id_str)
                .values(status=TransactionStatus.COMPLETED)
            )
            await db.commit()
        except Exception as exc:
            await db.rollback()
            logger.exception("Background on_carecontext task failed for request_id=%s", req_id_str)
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
    "/api/v3/hip/token/on-generate-token",
    status_code=status.HTTP_200_OK,
    summary="ABDM v3 Inbound: Link Token Generation Callback",
)
async def on_generate_token(
    callback: OnGenerateTokenCallback,
    background_tasks: BackgroundTasks,
    request_id: UUID = Header(..., alias="REQUEST-ID"),
    timestamp: Optional[str] = Header(default=None, alias="TIMESTAMP"),
    x_hip_id: Optional[str] = Header(default=None, alias="X-HIP-ID"),
    db: AsyncSession = Depends(get_db),
):
    _ = (timestamp, x_hip_id)
    req_id_str = str(request_id)
    tx = GatewayTransaction(
        operation_type="HIP_TOKEN_CALLBACK",
        status=TransactionStatus.CREATED,
        abdm_request_id=req_id_str,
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
        if existing_tx.operation_type == "HIP_TOKEN_CALLBACK":
            if existing_tx.status == TransactionStatus.FAILED_RETRYABLE:
                existing_tx.status = TransactionStatus.PENDING
                existing_tx.retry_count = (existing_tx.retry_count or 0) + 1
                await db.commit()
                background_tasks.add_task(_handle_on_generate_token_background, request_id, callback)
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

    background_tasks.add_task(_handle_on_generate_token_background, request_id, callback)
    return {"status": "ACCEPTED"}


@router.post(
    "/api/v3/link/on_carecontext",
    status_code=status.HTTP_200_OK,
    summary="ABDM v3 Inbound: Care Context Linking Outcome Callback",
)
async def on_carecontext(
    callback: OnCareContextCallback,
    background_tasks: BackgroundTasks,
    request_id: UUID = Header(..., alias="REQUEST-ID"),
    timestamp: Optional[str] = Header(default=None, alias="TIMESTAMP"),
    x_hip_id: Optional[str] = Header(default=None, alias="X-HIP-ID"),
    db: AsyncSession = Depends(get_db),
):
    _ = (timestamp, x_hip_id)
    req_id_str = str(request_id)
    tx = GatewayTransaction(
        operation_type="HIP_CARECONTEXT_CALLBACK",
        status=TransactionStatus.CREATED,
        abdm_request_id=req_id_str,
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
        if existing_tx.operation_type == "HIP_CARECONTEXT_CALLBACK":
            if existing_tx.status == TransactionStatus.FAILED_RETRYABLE:
                existing_tx.status = TransactionStatus.PENDING
                existing_tx.retry_count = (existing_tx.retry_count or 0) + 1
                await db.commit()
                background_tasks.add_task(_handle_on_carecontext_background, request_id, callback)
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

    background_tasks.add_task(_handle_on_carecontext_background, request_id, callback)
    return {"status": "ACCEPTED"}
