import uuid
from fastapi import APIRouter, Depends, Header, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.core.database import get_db
from app.models.entities import CareContextRecord, TransactionStatus
from app.schemas.care_context import CareContextCreateRequest, CareContextResponse
from app.services.transaction_service import TransactionConflictError, TransactionService

router = APIRouter(prefix="/care-contexts", tags=["Care Contexts"])


@router.post("", response_model=CareContextResponse, status_code=status.HTTP_201_CREATED)
async def create_care_context(
    payload: CareContextCreateRequest,
    x_idempotency_key: str = Header(..., min_length=1, max_length=128, description="Unique client request key"),
    db: AsyncSession = Depends(get_db),
):
    """
    Creates/registers a local ultrasound/imaging care context in the database.
    """
    normalized_abha = payload.abha_address.strip().lower()

    # 1. Enforce atomic transaction tracking
    tx, created_tx = await TransactionService.get_or_create_transaction(
        db=db,
        idempotency_key=x_idempotency_key,
        operation_type="CARE_CONTEXT_CREATE",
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
                    "abha_address": normalized_abha,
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
                "abha_address": normalized_abha,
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
