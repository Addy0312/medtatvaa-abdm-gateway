# app/api/v1/hip_link.py
from typing import Optional
from fastapi import APIRouter, Depends, Header, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.schemas.abdm.hip_linking import HipLinkTriggerRequest
from app.services.hip_linking_service import HipLinkingService
from app.services.transaction_service import TransactionService

router = APIRouter(prefix="/care-contexts", tags=["Care Contexts - HIP Initiated Link"])


@router.post(
    "/hip-link",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Trigger HIP-Initiated Linking for Registered Care Contexts",
    description="Initiates ABDM v3 HIP-initiated linking to push care contexts to a patient's ABHA address.",
)
async def trigger_hip_link(
    payload: HipLinkTriggerRequest,
    x_idempotency_key: Optional[str] = Header(
        default=None,
        min_length=1,
        max_length=128,
        description="Optional client idempotency key to prevent duplicate HIP link dispatches",
    ),
    db: AsyncSession = Depends(get_db),
):
    tx_id = await HipLinkingService.initiate_hip_link(
        db=db,
        request=payload,
        idempotency_key=x_idempotency_key,
    )
    tx = await TransactionService.get_by_id(db=db, transaction_id=tx_id)
    tx_status = str(tx.status.value if hasattr(tx.status, "value") else tx.status) if tx else "PENDING"
    message = (
        "HIP-initiated v3 linking dispatched to ABDM Gateway"
        if tx_status == "PENDING"
        else f"HIP-initiated v3 linking dispatch finished with status {tx_status}"
    )
    return {
        "gateway_transaction_id": tx_id,
        "status": tx_status,
        "message": message,
    }
