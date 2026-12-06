# app/api/v3/consent.py
import json
import logging
from typing import Optional, Union
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request, status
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
from app.schemas.abdm.consent import ConsentHipNotifyRequest
from app.services.consent_service import ConsentService
from app.services.retry_service import dispatch_with_retry_and_dlq

logger = logging.getLogger(__name__)
router = APIRouter(tags=["ABDM v3 - Consent Notification"])


async def _handle_consent_notify_background(
    request_id: UUID,
    request_data: Union[ConsentHipNotifyRequest, dict],
    raw_consent_detail_json: Optional[str] = None,
) -> None:
    req_id_str = str(request_id)
    async with AsyncSessionLocal() as db:
        try:
            parsed_request = (
                ConsentHipNotifyRequest.model_validate(request_data)
                if isinstance(request_data, dict)
                else request_data
            )
            payload = await ConsentService.process_consent_notify(
                db,
                request_id,
                parsed_request,
                raw_consent_detail_json=raw_consent_detail_json,
            )
            dispatch_res = await dispatch_with_retry_and_dlq(
                db,
                lambda: ConsentService.dispatch_on_notify(payload),
                request_id=req_id_str,
                method="POST",
                endpoint="/api/hiecm/consent/v3/request/hip/on-notify",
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
            logger.exception("Background consent notify task failed for request_id=%s", req_id_str)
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
    "/api/v3/consent/request/hip/notify",
    status_code=status.HTTP_202_ACCEPTED,
    summary="ABDM v3 Inbound: Consent Notification",
)
async def consent_hip_notify(
    request_data: ConsentHipNotifyRequest,
    raw_request: Request,
    background_tasks: BackgroundTasks,
    request_id: UUID = Header(..., alias="REQUEST-ID"),
    timestamp: Optional[str] = Header(default=None, alias="TIMESTAMP"),
    x_hip_id: Optional[str] = Header(default=None, alias="X-HIP-ID"),
    db: AsyncSession = Depends(get_db),
):
    validate_v3_headers(x_hip_id=x_hip_id, timestamp=timestamp)
    raw_consent_detail_json: Optional[str] = None
    try:
        raw_body = await raw_request.json()
        if isinstance(raw_body, dict):
            raw_notif = raw_body.get("notification")
            if isinstance(raw_notif, dict) and isinstance(raw_notif.get("consentDetail"), dict):
                raw_consent_detail_json = json.dumps(
                    raw_notif["consentDetail"],
                    sort_keys=True,
                    separators=(",", ":"),
                )
    except Exception:
        raw_consent_detail_json = None

    should_enqueue = await claim_v3_callback_transaction(
        db,
        req_id_str=str(request_id),
        operation_type="CONSENT_NOTIFY",
        request_hash=compute_request_hash(request_data),
    )
    if should_enqueue:
        background_tasks.add_task(
            _handle_consent_notify_background,
            request_id,
            request_data,
            raw_consent_detail_json,
        )
    return {"status": "ACCEPTED"}
