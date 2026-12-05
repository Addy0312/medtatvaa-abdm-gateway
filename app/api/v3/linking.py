# app/api/v3/linking.py
import logging
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, status
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import AsyncSessionLocal, get_db
from app.models.entities import GatewayTransaction, TransactionStatus
from app.schemas.abdm.linking import LinkConfirmRequest, LinkInitRequest
from app.services.linking_service import LinkingService

logger = logging.getLogger(__name__)
router = APIRouter(tags=["ABDM v3 - Care Context Linking"])


async def _handle_link_init_background(
    request_id: UUID,
    request_data: LinkInitRequest,
) -> None:
    req_id_str = str(request_id)
    async with AsyncSessionLocal() as db:
        try:
            payload = await LinkingService.process_link_init(db, request_id, request_data)
            dispatch_res = await LinkingService.dispatch_on_link_init(payload)
            tx_values: dict = {"status": TransactionStatus.COMPLETED}
            if isinstance(dispatch_res, dict):
                sc = int(dispatch_res.get("status_code", 200))
                if sc == 401 or (400 <= sc < 500):
                    tx_values = {
                        "status": TransactionStatus.FAILED_FINAL,
                        "last_error_code": dispatch_res.get("error_code") or f"HTTP_{sc}",
                        "last_provider_error": str(dispatch_res.get("error") or dispatch_res.get("body") or sc)[:500],
                    }
                elif sc >= 500 or "error" in dispatch_res:
                    tx_values = {
                        "status": TransactionStatus.FAILED_RETRYABLE,
                        "last_error_code": dispatch_res.get("error_code") or f"ABDM_{sc}",
                        "last_provider_error": str(dispatch_res.get("error") or sc)[:500],
                    }
            await db.execute(
                update(GatewayTransaction)
                .where(GatewayTransaction.idempotency_key == req_id_str)
                .values(**tx_values)
            )
            await db.commit()
        except Exception as exc:
            await db.rollback()
            logger.exception("Background link/init task failed for request_id=%s", req_id_str)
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


async def _handle_link_confirm_background(
    request_id: UUID,
    request_data: LinkConfirmRequest,
) -> None:
    req_id_str = str(request_id)
    async with AsyncSessionLocal() as db:
        try:
            payload = await LinkingService.process_link_confirm(db, request_id, request_data)
            dispatch_res = await LinkingService.dispatch_on_link_confirm(payload)
            tx_values: dict = {"status": TransactionStatus.COMPLETED}
            if isinstance(dispatch_res, dict):
                sc = int(dispatch_res.get("status_code", 200))
                if sc == 401 or (400 <= sc < 500):
                    tx_values = {
                        "status": TransactionStatus.FAILED_FINAL,
                        "last_error_code": dispatch_res.get("error_code") or f"HTTP_{sc}",
                        "last_provider_error": str(dispatch_res.get("error") or dispatch_res.get("body") or sc)[:500],
                    }
                elif sc >= 500 or "error" in dispatch_res:
                    tx_values = {
                        "status": TransactionStatus.FAILED_RETRYABLE,
                        "last_error_code": dispatch_res.get("error_code") or f"ABDM_{sc}",
                        "last_provider_error": str(dispatch_res.get("error") or sc)[:500],
                    }
            await db.execute(
                update(GatewayTransaction)
                .where(GatewayTransaction.idempotency_key == req_id_str)
                .values(**tx_values)
            )
            await db.commit()
        except Exception as exc:
            await db.rollback()
            logger.exception("Background link/confirm task failed for request_id=%s", req_id_str)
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
    "/api/v3/hip/link/care-context/init",
    status_code=status.HTTP_202_ACCEPTED,
    summary="ABDM v3 Inbound: Initialize Care Context Linking",
)
async def link_init(
    request: LinkInitRequest,
    background_tasks: BackgroundTasks,
    request_id: UUID = Header(..., alias="REQUEST-ID"),
    timestamp: Optional[str] = Header(default=None, alias="TIMESTAMP"),
    x_hip_id: Optional[str] = Header(default=None, alias="X-HIP-ID"),
    db: AsyncSession = Depends(get_db),
):
    _ = (timestamp, x_hip_id)
    req_id_str = str(request_id)
    tx = GatewayTransaction(
        operation_type="CARE_CONTEXT_LINK_INIT",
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
        if existing_tx.operation_type == "CARE_CONTEXT_LINK_INIT":
            if existing_tx.status == TransactionStatus.FAILED_RETRYABLE:
                existing_tx.status = TransactionStatus.PENDING
                existing_tx.retry_count = (existing_tx.retry_count or 0) + 1
                await db.commit()
                background_tasks.add_task(_handle_link_init_background, request_id, request)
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

    background_tasks.add_task(_handle_link_init_background, request_id, request)
    return {"status": "ACCEPTED"}


@router.post(
    "/api/v3/hip/link/care-context/confirm",
    status_code=status.HTTP_202_ACCEPTED,
    summary="ABDM v3 Inbound: Confirm Care Context Linking with OTP",
)
async def link_confirm(
    request: LinkConfirmRequest,
    background_tasks: BackgroundTasks,
    request_id: UUID = Header(..., alias="REQUEST-ID"),
    timestamp: Optional[str] = Header(default=None, alias="TIMESTAMP"),
    x_hip_id: Optional[str] = Header(default=None, alias="X-HIP-ID"),
    db: AsyncSession = Depends(get_db),
):
    _ = (timestamp, x_hip_id)
    req_id_str = str(request_id)
    tx = GatewayTransaction(
        operation_type="CARE_CONTEXT_LINK_CONFIRM",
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
        if existing_tx.operation_type == "CARE_CONTEXT_LINK_CONFIRM":
            if existing_tx.status == TransactionStatus.FAILED_RETRYABLE:
                existing_tx.status = TransactionStatus.PENDING
                existing_tx.retry_count = (existing_tx.retry_count or 0) + 1
                await db.commit()
                background_tasks.add_task(_handle_link_confirm_background, request_id, request)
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

    background_tasks.add_task(_handle_link_confirm_background, request_id, request)
    return {"status": "ACCEPTED"}
