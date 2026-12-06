import hashlib
import json
import uuid
from typing import Optional
from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.models.entities import CareContextRecord, TransactionStatus
from app.schemas.care_context import CareContextCreateRequest, CareContextResponse
from app.services.transaction_service import TransactionConflictError, TransactionService

router = APIRouter(prefix="/care-contexts", tags=["Care Contexts"])


@router.get("", summary="List Registered Care Contexts")
async def list_care_contexts(
    local_patient_id: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(CareContextRecord).order_by(CareContextRecord.created_at.desc())
    if local_patient_id:
        stmt = stmt.where(CareContextRecord.local_patient_id == local_patient_id.strip())
    rows = list((await db.execute(stmt.offset(offset).limit(limit))).scalars().all())
    return {
        "count": len(rows),
        "offset": offset,
        "limit": limit,
        "care_contexts": [
            CareContextResponse(
                id=r.id,
                local_patient_id=r.local_patient_id,
                abha_address=r.abha_address,
                care_context_reference=r.care_context_reference,
                display_name=r.display_name,
                is_linked=bool(r.is_linked),
            ).model_dump(mode="json")
            for r in rows
        ],
    }


@router.post("", response_model=CareContextResponse, status_code=status.HTTP_201_CREATED)
async def create_care_context(
    payload: CareContextCreateRequest,
    x_idempotency_key: str = Header(..., min_length=1, max_length=128, description="Unique client request key"),
    db: AsyncSession = Depends(get_db),
):
    """
    Creates/registers a local ultrasound/imaging care context in the database.
    Enforces strict idempotency payload hashing (changed body under same key returns 409).
    """
    normalized_abha = payload.abha_address.strip().lower()
    canonical_json = json.dumps(
        {
            "local_patient_id": payload.local_patient_id.strip(),
            "abha_address": normalized_abha,
            "care_context_reference": payload.care_context_reference.strip(),
            "display_name": payload.display_name.strip(),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    payload_hash = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()

    # 1. Enforce atomic transaction tracking with request_hash conflict detection
    tx, created_tx = await TransactionService.get_or_create_transaction(
        db=db,
        idempotency_key=x_idempotency_key,
        operation_type="CARE_CONTEXT_CREATE",
        request_hash=payload_hash,
        commit=False,
    )

    # 2. Check if this exact care context reference is already registered for this patient
    query = select(CareContextRecord).where(
        CareContextRecord.abha_address == normalized_abha,
        CareContextRecord.care_context_reference == payload.care_context_reference,
    )
    existing_record = (await db.execute(query)).scalar_one_or_none()

    if existing_record:
        if (
            existing_record.local_patient_id != payload.local_patient_id
            or existing_record.display_name != payload.display_name
        ):
            conflict_tx_id = tx.gateway_transaction_id if not created_tx else None
            await db.rollback()
            raise TransactionConflictError(
                message="Care context already exists with different patient identity or display name.",
                code="CARE_CONTEXT_CONFLICT",
                details={
                    "care_context_reference": payload.care_context_reference,
                },
                transaction_id=conflict_tx_id,
            )
        if created_tx:
            tx.status = TransactionStatus.COMPLETED
            await db.commit()
        return CareContextResponse(
            id=existing_record.id,
            local_patient_id=existing_record.local_patient_id,
            abha_address=existing_record.abha_address,
            care_context_reference=existing_record.care_context_reference,
            display_name=existing_record.display_name,
            is_linked=bool(existing_record.is_linked),
        )

    # 3. Insert new care context record atomically with transaction status update
    new_record = CareContextRecord(
        id=str(uuid.uuid4()),
        local_patient_id=payload.local_patient_id,
        abha_address=normalized_abha,
        care_context_reference=payload.care_context_reference,
        display_name=payload.display_name,
        is_linked=0,
    )
    try:
        async with db.begin_nested():
            db.add(new_record)
            await db.flush()
        tx.status = TransactionStatus.COMPLETED
        await db.commit()
        await db.refresh(new_record)
    except IntegrityError as exc:
        await db.rollback()
        existing_after = (await db.execute(query)).scalar_one_or_none()
        if (
            existing_after is not None
            and existing_after.local_patient_id == payload.local_patient_id
            and existing_after.display_name == payload.display_name
        ):
            return CareContextResponse(
                id=existing_after.id,
                local_patient_id=existing_after.local_patient_id,
                abha_address=existing_after.abha_address,
                care_context_reference=existing_after.care_context_reference,
                display_name=existing_after.display_name,
                is_linked=bool(existing_after.is_linked),
            )
        raise TransactionConflictError(
            message="Concurrent conflict registering care context.",
            code="CARE_CONTEXT_CONFLICT",
            details={
                "care_context_reference": payload.care_context_reference,
            },
        ) from exc

    return CareContextResponse(
        id=new_record.id,
        local_patient_id=new_record.local_patient_id,
        abha_address=new_record.abha_address,
        care_context_reference=new_record.care_context_reference,
        display_name=new_record.display_name,
        is_linked=False,
    )
