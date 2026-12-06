"""Shared helpers for inbound ABDM v3 callback routes (header checks, idempotency, retry classification)."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import HTTPException, status
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import CallbackValidationFailedException
from app.models.entities import GatewayTransaction, TransactionStatus


def compute_request_hash(payload: Any) -> str:
    """Computes a canonical SHA-256 hex digest of a Pydantic model or JSON-serializable object."""
    if hasattr(payload, "model_dump"):
        data = payload.model_dump(mode="json", by_alias=True)
    else:
        data = payload
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_v3_headers(
    x_hip_id: Optional[str],
    timestamp: Optional[str],
) -> None:
    """Validates inbound ABDM v3 X-HIP-ID (when present) and TIMESTAMP freshness (outside local/test)."""
    if x_hip_id is not None and x_hip_id.strip():
        if x_hip_id.strip() != settings.ABDM_HIP_ID:
            raise CallbackValidationFailedException(
                f"Inbound X-HIP-ID '{x_hip_id.strip()}' does not match configured ABDM_HIP_ID."
            )

    if timestamp is not None and timestamp.strip() and not settings.is_local_or_test():
        raw_ts = timestamp.strip()
        try:
            parsed = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
        except ValueError as exc:
            raise CallbackValidationFailedException("Invalid ABDM TIMESTAMP header format.") from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        skew = abs((datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds())
        if skew > settings.ABDM_WEBHOOK_TIMESTAMP_MAX_SKEW_SECONDS:
            raise CallbackValidationFailedException("Inbound ABDM TIMESTAMP is outside allowed freshness window.")


def classify_outbound_dispatch(dispatch_res: Any) -> dict[str, Any]:
    """Maps an AbdmClient response dict to GatewayTransaction update values (treating 408/429/5xx as retryable)."""
    tx_values: dict[str, Any] = {"status": TransactionStatus.COMPLETED}
    if isinstance(dispatch_res, dict):
        sc = int(dispatch_res.get("status_code", 200))
        if sc in (408, 429) or sc >= 500 or "error" in dispatch_res:
            if sc == 401:
                tx_values = {
                    "status": TransactionStatus.FAILED_FINAL,
                    "last_error_code": dispatch_res.get("error_code") or "HTTP_401",
                    "last_provider_error": str(dispatch_res.get("error") or dispatch_res.get("body") or sc)[:500],
                }
            else:
                tx_values = {
                    "status": TransactionStatus.FAILED_RETRYABLE,
                    "last_error_code": dispatch_res.get("error_code") or f"ABDM_{sc}",
                    "last_provider_error": str(dispatch_res.get("error") or dispatch_res.get("body") or sc)[:500],
                }
        elif 400 <= sc < 500:
            tx_values = {
                "status": TransactionStatus.FAILED_FINAL,
                "last_error_code": dispatch_res.get("error_code") or f"HTTP_{sc}",
                "last_provider_error": str(dispatch_res.get("error") or dispatch_res.get("body") or sc)[:500],
            }
    return tx_values


async def claim_v3_callback_transaction(
    db: AsyncSession,
    *,
    req_id_str: str,
    operation_type: str,
    request_hash: str,
    abdm_transaction_id: Optional[str] = None,
) -> bool:
    """
    Atomically claims an inbound ABDM v3 callback transaction.
    - New REQUEST-ID -> inserts CREATED row and returns True (caller should enqueue background work).
    - Existing REQUEST-ID with different operation_type -> raises 409 IDEMPOTENCY_OPERATION_CONFLICT.
    - Existing REQUEST-ID with different request_hash -> raises 409 IDEMPOTENCY_PAYLOAD_CONFLICT.
    - Existing REQUEST-ID in FAILED_RETRYABLE -> atomically transitions to PENDING (rowcount==1) and returns True.
    - Existing REQUEST-ID in any other state -> returns False (idempotent no-op replay).
    """
    tx = GatewayTransaction(
        operation_type=operation_type,
        request_hash=request_hash,
        status=TransactionStatus.CREATED,
        abdm_request_id=req_id_str,
        abdm_transaction_id=abdm_transaction_id,
        idempotency_key=req_id_str,
    )
    db.add(tx)
    try:
        await db.commit()
        return True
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
        if existing_tx.operation_type != operation_type:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "transaction_id": existing_tx.gateway_transaction_id,
                    "status": "FAILED_FINAL",
                    "error_code": "IDEMPOTENCY_OPERATION_CONFLICT",
                    "message": "Idempotency key already exists for a different operation type.",
                },
            )
        if existing_tx.request_hash and existing_tx.request_hash != request_hash:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "transaction_id": existing_tx.gateway_transaction_id,
                    "status": "FAILED_FINAL",
                    "error_code": "IDEMPOTENCY_PAYLOAD_CONFLICT",
                    "message": "Idempotency key already exists with a different request payload.",
                },
            )
        if existing_tx.status == TransactionStatus.FAILED_RETRYABLE:
            retry_res = await db.execute(
                update(GatewayTransaction)
                .where(
                    GatewayTransaction.idempotency_key == req_id_str,
                    GatewayTransaction.status == TransactionStatus.FAILED_RETRYABLE,
                )
                .values(
                    status=TransactionStatus.PENDING,
                    retry_count=GatewayTransaction.retry_count + 1,
                )
            )
            await db.commit()
            return bool((retry_res.rowcount or 0) == 1)
        return False
