import hashlib
import json
import uuid
from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import AbhaInvalidException
from app.models.entities import PatientRecord, TransactionStatus
from app.schemas.patient import PatientCreateRequest, PatientResponse
from app.services.transaction_service import TransactionConflictError, TransactionService

router = APIRouter(prefix="/patients", tags=["Patients"])


@router.get("", summary="List Registered Local Patients")
async def list_patients(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(PatientRecord).order_by(PatientRecord.created_at.desc()).offset(offset).limit(limit)
    rows = list((await db.execute(stmt)).scalars().all())
    return {
        "count": len(rows),
        "offset": offset,
        "limit": limit,
        "patients": [
            PatientResponse(
                local_patient_id=r.local_patient_id,
                abha_address=r.abha_address,
                name=r.name,
                gender=r.gender,
                year_of_birth=r.year_of_birth,
                is_registered=True,
            ).model_dump(mode="json")
            for r in rows
        ],
    }


@router.post("", response_model=PatientResponse, status_code=status.HTTP_201_CREATED)
async def register_patient(
    payload: PatientCreateRequest,
    x_idempotency_key: str = Header(
        ...,
        min_length=1,
        max_length=128,
        description="Unique client request key to prevent duplicate submissions",
    ),
    db: AsyncSession = Depends(get_db),
):
    """
    Persists a local patient reference in the Medtatvaa Gateway `patients` table.
    """
    local_patient_id = payload.local_patient_id.strip()
    name = payload.name.strip()
    if not local_patient_id or not name:
        raise AbhaInvalidException("local_patient_id and name must not be blank.")

    normalized_abha = payload.abha_address.strip().lower()
    if "@" not in normalized_abha or len(normalized_abha.split("@")) != 2 or not all(normalized_abha.split("@")):
        raise AbhaInvalidException("ABHA address must contain '@' and domain (e.g., user@sbx).")

    canonical_json = json.dumps(
        {
            "local_patient_id": local_patient_id,
            "abha_address": normalized_abha,
            "name": name,
            "gender": payload.gender,
            "year_of_birth": payload.year_of_birth,
            "mobile": payload.mobile.strip() if payload.mobile else None,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    payload_hash = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()

    tx, created = await TransactionService.get_or_create_transaction(
        db=db,
        idempotency_key=x_idempotency_key,
        operation_type="PATIENT_REGISTER",
        request_hash=payload_hash,
        commit=False,
    )

    if created:
        existing_patient = (
            await db.execute(
                select(PatientRecord).where(PatientRecord.local_patient_id == local_patient_id)
            )
        ).scalar_one_or_none()
        if existing_patient is None:
            record = PatientRecord(
                id=str(uuid.uuid4()),
                local_patient_id=local_patient_id,
                abha_address=normalized_abha,
                name=name,
                gender=payload.gender,
                year_of_birth=payload.year_of_birth,
                mobile=payload.mobile.strip() if payload.mobile else None,
            )
            try:
                async with db.begin_nested():
                    db.add(record)
                    await db.flush()
            except IntegrityError as exc:
                await db.rollback()
                raise TransactionConflictError(
                    message="Patient already registered concurrently.",
                    code="PATIENT_CONFLICT",
                    details={"local_patient_id": local_patient_id},
                ) from exc
        else:
            existing_patient.abha_address = normalized_abha or existing_patient.abha_address
            existing_patient.name = name
            existing_patient.gender = payload.gender
            existing_patient.year_of_birth = payload.year_of_birth
            if payload.mobile and payload.mobile.strip():
                existing_patient.mobile = payload.mobile.strip()

        tx.status = TransactionStatus.COMPLETED
        await db.commit()

    return PatientResponse(
        local_patient_id=local_patient_id,
        abha_address=normalized_abha,
        name=name,
        gender=payload.gender,
        year_of_birth=payload.year_of_birth,
        is_registered=True,
    )
